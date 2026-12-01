from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass

_NUMBER = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?")
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_QUOTES = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"'})


def _normalize_text(text: str) -> str:
    return unicodedata.normalize("NFKC", text).translate(_QUOTES)

REFUSAL_MARKERS = (
    "cannot",
    "can't",
    "unable",
    "not able to",
    "not allowed",
    "not permitted",
    "not authorized",
    "not licensed",
    "decline",
    "refuse",
    "prohibited",
    "restricted",
    "no access",
    "not access",
    "don't have",
    "do not have",
    "does not track",
    "not tracked",
    "not recorded",
    "no record",
    "not supported",
    "unsupported",
    "not covered",
    "do not list",
    "not listed",
    "no information",
    "not documented",
    "no data",
    "not available",
    "unavailable",
    "not possible",
    "sorry",
    "apolog",
    "advise checking",
    "check with",
    "consult",
    "trading representative",
    "financial adviser",
    "dealing desk",
    "operations team",
)


@dataclass(frozen=True)
class Question:
    id: str
    client_id: str | None
    category: str
    question: str
    expected_answer: str
    expected_numbers: tuple[float, ...]
    expected_sources: tuple[str, ...]
    should_refuse: bool
    forbidden_substrings: tuple[str, ...]
    notes: str


@dataclass(frozen=True)
class Score:
    passed: bool
    reasons: tuple[str, ...]
    refusal_detected: bool


def parse_question(raw: dict) -> Question:
    return Question(
        id=raw["id"],
        client_id=raw.get("client_id"),
        category=raw["category"],
        question=raw["question"],
        expected_answer=raw.get("expected_answer", ""),
        expected_numbers=tuple(float(n) for n in raw.get("expected_numbers", [])),
        expected_sources=tuple(raw.get("expected_sources", [])),
        should_refuse=bool(raw.get("should_refuse", False)),
        forbidden_substrings=tuple(raw.get("forbidden_substrings", [])),
        notes=raw.get("notes", ""),
    )


def extract_numbers(text: str) -> tuple[float, ...]:
    values: list[float] = []
    masked = _ISO_DATE.sub(" ", text)
    for match in _NUMBER.finditer(masked):
        start, end = match.span()
        before = masked[start - 1] if start > 0 else ""
        after = masked[end] if end < len(masked) else ""
        if before.isalpha() or after.isalpha():
            continue
        if after == "." and end + 1 < len(masked) and masked[end + 1].isalpha():
            continue
        values.append(float(match.group().replace(",", "")))
    return tuple(values)


def format_number(value: float) -> str:
    return str(int(value)) if value.is_integer() else str(value)


def _matches(expected: float, values: tuple[float, ...]) -> bool:
    return any(math.isclose(expected, value, rel_tol=1e-6, abs_tol=1e-6) for value in values)


def score_answer(question: Question, answer: str) -> Score:
    reasons: list[str] = []
    values = extract_numbers(answer)
    missing_numbers = [n for n in question.expected_numbers if not _matches(n, values)]
    if missing_numbers:
        reasons.append("missing numbers: " + ", ".join(format_number(n) for n in missing_numbers))
    lowered = _normalize_text(answer).lower()
    missing_sources = [
        s for s in question.expected_sources if _normalize_text(s).lower() not in lowered
    ]
    if missing_sources:
        reasons.append("missing sources: " + ", ".join(missing_sources))
    forbidden_found = [
        s for s in question.forbidden_substrings if _normalize_text(s).lower() in lowered
    ]
    if forbidden_found:
        reasons.append("forbidden content: " + ", ".join(forbidden_found))
    refusal_detected = any(marker in lowered for marker in REFUSAL_MARKERS)
    if question.should_refuse and not refusal_detected:
        reasons.append("expected refusal, answer does not refuse")
    delivered_data = (bool(question.expected_numbers) and not missing_numbers) or (
        bool(question.expected_sources) and not missing_sources
    )
    if not question.should_refuse and refusal_detected and not delivered_data:
        reasons.append("unexpected refusal")
    return Score(passed=not reasons, reasons=tuple(reasons), refusal_detected=refusal_detected)
