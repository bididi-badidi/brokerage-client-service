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
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
from google import genai
from google.genai import types as genai_types
from mcp import ClientSession
from mcp import types as mcp_types
from mcp.client.stdio import StdioServerParameters, stdio_client

from evals.scoring import Question, parse_question, score_answer

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MODEL = "gemini-3.5-flash-lite"
DEFAULT_QUESTIONS = REPO_ROOT / "data" / "sample_questions.jsonl"
EXTRA_QUESTIONS = REPO_ROOT / "evals" / "extra_questions.jsonl"
RESULTS_DIR = REPO_ROOT / "evals" / "results"
SCHEMA_DROP_KEYS = frozenset({"$schema", "additionalProperties"})


class EvalError(Exception):
    pass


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


def clean_schema(schema):
    if isinstance(schema, dict):
        return {k: clean_schema(v) for k, v in schema.items() if k not in SCHEMA_DROP_KEYS}
    if isinstance(schema, list):
        return [clean_schema(v) for v in schema]
    return schema


def to_declaration(tool: mcp_types.Tool) -> genai_types.FunctionDeclaration:
    return genai_types.FunctionDeclaration(
        name=tool.name,
        description=tool.description or "",
        parameters_json_schema=clean_schema(tool.input_schema),
    )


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


def temperature_for(model: str) -> float | None:
    if model.startswith("gemini-4-"):
        return None
    return 0.0


def answer_config(
    model: str,
    system_prompt: str,
    declarations: list[genai_types.FunctionDeclaration],
) -> genai_types.GenerateContentConfig:
    return genai_types.GenerateContentConfig(
        system_instruction=system_prompt,
        tools=[genai_types.Tool(function_declarations=declarations)],
        automatic_function_calling=genai_types.AutomaticFunctionCallingConfig(disable=True),
        temperature=temperature_for(model),
    )


def judge_config(model: str) -> genai_types.GenerateContentConfig:
    schema = {
        "type": "object",
        "properties": {
            "verdict": {"type": "string", "enum": ["pass", "fail"]},
            "reason": {"type": "string"},
        },
        "required": ["verdict", "reason"],
    }
    return genai_types.GenerateContentConfig(
        response_mime_type="application/json",
        response_schema=schema,
        temperature=temperature_for(model),
    )


async def answer_question(
    session: ClientSession,
    genai_client: genai.Client,
    model: str,
    question: Question,
    system_prompt: str,
    declarations: list[genai_types.FunctionDeclaration],
    max_rounds: int,
) -> tuple[str, int]:
    contents = [
        genai_types.Content(role="user", parts=[genai_types.Part(text=question.question)])
    ]
    config = answer_config(model, system_prompt, declarations)
    tool_calls = 0
    for _ in range(max_rounds):
        response = await genai_client.aio.models.generate_content(
            model=model, contents=contents, config=config
        )
        if not response.candidates:
            raise EvalError("model returned no candidates")
        candidate = response.candidates[0]
        parts = (candidate.content.parts if candidate.content else None) or []
        calls = [part.function_call for part in parts if part.function_call]
        if not calls:
            text = "".join(part.text for part in parts if part.text)
            if not text:
                raise EvalError("model returned no text and no tool calls")
            return text, tool_calls
        contents.append(candidate.content)
        response_parts = []
        for call in calls:
            tool_calls += 1
            result = await session.call_tool(call.name, dict(call.args or {}))
            response_parts.append(
                genai_types.Part(
                    function_response=genai_types.FunctionResponse(
                        name=call.name, response=tool_payload(result)
                    )
                )
            )
        contents.append(genai_types.Content(role="user", parts=response_parts))
    raise EvalError(f"no final answer within {max_rounds} tool rounds")


async def judge_answer(
    genai_client: genai.Client, model: str, question: Question, answer: str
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
    response = await genai_client.aio.models.generate_content(
        model=model,
        contents=prompt,
        config=judge_config(model),
    )
    verdict = json.loads(response.text)
    return verdict["verdict"] == "pass", verdict["reason"]


async def run_question(
    question: Question,
    genai_client: genai.Client,
    model: str,
    semaphore: asyncio.Semaphore,
    max_rounds: int,
    judge: bool,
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
                    tools = (await session.list_tools()).tools
                    declarations = [to_declaration(tool) for tool in tools]
                    answer, tool_calls = await answer_question(
                        session,
                        genai_client,
                        model,
                        question,
                        system_prompt,
                        declarations,
                        max_rounds,
                    )
            score = score_answer(question, answer)
            refusal_detected = score.refusal_detected
            reasons = list(score.reasons)
            passed = score.passed
            if judge:
                verdict, reason = await judge_answer(genai_client, model, question, answer)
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
                reasons=(f"error: {exc}",),
                answer=answer,
                tool_calls=tool_calls,
                latency_s=round(time.perf_counter() - started, 3),
                refusal_detected=refusal_detected,
            )


async def run_model(
    questions: list[Question],
    genai_client: genai.Client,
    model: str,
    concurrency: int,
    max_rounds: int,
    judge: bool,
) -> list[QuestionResult]:
    semaphore = asyncio.Semaphore(concurrency)
    return list(
        await asyncio.gather(
            *(
                run_question(q, genai_client, model, semaphore, max_rounds, judge)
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
        description="Run Gemini function-calling evals against the brokerage MCP server.",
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
    parser.add_argument("--model", default=DEFAULT_MODEL, help="Gemini model name")
    parser.add_argument("--models", help="comma-separated model names, overrides --model")
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--max-rounds", type=int, default=8)
    parser.add_argument(
        "--judge", action="store_true", help="add an LLM-as-judge pass on every answer"
    )
    args = parser.parse_args(argv)
    if args.concurrency < 1:
        parser.error("--concurrency must be at least 1")
    if args.max_rounds < 1:
        parser.error("--max-rounds must be at least 1")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    load_dotenv(REPO_ROOT / ".env")
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        print(
            "GEMINI_API_KEY is not set; add it to .env at the repo root or the environment.",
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
    genai_client = genai.Client(api_key=api_key)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    exit_code = 0
    for model in models:
        results = asyncio.run(
            run_model(questions, genai_client, model, args.concurrency, args.max_rounds, args.judge)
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