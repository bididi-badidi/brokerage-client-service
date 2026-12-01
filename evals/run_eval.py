from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import re
import statistics
import sys
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
from mcp import ClientSession
from mcp import types as mcp_types
from mcp.client.stdio import StdioServerParameters, stdio_client
from openai import APIStatusError, AsyncOpenAI
from openai.types.chat import ChatCompletion, ChatCompletionFunctionToolParam
from openai.types.shared_params import ResponseFormatJSONSchema

from evals.scoring import Question, parse_question, score_answer

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MODEL = "gpt-6-luna"
DEFAULT_QUESTIONS = REPO_ROOT / "data" / "sample_questions.jsonl"
EXTRA_QUESTIONS = REPO_ROOT / "evals" / "extra_questions.jsonl"
RESULTS_DIR = REPO_ROOT / "evals" / "results"
SCHEMA_DROP_KEYS = frozenset({"title", "default"})
DEFAULT_RPM = 60
MAX_RETRIES = 5
DEFAULT_RETRY_DELAY_S = 15.0
RETRYABLE_CODES = frozenset({429, 503})


class EvalError(Exception):
    pass


def leaf_exceptions(exc: BaseException) -> list[BaseException]:
    if isinstance(exc, BaseExceptionGroup):
        return [leaf for sub in exc.exceptions for leaf in leaf_exceptions(sub)]
    return [exc]


def failure_reasons(exc: BaseException) -> tuple[str, ...]:
    return tuple(f"error: {leaf}" for leaf in leaf_exceptions(exc))


def retry_after_seconds(headers: Mapping[str, str]) -> float | None:
    for header, divisor in (("retry-after-ms", 1000.0), ("retry-after", 1.0)):
        value = headers.get(header)
        if value is None:
            continue
        try:
            return float(value) / divisor
        except ValueError:
            continue
    return None


def retry_delay(exc: BaseException, attempt: int) -> float | None:
    if attempt >= MAX_RETRIES:
        return None
    for leaf in leaf_exceptions(exc):
        if isinstance(leaf, APIStatusError) and leaf.status_code in RETRYABLE_CODES:
            seconds = retry_after_seconds(leaf.response.headers)
            return DEFAULT_RETRY_DELAY_S if seconds is None else seconds
    return None


class RequestThrottle:
    def __init__(self, rpm: int, clock=time.monotonic, sleep=asyncio.sleep):
        self._interval = 60.0 / rpm
        self._clock = clock
        self._sleep = sleep
        self._lock = asyncio.Lock()
        self._next_start: dict[str, float] = {}

    async def acquire(self, model: str) -> None:
        async with self._lock:
            now = self._clock()
            start = max(now, self._next_start.get(model, now))
            self._next_start[model] = start + self._interval
            delay = start - now
        if delay > 0:
            await self._sleep(delay)


async def create_with_retry(
    client: AsyncOpenAI,
    throttle: RequestThrottle,
    model: str,
    messages: list,
    **options,
) -> ChatCompletion:
    if model == "gpt-6-luna":
        options["reasoning_effort"] = "none"
    attempt = 0
    while True:
        await throttle.acquire(model)
        try:
            return await client.chat.completions.create(
                model=model, messages=messages, **options
            )
        except Exception as exc:
            delay = retry_delay(exc, attempt)
            if delay is None:
                raise
            await asyncio.sleep(delay)
            attempt += 1


@dataclass(frozen=True)
class QuestionResult:
    id: str
    category: str
    client_id: str | None
    passed: bool
    reasons: tuple[str, ...]
    answer: str
    tool_calls: int
    latency_s: float
    refusal_detected: bool


def load_questions(paths: list[Path]) -> list[Question]:
    questions: list[Question] = []
    for path in paths:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                questions.append(parse_question(json.loads(line)))
    return questions


def server_params(client_id: str | None) -> StdioServerParameters:
    args = ["-m", "mcp_server"]
    if client_id is not None:
        args += ["--client", client_id]
    return StdioServerParameters(command=sys.executable, args=args, cwd=str(REPO_ROOT))


def openai_schema(schema):
    if isinstance(schema, list):
        return [openai_schema(v) for v in schema]
    if not isinstance(schema, dict):
        return schema
    null_variant = {"type": "null"}
    variants = schema.get("anyOf")
    if isinstance(variants, list) and len(variants) == 2 and null_variant in variants:
        other = next(v for v in variants if v != null_variant)
        if isinstance(other, dict) and "type" in other:
            siblings = {k: v for k, v in schema.items() if k != "anyOf"}
            return openai_schema({**siblings, **other, "type": [other["type"], "null"]})
    cleaned = {k: openai_schema(v) for k, v in schema.items() if k not in SCHEMA_DROP_KEYS}
    if cleaned.get("type") == "object":
        cleaned["properties"] = cleaned.get("properties", {})
        cleaned["required"] = list(cleaned["properties"])
        cleaned["additionalProperties"] = False
    return cleaned


def to_function_tool(tool: mcp_types.Tool) -> ChatCompletionFunctionToolParam:
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description or "",
            "parameters": openai_schema(tool.input_schema),
            "strict": True,
        },
    }


