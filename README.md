# Brokerage client-service MCP server

A stdio MCP server for brokerage client service, built on the official Python SDK (`mcp` 2.3.0, `MCPServer`). It exposes account lookups for a single client and a public knowledge base over the assessment's SQLite database and Markdown documents. See [WRITEUP.md](WRITEUP.md) for the design decisions.

## Setup

Requires [uv](https://docs.astral.sh/uv/). Python 3.12 is pinned in `.python-version` and `uv.lock` is committed.

```sh
uv sync
```

## Running the server

```sh
uv run python -m mcp_server
uv run python -m mcp_server --client C023
```

The server speaks MCP over stdio. Without `--client`, the account tools refuse every call and only the document tools work. With `--client C023`, the account tools serve C023 and refuse any other client id. An unknown `--client` id exits nonzero at startup with a message on stderr.

## Tools

Account tools (require `--client`, serve only that client):

- `get_client_profile` returns name, account type, risk profile, residency, and opening date.
- `get_holdings` lists positions with per-position market value and `totals_by_currency`; filters by `market` (SG, US, HK) and `asset_class` (Equity, ETF, REIT).
- `get_trades` lists trades with counts (total, filled, cancelled) and commission totals by currency; filters by `status`, `market`, `side`, `ticker`, and an inclusive `date_from`..`date_to` range.
- `get_cash_balances` lists one row per currency including zero balances; filters by `currency` (SGD, USD, HKD).

Knowledge base tools (always available):

- `search_docs` returns up to 8 matching sections, best first, with heading matches weighted 3x; each result carries filename, section heading, content, and score.
- `read_doc` returns a document's full text by filename.
- `list_docs` lists the 7 documents with filenames and titles.

Enum filters are case-insensitive. All money math runs in Python with `Decimal` quantized to cents, and every amount carries its currency label. The SQLite database is opened read-only.

## Prompt

The server exposes one MCP prompt, `system_instructions` (no arguments). It tells the assistant to answer only from the tools, decline investment advice with a licensed-representative referral, cite document filenames, surface conflicting documents with their last-updated dates (newer wins), admit missing information, respect client isolation, and never sum across currencies.

## Tests

```sh
uv run pytest
```

119 tests. Account, document, and prompt tests drive real MCP client sessions over the SDK's in-memory transport against the real database, with no mocks. Two smoke tests spawn the actual stdio subprocess. Expectations come from the assessment's sample answers, not from running the code.

## Evals

`evals/run_eval.py` runs an OpenAI (ChatGPT) function-calling loop against the server, using the `system_instructions` prompt and programmatic scoring. It needs `OPENAI_API_KEY` in `.env` at the repo root (gitignored) or the environment.

```sh
uv run python -m evals.run_eval --extra --models gpt-6-luna,gpt-5.4-nano --concurrency 6 --judge
```

This runs the 15 sample questions plus the 12 extra edge-case questions in `evals/extra_questions.jsonl`, on both models, with an optional LLM-as-judge pass (`--judge`). Without flags it runs `data/sample_questions.jsonl` on `gpt-6-luna`. `--rpm` (default 60) spaces API requests per model, judge calls included, and 429/503 responses are retried with a bounded backoff that honors the server's `retry-after` hints. The report shows per-question pass/fail, latency, and tool-call counts, plus mean/median/p95 latency and per-category pass rates. Results JSON lands in `evals/results/` (gitignored). Measured on 2026-12-01 across all 27 questions with `--concurrency 6 --judge`: gpt-6-luna 26/27, gpt-5.4-nano 22/27. See [WRITEUP.md](WRITEUP.md) for the run progression and remaining failures.

## Repo layout

```
mcp_server/    server.py (tools + prompt), db.py (SQL + money helpers), docs.py (search), __main__.py (stdio entrypoint)
data/          assessment data, unmodified: brokerage.db, docs/*.md, sample_questions.jsonl
evals/         run_eval.py, scoring.py, extra_questions.jsonl
tests/         MCP-session behavior tests, stdio smoke tests, scoring unit tests
```

## License

Proprietary, all rights reserved, viewable only for evaluation of the author's job application; see [LICENSE](LICENSE). The `data/` directory belongs to Phillip Capital.