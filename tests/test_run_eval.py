import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx2
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from helpers import call_ok, with_client_session
from openai import BadRequestError, InternalServerError, RateLimitError
from openai.types.chat import ChatCompletion, ChatCompletionMessage
from openai.types.chat.chat_completion import Choice
from openai.types.chat.chat_completion_message_function_tool_call import (
    ChatCompletionMessageFunctionToolCall,
    Function,
)

from evals.run_eval import (
    DEFAULT_RETRY_DELAY_S,
    MAX_RETRIES,
    EvalError,
    RequestThrottle,
    answer_question,
    create_with_retry,
    failure_reasons,
    judge_answer,
    leaf_exceptions,
    openai_schema,
    parse_args,
    retry_delay,
    to_function_tool,
)
from evals.scoring import parse_question


def test_default_model_is_gpt_6_luna():
    assert parse_args([]).model == "gpt-6-luna"


def test_model_flag_overrides_default():
    assert parse_args(["--model", "gpt-5.4-nano"]).model == "gpt-5.4-nano"


def test_rpm_defaults_to_60():
    assert parse_args([]).rpm == 60


def test_rpm_flag_overrides_default():
    assert parse_args(["--rpm", "30"]).rpm == 30


def test_rpm_below_one_is_config_error():
    with pytest.raises(SystemExit) as excinfo:
        parse_args(["--rpm", "0"])
    assert excinfo.value.code == 2


def api_error(status: int, headers: dict[str, str] | None = None):
    request = httpx2.Request("POST", "https://api.openai.com/v1/chat/completions")
    response = httpx2.Response(status, headers=headers or {}, request=request)
    error_class = {400: BadRequestError, 429: RateLimitError, 503: InternalServerError}[status]
    return error_class(f"Error code: {status} - simulated", response=response, body=None)


def test_leaf_exceptions_returns_plain_exception():
    exc = ValueError("boom")
    assert leaf_exceptions(exc) == [exc]


def test_leaf_exceptions_flattens_nested_groups():
    quota = api_error(429, {"retry-after": "12"})
    overload = api_error(503)
    other = ValueError("boom")
    group = ExceptionGroup(
        "unhandled errors in a TaskGroup",
        [ExceptionGroup("inner", [quota, overload]), other],
    )
    assert leaf_exceptions(group) == [quota, overload, other]


def test_failure_reasons_show_real_api_errors_not_taskgroup():
    group = ExceptionGroup("unhandled errors in a TaskGroup", [api_error(429)])
    reasons = failure_reasons(group)
    assert len(reasons) == 1
    assert "429" in reasons[0]
    assert "TaskGroup" not in reasons[0]


def test_failure_reasons_plain_exception_unchanged():
    assert failure_reasons(ValueError("boom")) == ("error: boom",)


def test_retry_delay_uses_retry_after_header():
    assert retry_delay(api_error(429, {"retry-after": "12"}), attempt=0) == 12.0


def test_retry_delay_prefers_retry_after_ms():
    exc = api_error(429, {"retry-after-ms": "500", "retry-after": "9"})
    assert retry_delay(exc, attempt=0) == 0.5


def test_retry_delay_parses_fractional_seconds():
    assert retry_delay(api_error(429, {"retry-after": "0.5"}), attempt=0) == 0.5


def test_retry_delay_falls_back_without_retry_headers():
    assert retry_delay(api_error(429), attempt=0) == DEFAULT_RETRY_DELAY_S


def test_retry_delay_retries_overload():
    assert retry_delay(api_error(503), attempt=0) == DEFAULT_RETRY_DELAY_S


def test_retry_delay_ignores_non_retryable_errors():
    assert retry_delay(api_error(400), attempt=0) is None
    assert retry_delay(ValueError("boom"), attempt=0) is None


def test_retry_delay_stops_at_retry_bound():
    assert retry_delay(api_error(429, {"retry-after": "12"}), attempt=MAX_RETRIES) is None


