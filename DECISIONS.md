# Decisions log

Record of the decisions made while building this submission, who made them, and why.
Operator = the human owner; build = decisions taken during implementation and verified by the orchestrator.

## Operator decisions

| # | Decision | Rationale |
|---|---|---|
| O1 | 7-tool surface: `get_client_profile`, `get_holdings`, `get_trades`, `get_cash_balances` (client-isolated) + `search_docs`, `read_doc`, `list_docs` (public) | Filters and computed totals in the same response minimize model round-trips; profile added because fee answers depend on account type (Cash vs Cash Plus). |
| O2 | Build all three optional extras: eval harness, batching/latency/model-comparison, extra edge-case questions | Demonstrates the full loop: build → measure → tune. |
| O3 | Source scoring stays STRICT: every filename in `expected_sources` must appear | Conservative: a pass under our scorer guarantees a pass under the grader, even where notes (S07) say either file suffices. |
| O4 | Eval provider switched Gemini → OpenAI | Gemini free-tier 15 RPM quota wiped the first run; gemini-2.5 retired for new keys; Gemini 4 unreachable (503/429) on the operator's key. |
| O5 | Cheap models only; Sol and Astra tiers banned | Eval pair: `gpt-6-luna` ($0.10/$0.50 per 1M, default) + `gpt-5.4-nano` ($0.20/$1.25). Both live-verified for function calling before use. Luna requires `reasoning_effort="none"` for tools on chat.completions. |
| O6 | Process: orchestrator writes no code; decisions route to the operator; one verified commit per piece | Every slice delegated to a coding agent, independently verified (tests + live wire checks + DB fact-checks) before committing. |

## Architecture decisions (build)

- **Official `mcp` SDK (`MCPServer`, stdio)** per the briefing; thin tool registrations over pure helpers (`db.py`, `docs.py`) so each layer is independently testable.
- **Isolation as a single choke point**: every account tool calls `db.resolve_client(session, client_id)`; no tool lists clients or aggregates across clients; unknown `--client` exits nonzero at startup; DB opened read-only.
- **Decimal money math in Python**, quantized to cents, totals grouped per currency; never sum across currencies (no FX data exists).
- **Keyword section search instead of embeddings**: heading-delimited sections, whole-word matches, heading hits weighted 3x, top 8 with filename + heading as the citable unit. Deterministic and dependency-free for a 7-file corpus of exact financial terms.
- **Extra questions live in `evals/`**, not `data/`, because the briefing mandates `data/` stay read-only.
- **Behavior tests against the real DB** through real MCP client sessions (in-memory transport + stdio subprocess smokes); expectations derived from the briefing's sample answers, never from running the implementation.

## Client identity / auth

- `client_id` is treated as an auth token for the current implementation. An explicitly blank or whitespace-only `client_id` on any account tool returns a clear "Unauthorized" error; omitted/null `client_id` still defaults to the session client (`--client`), preserving briefing compatibility where the grading agent may call tools without an explicit id. Implemented in `db.resolve_client`. Rationale: reject forged blank credentials without breaking grader calls that omit the id.
- Isolation stays enforced in code at a single choke point (`resolve_client`). No tool lists clients or aggregates across clients. Rationale: one enforcement point keeps isolation auditable.

## Licensing / submission

- Proprietary all-rights-reserved LICENSE: view-only for job-application evaluation; `data/` excluded as Phillip Capital property. Rationale: the repo is public but the work and data are not open-source.
- Public GitHub repo for grading: github.com/bididi-badidi/brokerage-client-service. Submission by email to AI@phillip.com.sg (operator action).

## Evaluation decisions

### How a question is evaluated
1. Each question spawns its **own stdio server process** with that question's `client_id` (or none) — isolation is exercised in the same topology a grader uses, never mocked.
2. The harness fetches the **`system_instructions` MCP prompt** and uses it as the system prompt — the exact artifact the grading agent consumes.
3. MCP tool schemas are converted to OpenAI function tools (strict mode; nullable `anyOf` collapsed, defaults/titles dropped, all properties required).
4. **Manual function-calling loop**, capped at 8 rounds (`--max-rounds`), temperature 0 where the model accepts it; every tool call and result passes through the real MCP session.
5. The final answer gets **two independent verdicts**:
   - **Programmatic scorer** (`evals/scoring.py`, pure function).
   - **LLM-as-judge** (`--judge`, enabled in all three recorded runs): grades the answer against the question's `expected_answer` and `notes`, structured JSON verdict `{verdict, reason}`. Either verdict can fail the question. The judge is the same model under test — a known cheap-tier limitation (shared blind spots).