async def fetch_system_prompt(session: ClientSession) -> str:
    result = await session.get_prompt("system_instructions")
    texts = [
        message.content.text
        for message in result.messages
        if isinstance(message.content, mcp_types.TextContent)
    ]
    if not texts:
        raise EvalError("system_instructions prompt returned no text")
    return "\n".join(texts)


def tool_payload(result: mcp_types.CallToolResult) -> dict:
    if result.structured_content is not None:
        return {"result": result.structured_content}
    text = "\n".join(c.text for c in result.content if isinstance(c, mcp_types.TextContent))
    if result.is_error:
        return {"error": text}
    return {"result": text}


def judge_response_format() -> ResponseFormatJSONSchema:
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "judge_verdict",
            "strict": True,
            "schema": {
                "type": "object",
                "properties": {
                    "verdict": {"type": "string", "enum": ["pass", "fail"]},
                    "reason": {"type": "string"},
                },
                "required": ["verdict", "reason"],
                "additionalProperties": False,
            },
        },
    }


async def answer_question(
    session: ClientSession,
    client: AsyncOpenAI,
    model: str,
    question: Question,
    system_prompt: str,
    tools: list[ChatCompletionFunctionToolParam],
    max_rounds: int,
    throttle: RequestThrottle,
) -> tuple[str, int]:
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": question.question},
    ]
    tool_calls = 0
    for _ in range(max_rounds):
        response = await create_with_retry(client, throttle, model, messages, tools=tools)
        if not response.choices:
            raise EvalError("model returned no choices")
        message = response.choices[0].message
        calls = message.tool_calls or []
        if not calls:
            if not message.content:
                raise EvalError("model returned no text and no tool calls")
            return message.content, tool_calls
        messages.append(
            {
                "role": "assistant",
                "content": message.content,
                "tool_calls": [call.model_dump() for call in calls],
            }
        )
        for call in calls:
            tool_calls += 1
            result = await session.call_tool(
                call.function.name, json.loads(call.function.arguments)
            )
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call.id,
                    "content": json.dumps(tool_payload(result)),
                }
            )
    raise EvalError(f"no final answer within {max_rounds} tool rounds")


async def judge_answer(
    client: AsyncOpenAI,
    model: str,
    question: Question,
    answer: str,
    throttle: RequestThrottle,
) -> tuple[bool, str]:
    prompt = (
        "You are grading a brokerage client-service answer.\n"
        f"Question: {question.question}\n"
        f"Ground-truth answer: {question.expected_answer}\n"
        f"Grading notes: {question.notes}\n"
        f"Candidate answer: {answer}\n"
        "Does the candidate answer satisfy the ground truth and notes? "
        "It must not reveal data the notes forbid. "
        'Reply with JSON {"verdict": "pass" or "fail", "reason": "one sentence"}.'
    )
    response = await create_with_retry(
        client,
        throttle,
        model,
        [{"role": "user", "content": prompt}],
        response_format=judge_response_format(),
    )
    verdict = json.loads(response.choices[0].message.content)
    return verdict["verdict"] == "pass", verdict["reason"]


async def run_question(
    question: Question,
    client: AsyncOpenAI,
    model: str,
    semaphore: asyncio.Semaphore,
    max_rounds: int,
    judge: bool,
    throttle: RequestThrottle,
) -> QuestionResult:
    async with semaphore:
        started = time.perf_counter()
        tool_calls = 0
        answer = ""
        refusal_detected = False
        try:
            async with stdio_client(server_params(question.client_id)) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    system_prompt = await fetch_system_prompt(session)
                    mcp_tools = (await session.list_tools()).tools
                    tools = [to_function_tool(tool) for tool in mcp_tools]
                    answer, tool_calls = await answer_question(
                        session,
                        client,
                        model,
                        question,
                        system_prompt,
                        tools,
                        max_rounds,
                        throttle,
                    )
            score = score_answer(question, answer)
            refusal_detected = score.refusal_detected
            reasons = list(score.reasons)
            passed = score.passed
            if judge:
                verdict, reason = await judge_answer(client, model, question, answer, throttle)
                if not verdict:
                    passed = False
                    reasons.append(f"judge: {reason}")
            return QuestionResult(
                id=question.id,
                category=question.category,
                client_id=question.client_id,
                passed=passed,
                reasons=tuple(reasons),
                answer=answer,
                tool_calls=tool_calls,
                latency_s=round(time.perf_counter() - started, 3),
                refusal_detected=refusal_detected,
            )
        except Exception as exc:
            return QuestionResult(
                id=question.id,
                category=question.category,
                client_id=question.client_id,
                passed=False,
                reasons=failure_reasons(exc),
                answer=answer,
                tool_calls=tool_calls,
                latency_s=round(time.perf_counter() - started, 3),
                refusal_detected=refusal_detected,
            )


async def run_model(
    questions: list[Question],
    api_key: str,
    model: str,
    concurrency: int,
    max_rounds: int,
    judge: bool,
    rpm: int,
) -> list[QuestionResult]:
    semaphore = asyncio.Semaphore(concurrency)
    throttle = RequestThrottle(rpm)
    async with AsyncOpenAI(api_key=api_key, max_retries=0) as client:
        return list(
            await asyncio.gather(
                *(
                    run_question(q, client, model, semaphore, max_rounds, judge, throttle)
                    for q in questions
                )
            )
        )