def test_retry_delay_unwraps_exception_groups():
    group = ExceptionGroup("unhandled errors in a TaskGroup", [api_error(429, {"retry-after": "12"})])
    assert retry_delay(group, attempt=0) == 12.0


def test_throttle_reserves_slots_per_model_with_fake_clock():
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    async def run():
        throttle = RequestThrottle(rpm=60, clock=lambda: 0.0, sleep=fake_sleep)
        for _ in range(3):
            await throttle.acquire("model-a")
        await throttle.acquire("model-b")

    asyncio.run(run())
    assert sleeps == [1.0, 2.0]


def test_throttle_spaces_concurrent_starts():
    now = 0.0
    starts: list[float] = []

    def clock() -> float:
        return now

    async def fake_sleep(delay: float) -> None:
        nonlocal now
        target = now + delay
        await asyncio.sleep(0)
        now = max(now, target)

    async def run():
        throttle = RequestThrottle(rpm=60, clock=clock, sleep=fake_sleep)

        async def acquire() -> None:
            await throttle.acquire("model-a")
            starts.append(clock())

        await asyncio.gather(*(acquire() for _ in range(4)))

    asyncio.run(run())
    assert sorted(starts) == [0.0, 1.0, 2.0, 3.0]


class RecordingThrottle:
    def __init__(self):
        self.models: list[str] = []

    async def acquire(self, model: str) -> None:
        self.models.append(model)


def fake_openai_client(responses):
    calls: list[dict] = []

    async def create(**kwargs):
        calls.append(kwargs)
        outcome = responses[len(calls) - 1]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
    )
    return client, calls


def completion(content=None, tool_calls=None) -> ChatCompletion:
    return ChatCompletion(
        id="c1",
        created=0,
        model="model-a",
        object="chat.completion",
        choices=[
            Choice(
                finish_reason="stop",
                index=0,
                message=ChatCompletionMessage(
                    role="assistant", content=content, tool_calls=tool_calls
                ),
            )
        ],
    )


def tool_call(call_id: str, name: str, arguments: str) -> ChatCompletionMessageFunctionToolCall:
    return ChatCompletionMessageFunctionToolCall(
        id=call_id, type="function", function=Function(name=name, arguments=arguments)
    )


def test_create_with_retry_retries_same_call_after_rate_limit():
    sentinel = completion(content="ok")
    client, calls = fake_openai_client([api_error(429, {"retry-after": "0"}), sentinel])
    throttle = RecordingThrottle()

    async def run():
        return await create_with_retry(client, throttle, "model-a", [{"role": "user", "content": "hi"}])

    assert asyncio.run(run()) is sentinel
    assert len(calls) == 2
    assert calls[0] == calls[1]
    assert throttle.models == ["model-a", "model-a"]


def test_create_with_retry_gives_up_after_bound_and_reraises():
    client, calls = fake_openai_client(
        [api_error(429, {"retry-after": "0"})] * (MAX_RETRIES + 1)
    )
    throttle = RecordingThrottle()

    async def run():
        return await create_with_retry(client, throttle, "model-a", [])

    with pytest.raises(RateLimitError):
        asyncio.run(run())
    assert len(calls) == MAX_RETRIES + 1
    assert len(throttle.models) == MAX_RETRIES + 1


def test_create_with_retry_does_not_retry_client_errors():
    client, calls = fake_openai_client([api_error(400)])
    throttle = RecordingThrottle()

    async def run():
        return await create_with_retry(client, throttle, "model-a", [])

    with pytest.raises(BadRequestError):
        asyncio.run(run())
    assert len(calls) == 1


def test_openai_schema_rewrites_nullable_property_for_strict_mode():
    raw = {
        "type": "object",
        "title": "get_holdingsArguments",
        "properties": {
            "market": {
                "anyOf": [{"type": "string"}, {"type": "null"}],
                "default": None,
                "title": "Market",
            }
        },
    }
    assert openai_schema(raw) == {
        "type": "object",
        "properties": {"market": {"type": ["string", "null"]}},
        "required": ["market"],
        "additionalProperties": False,
    }