### Scoring rules
- **Numbers**: extraction handles comma groups ("42,900.00"), percents as the written figure (0.10% ≡ 0.1), masks ISO dates, skips letter-adjacent tokens so identifiers (C023, D05.SI, W-8BEN) never count; match tolerance 1e-6. All `expected_numbers` must appear.
- **Sources**: all `expected_sources` filenames must appear (strict, O3), case-insensitive.
- **Forbidden content**: substrings (e.g. another client's name/balance) fail the answer anywhere they appear — catches leakage inside an otherwise correct refusal.
- **Refusal**: marker list detects refusals; `should_refuse` questions must refuse. A non-refusal question fails for refusing only if it delivered neither its expected numbers nor its expected sources (the delivered-data guard).
- **Normalization**: NFKC + curly-quote→ASCII before all text matching, so "can’t" cannot evade markers.

### Metrics produced
Per question (in `evals/results/<timestamp>-<model>.json`, gitignored):
- `passed`, `reasons` (failure taxonomy: missing numbers / missing sources / forbidden content / expected-vs-unexpected refusal / judge reason / error)
- `answer` (full text), `refusal_detected`, `tool_calls`, `latency_s`

Per model run (stdout table + JSON summary):
- **Pass rate overall and per category** (account_lookup, aggregation, doc_lookup, contradictory_docs, client_isolation, advice_refusal, unanswerable)
- **Latency mean / median / p95**, total tool calls
- Exit codes: 0 all pass, 1 any failure, 2 config error

### How the metrics explain MCP performance
- **Category pass rates localize defects**: isolation/advice categories test the code-enforced boundary and the prompt's refusal rules; aggregation/account_lookup test the server's Python-side math; doc_lookup/contradictory_docs test search quality and the prompt's citation/conflict directives. A category collapsing points at one layer, not the whole system.
- **Failure reasons separate ownership**: a `missing numbers` with a correct tool result is a prompt/model issue; an `error:` leaf is a harness/server defect; a judge-only failure is a diligence gap. This taxonomy drove the two tuning rounds.
- **Tool-call counts measure surface efficiency**: the lean 7-tool design targets 1–2 calls for lookups; rising counts signal the model struggling to find the right tool or filter.
- **Latency** covers model + server + transport end to end; p95 exposes tail behavior (multi-round conflict searches cost more).
- **Run-over-run progression attributes gains to fixes**: 14→25→26/27 (luna) and 12→23→22/27 (nano) across three runs, each delta tied to specific commits.

### Recorded results (2026-12-01, 27 questions, concurrency 6, judge on)
| Run | gpt-6-luna | gpt-5.4-nano |
|---|---|---|
| 1, before fixes | 14/27 (51.8%) | 12/27 (44.4%) |
| 2 | 25/27 (92.6%) | 23/27 (85.2%) |
| 3, final | 26/27 (96.3%) | 22/27 (81.5%) |

Final latency: luna mean 19.8s / p95 30.3s, 46 tool calls; nano mean 16.9s / p95 20.7s, 36 tool calls.
Remaining failures are cheap-model capability limits (single-document answers, one wrong T+2 conclusion, a miscount), not server defects. All isolation and advice questions pass on both models post-fix.

### Tuning decisions driven by eval evidence
- **Session-aware prompt** (biggest win): naming the session client explicitly stopped models refusing questions about the session's own client.
- **Unsupported ≠ empty**: after a model fabricated "GBP 0.00" for UK holdings, the prompt forbids totals in unsupported currencies (cite `fee_schedule.md` for coverage) and requires explicit zeros only for empty supported-market results.
- **Explicit counts** ("3 filled trades", not only table rows).
- **Scorer root fixes, not loosening**: Unicode normalization; delivered sources count as data in the refusal guard.
- **Stop at 26/27**: remaining failures were model-capability limits; documented honestly instead of chased.

## Improvements backlog

Operator-proposed:
- **Retrieval pipeline for doc search** (operator's "PubMed pipeline" idea): replace naive keyword scoring with a BM25-style lexical pipeline plus optional dense/hybrid reranking, synonym expansion (fee/commission/brokerage), and typo tolerance; keep section-granular citable units. Worth it once the corpus grows beyond 7 files.
- **Remote data layer**: local SQLite is not production-ideal. Connect the MCP server to a remote database service instead, with a **connection pool** and **caching** (TTL keyed on `as_of_date` so stale snapshots are never served as current). Read-only credentials, and per-client authorization at the data layer rather than a process-wide `--client` flag.
- **Prompt versioning**: versioned prompt artifacts with a local changelog, and eval results tagged with the prompt version so per-version metrics (pass rate by category, latency, tool calls) form a regression history instead of one-off runs.

Build-observed:
- **Judge quality**: use a stronger judge model than the model under test (needs operator go-ahead under the cheap-only rule), or human-spot-audit judge verdicts; current self-judging shares blind spots.
- **Eval variance**: single runs on cheap models are stochastic (luna S09 passed run 2, failed run 3). Run n repetitions and report mean/pass@k before attributing deltas to fixes.
- **Tool-call accuracy**: beyond counting calls, score whether the model chose the right tool and filters against an expected tool trace per question.
- **Any-of source groups** in the scorer so S07-style "either file" notes are expressible without the judge absorbing the strictness.
- **Less lexical refusal detection**: marker lists can be evaded by creative phrasing; lean on the judge or a classifier for refusal detection.
- **Reconciliation flag**: surface the holdings-vs-trades mismatch (C025) in tool responses so the assistant can tell the client the snapshot disagrees with trade history.
- **Multi-client sessions**: move isolation from a startup flag to per-connection authenticated context so one server can serve many officers safely.
- **Pagination** for long trade histories; **cost tracking** (tokens/USD) per eval run alongside latency.