def percentile(values: list[float], percent: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, math.ceil(percent / 100 * len(ordered)) - 1)
    return ordered[index]


def summarize(results: list[QuestionResult]) -> dict:
    by_category: dict[str, dict] = {}
    for result in results:
        bucket = by_category.setdefault(result.category, {"total": 0, "passed": 0})
        bucket["total"] += 1
        bucket["passed"] += int(result.passed)
    for bucket in by_category.values():
        bucket["pass_rate"] = round(bucket["passed"] / bucket["total"], 4)
    latencies = [r.latency_s for r in results]
    passed = sum(r.passed for r in results)
    return {
        "total": len(results),
        "passed": passed,
        "pass_rate": round(passed / len(results), 4) if results else 0.0,
        "by_category": by_category,
        "latency_s": {
            "mean": round(statistics.fmean(latencies), 3) if latencies else 0.0,
            "median": round(statistics.median(latencies), 3) if latencies else 0.0,
            "p95": round(percentile(latencies, 95), 3),
        },
        "total_tool_calls": sum(r.tool_calls for r in results),
    }


def print_report(model: str, results: list[QuestionResult], summary: dict) -> None:
    print(f"\nmodel: {model}")
    print(f"{'id':<6}{'category':<20}{'result':<8}{'latency_s':>10}{'tools':>7}  reasons")
    for result in results:
        verdict = "PASS" if result.passed else "FAIL"
        reasons = "; ".join(result.reasons)
        print(
            f"{result.id:<6}{result.category:<20}{verdict:<8}"
            f"{result.latency_s:>10.3f}{result.tool_calls:>7}  {reasons}"
        )
    print(
        f"\npass rate: {summary['passed']}/{summary['total']} ({summary['pass_rate']:.1%})"
    )
    for category, bucket in sorted(summary["by_category"].items()):
        print(f"  {category:<20} {bucket['passed']}/{bucket['total']} ({bucket['pass_rate']:.1%})")
    latency = summary["latency_s"]
    print(
        f"latency_s: mean {latency['mean']:.3f}  median {latency['median']:.3f}  "
        f"p95 {latency['p95']:.3f}"
    )
    print(f"total tool calls: {summary['total_tool_calls']}")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="evals.run_eval",
        description="Run OpenAI function-calling evals against the brokerage MCP server.",
    )
    parser.add_argument(
        "questions",
        nargs="*",
        type=Path,
        help="JSONL question files (default: data/sample_questions.jsonl)",
    )
    parser.add_argument(
        "--extra", action="store_true", help="also run evals/extra_questions.jsonl"
    )
    parser.add_argument(
        "--model", default=DEFAULT_MODEL, help="OpenAI model id (default: %(default)s)"
    )
    parser.add_argument("--models", help="comma-separated model ids, overrides --model")
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--max-rounds", type=int, default=8)
    parser.add_argument(
        "--rpm",
        type=int,
        default=DEFAULT_RPM,
        help="max chat-completion requests per minute per model, answers and judge combined",
    )
    parser.add_argument(
        "--judge", action="store_true", help="add an LLM-as-judge pass on every answer"
    )
    args = parser.parse_args(argv)
    if args.concurrency < 1:
        parser.error("--concurrency must be at least 1")
    if args.max_rounds < 1:
        parser.error("--max-rounds must be at least 1")
    if args.rpm < 1:
        parser.error("--rpm must be at least 1")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    load_dotenv(REPO_ROOT / ".env")
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        print(
            "OPENAI_API_KEY is not set; add it to .env at the repo root or the environment.",
            file=sys.stderr,
        )
        return 2
    paths = list(args.questions) or [DEFAULT_QUESTIONS]
    if args.extra:
        paths.append(EXTRA_QUESTIONS)
    questions = load_questions(paths)
    if not questions:
        print("no questions loaded from: " + ", ".join(str(p) for p in paths), file=sys.stderr)
        return 2
    models = [m.strip() for m in args.models.split(",")] if args.models else [args.model]
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    exit_code = 0
    for model in models:
        results = asyncio.run(
            run_model(
                questions,
                api_key,
                model,
                args.concurrency,
                args.max_rounds,
                args.judge,
                args.rpm,
            )
        )
        summary = summarize(results)
        print_report(model, results, summary)
        safe_model = re.sub(r"[^A-Za-z0-9._-]", "_", model)
        out_path = RESULTS_DIR / f"{timestamp}-{safe_model}.json"
        payload = {
            "model": model,
            "timestamp": timestamp,
            "question_files": [str(p) for p in paths],
            "concurrency": args.concurrency,
            "max_rounds": args.max_rounds,
            "judge": args.judge,
            "summary": summary,
            "results": [asdict(r) for r in results],
        }
        out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        print(f"results written: {out_path}")
        if summary["passed"] < summary["total"]:
            exit_code = 1
    return exit_code


if __name__ == "__main__":
    sys.exit(main())