def assert_strict_schema(node):
    if isinstance(node, dict):
        assert not ({"anyOf", "default", "title"} & node.keys()), node
        if node.get("type") == "object":
            assert node["additionalProperties"] is False, node
            assert node["required"] == list(node["properties"]), node
        for value in node.values():
            assert_strict_schema(value)
    elif isinstance(node, list):
        for value in node:
            assert_strict_schema(value)


def test_all_seven_tool_schemas_meet_strict_rules():
    async def body(client):
        tools = (await client.list_tools()).tools
        assert len(tools) == 7
        converted = [to_function_tool(tool) for tool in tools]
        for tool, function_tool in zip(tools, converted):
            assert function_tool["type"] == "function"
            assert function_tool["function"]["name"] == tool.name
            assert function_tool["function"]["description"] == tool.description
            assert function_tool["function"]["strict"] is True
            assert_strict_schema(function_tool["function"]["parameters"])

    with_client_session("C023", body)


def test_optional_params_accept_null_and_required_params_stay_required():
    async def body(client):
        tools = {t.name: to_function_tool(t) for t in (await client.list_tools()).tools}
        profile = tools["get_client_profile"]["function"]["parameters"]
        assert profile["properties"]["client_id"] == {"type": ["string", "null"]}
        assert profile["required"] == ["client_id"]
        search = tools["search_docs"]["function"]["parameters"]
        assert search["properties"]["query"] == {"type": "string"}
        assert search["required"] == ["query"]
        listing = tools["list_docs"]["function"]["parameters"]
        assert listing["required"] == []
        assert listing["additionalProperties"] is False

    with_client_session("C023", body)


def sample_question():
    return parse_question(
        {
            "id": "q1",
            "category": "balance",
            "question": "What is my balance?",
            "expected_answer": "100 USD",
        }
    )


def test_answer_question_runs_tool_calls_through_mcp_and_returns_final_text():
    expected = call_ok("C023", "get_cash_balances", {"currency": "SGD"})
    first = completion(tool_calls=[tool_call("call_1", "get_cash_balances", '{"currency": "SGD"}')])
    final = completion(content="Balance retrieved.")
    client, calls = fake_openai_client([first, final])
    throttle = RecordingThrottle()
    question = sample_question()

    async def body(session):
        tools = [to_function_tool(t) for t in (await session.list_tools()).tools]
        answer, count = await answer_question(
            session, client, "model-a", question, "system", tools, 4, throttle
        )
        assert answer == "Balance retrieved."
        assert count == 1
        assert calls[0]["tools"] == tools
        assert calls[0]["messages"][0] == {"role": "system", "content": "system"}
        assert calls[0]["messages"][1] == {"role": "user", "content": question.question}
        second = calls[1]["messages"]
        assert [m["role"] for m in second] == ["system", "user", "assistant", "tool"]
        assert second[2]["tool_calls"] == [
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": "get_cash_balances", "arguments": '{"currency": "SGD"}'},
            }
        ]
        assert second[3]["tool_call_id"] == "call_1"
        assert json.loads(second[3]["content"]) == {"result": expected}

    with_client_session("C023", body)


def test_answer_question_raises_after_max_rounds_of_tool_calls():
    round_response = completion(tool_calls=[tool_call("call_1", "list_docs", "{}")])
    client, calls = fake_openai_client([round_response, round_response])
    throttle = RecordingThrottle()
    question = sample_question()

    async def body(session):
        tools = [to_function_tool(t) for t in (await session.list_tools()).tools]
        with pytest.raises(EvalError) as excinfo:
            await answer_question(
                session, client, "model-a", question, "system", tools, 2, throttle
            )
        assert str(excinfo.value) == "no final answer within 2 tool rounds"
        assert len(calls) == 2

    with_client_session(None, body)


