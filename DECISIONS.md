# Decisions

Operator decisions for this take-home project. Newest section last. Each section is dated 2026-12-01.

## Product scope

2026-12-01

- Tool surface: 7 tools. `get_client_profile`, `get_holdings`, `get_trades`, `get_cash_balances` are client-isolated. `search_docs`, `read_doc`, `list_docs` are public. Rationale: chosen over a granular ~9-tool split for fewer model round-trips, with totals computed server-side in the same response.
- All three optional extras built: LLM eval harness, batching/latency/model-comparison, 12 extra edge-case questions. Rationale: complete the full optional scope.
- Extra questions live in `evals/extra_questions.jsonl`, not `data/`. Rationale: the briefing requires `data/` to stay read-only.

## Client identity / auth

2026-12-01

- `client_id` is treated as an auth token for the current implementation. An explicitly blank or whitespace-only `client_id` on any account tool must return a clear "unauthorized" error. Omitted/null `client_id` still defaults to the session client (`--client`), preserving briefing compatibility where the grading agent may call tools without an explicit id. Implementation pending at time of writing. Rationale: reject forged blank credentials without breaking grader calls that omit the id.
- Isolation stays enforced in code at a single choke point (`resolve_client`). No tool lists clients or aggregates across clients. Rationale: one enforcement point keeps isolation auditable.

## Evaluation

2026-12-01

- Eval provider: OpenAI. Gemini abandoned: free-tier 15 RPM quota wiped the first run, gemini-2.5 retired for new keys, Gemini 4 unreachable (503/429) on the operator key. Rationale: Gemini could not complete a run reliably.
- Cheap models only. Sol and Astra tiers banned without explicit operator go-ahead. Eval pair: gpt-6-luna (default) + gpt-5.4-nano. Rationale: keep eval cost bounded.
- Source scoring stays STRICT: every listed `expected_sources` filename must appear, even where question notes allow either-of-two (S07/S15/X02). Rationale: conservative; passing our scorer implies passing the grader.
- Stop tuning when remaining failures are model-capability limits, and document them honestly rather than chase them. Rationale: prompt changes cannot fix capability gaps.

## Licensing / submission

2026-12-01

- Proprietary all-rights-reserved LICENSE: view-only for job-application evaluation; `data/` excluded as Phillip Capital property. Rationale: the repo is public but the work and data are not open-source.
- Public GitHub repo for grading: github.com/bididi-badidi/brokerage-client-service. Submission by email to AI@phillip.com.sg (operator action). Rationale: grading requires repo access and an emailed submission.

## Engineering process

2026-12-01

- Orchestrator dispatches and verifies; writes no code. Coding delegated to poteto-style agents. Black-box testers fuzz the live interface. Fixes require a failing regression test first. Rationale: separate execution from verification and prove each fix.
- One verified commit per piece; no bulk commits. Decisions route to the operator. Rationale: each commit is independently verifiable and the operator owns direction.
- Behavior tests derive expectations from the briefing's sample answers, never from running the implementation. Rationale: tests must encode the requirement, not mirror the code.