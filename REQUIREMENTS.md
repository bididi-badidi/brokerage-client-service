# Requirements

## Overview

Build a small MCP (Model Context Protocol) server that helps a brokerage's client service team look up client account information and product details. Aim to spend around 3–5 hours on this.

Use case: a service officer has a client's profile open on screen and asks an AI assistant questions such as "What are client C023's SG equity holdings and their total market value?" or "What are the fees for US trading?" The assistant answers using this MCP server.

## Data provided

Supplied in a `data/` folder alongside the briefing. Treat it as **read-only** and keep it at the **repo root**. All data is synthetic.

| Item | Contents |
| --- | --- |
| `data/brokerage.db` | SQLite database with ~50 synthetic clients, their holdings, 2 years of trade history, and cash balances in SGD, USD, and HKD |
| `data/docs/` | 5–8 short Markdown files covering product factsheets, a fee schedule, account rules, and an FAQ |
| `data/sample_questions.jsonl` | 15 example questions showing what the grading agent will ask — account lookups, fee/policy questions, contradictory docs, cross-client traps, advice requests, and unanswerable questions |

## Core requirements

### Server

- [ ] stdio MCP server, written in Python.
- [ ] Can be started from the repo root with:
  - `uv run python -m mcp_server`
  - `uv run python -m mcp_server --client C023`

### Account data tools (`data/brokerage.db`)

- [ ] Look up a client's holdings, trade history, and cash balances.
- [ ] Simple summaries: totals, counts.
- [ ] Filtering by market, currency, or date.
- [ ] All math done in Python.
- [ ] Outputs are clear and carry currencies and units.

### Document lookup tools (`data/docs/`)

- [ ] Search and read the Markdown files.
- [ ] No embeddings or vector database needed.
- [ ] Always return the source filename alongside the content, so the assistant can cite where each answer came from.

### Error handling

- [ ] Bad input or a request for something that doesn't exist returns a clear, useful error message instead of crashing.

### Client isolation (enforced in code)

- [ ] Started with `--client C023`: every account tool touches only C023's data — even if the model passes or asks for another client ID.
- [ ] Started without `--client`: account tools refuse with a clear error.
- [ ] No way to list all clients or run queries across multiple clients.

### System prompt

- [ ] Expose an MCP prompt named `system_instructions`, which the grading agent fetches and uses as its system prompt. It must instruct the assistant to:
  - **No investment advice** — turn down questions like "Should I buy X?" and briefly explain why.
  - **Citations and conflicting docs** — cite the `data/docs/` filename(s) used. Some docs are outdated or contradict each other, so surface both files and flag the conflict rather than silently picking one.
  - **Missing information** — state clearly when the database or documents don't have enough information to answer, rather than guessing.

### Setup and tooling

- [ ] Use `uv` with a pinned Python version (`.python-version`, Python 3.11+).
- [ ] Commit `uv.lock` — the repo must clone and `uv sync` without dependency troubleshooting.
- [ ] Use the official Python MCP SDK (`mcp`).

## Optional extras

- [ ] **Evaluation scripts** — connect an LLM to the server, run `data/sample_questions.jsonl`, and score the answers (programmatically and/or LLM-as-a-judge).
- [ ] **Batching and benchmarking** — run questions in batches/parallel, track latency or tool-call accuracy, or compare a couple of models.
- [ ] **Additional test questions** — extra edge cases in a separate file alongside `data/sample_questions.jsonl`.

## What to submit

A link to a **public GitHub repository** containing:

- [ ] The `mcp_server` package, runnable via `uv run python -m mcp_server [--client <id>]`.
- [ ] `pyproject.toml`, `.python-version`, `uv.lock`, and a short `README.md` with setup instructions.
- [ ] `WRITEUP.md` describing the approach and any optional extras added.