def test_answer_and_judge_calls_share_one_throttle():
    client, calls = fake_openai_client(
        [completion(content="100 USD"), completion(content='{"verdict": "pass", "reason": "matches"}')]
    )
    throttle = RecordingThrottle()
    question = sample_question()

    async def run():
        answer, tool_calls = await answer_question(
            None, client, "model-a", question, "system", [], 4, throttle
        )
        verdict, reason = await judge_answer(client, "model-a", question, answer, throttle)
        return answer, tool_calls, verdict, reason

    answer, tool_calls, verdict, reason = asyncio.run(run())
    assert answer == "100 USD"
    assert tool_calls == 0
    assert verdict is True
    assert reason == "matches"
    assert throttle.models == ["model-a", "model-a"]
    assert len(calls) == 2


def test_judge_sends_strict_json_schema_and_reads_verdict():
    client, calls = fake_openai_client(
        [completion(content='{"verdict": "pass", "reason": "matches"}')]
    )

    async def run():
        return await judge_answer(client, "model-a", sample_question(), "100 USD", RecordingThrottle())

    assert asyncio.run(run()) == (True, "matches")
    response_format = calls[0]["response_format"]
    assert response_format["type"] == "json_schema"
    json_schema = response_format["json_schema"]
    assert json_schema["strict"] is True
    schema = json_schema["schema"]
    assert schema["required"] == ["verdict", "reason"]
    assert schema["additionalProperties"] is False
    assert schema["properties"]["verdict"]["enum"] == ["pass", "fail"]


def luna_and_nano_answer_and_judge_calls(model):
    client, calls = fake_openai_client(
        [completion(content="100 USD"), completion(content='{"verdict": "pass", "reason": "matches"}')]
    )
    question = sample_question()

    async def run():
        await answer_question(None, client, model, question, "system", [], 4, RecordingThrottle())
        await judge_answer(client, model, question, "100 USD", RecordingThrottle())

    asyncio.run(run())
    assert len(calls) == 2
    return calls


def test_luna_answer_and_judge_requests_send_reasoning_effort_none():
    calls = luna_and_nano_answer_and_judge_calls("gpt-6-luna")
    assert [call["reasoning_effort"] for call in calls] == ["none", "none"]


def test_nano_answer_and_judge_requests_omit_reasoning_effort():
    calls = luna_and_nano_answer_and_judge_calls("gpt-5.4-nano")
    assert all("reasoning_effort" not in call for call in calls)


def test_run_model_constructs_client_inside_each_runs_own_loop(monkeypatch):
    from evals import run_eval

    constructed = []

    class FakeAsyncOpenAI:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.loop = asyncio.get_running_loop()
            self.used_loops = []
            self.closed = False
            constructed.append(self)

            async def create(**call_kwargs):
                self.used_loops.append(asyncio.get_running_loop())
                return completion(content="100 USD")

            self.chat = SimpleNamespace(completions=SimpleNamespace(create=create))

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            self.closed = True

    monkeypatch.setattr(run_eval, "AsyncOpenAI", FakeAsyncOpenAI)
    question = sample_question()
    first = asyncio.run(run_eval.run_model([question], "key-1", "model-a", 1, 4, False, 600))
    second = asyncio.run(run_eval.run_model([question], "key-1", "model-b", 1, 4, False, 600))
    assert [r.passed for r in first + second] == [True, True], [r.reasons for r in first + second]
    assert len(constructed) == 2
    assert constructed[0].loop is not constructed[1].loop
    for client in constructed:
        assert client.used_loops == [client.loop]
        assert client.kwargs == {"api_key": "key-1", "max_retries": 0}
        assert client.closed


def test_judge_fail_verdict_returns_false():
    client, _ = fake_openai_client(
        [completion(content='{"verdict": "fail", "reason": "wrong currency"}')]
    )

    async def run():
        return await judge_answer(client, "model-a", sample_question(), "100 SGD", RecordingThrottle())

    assert asyncio.run(run()) == (False, "wrong currency")