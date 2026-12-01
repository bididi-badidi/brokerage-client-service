# AGENTS.md

## Comments

- No code comments; delete them, don't add them.
- If a workaround needs a comment to justify it, fix the code instead.
- Encode constraints in types, tests, lint, or CI — never in prose.
- No lint or TypeScript suppressions (`eslint-disable`, `@ts-ignore`, `@ts-expect-error`); fix the underlying issue.

## Testing

- Test behavior, not implementation: assert what users observe; a test must fail when behavior breaks and survive internal refactors.
- Derive expected values from the requirement, never from a run of the code under test.
- Don't mock what you can run; mock only what can't run locally.
- Verify UI changes in the running app, not off a green build.
- Bug fix with a cheap test path: write the failing regression test first, confirm it fails, then fix.
- Never weaken assertions to match a wrong implementation.

## Debugging and fixes

- Fix root causes, not symptoms; trace to the first wrong decision in the code.
- Reproduce first; instrument and read actual state — don't guess.
- No symptom guards, retries, swallowed errors, or clamped values to hide bugs.
- Fix every instance of the pattern, not just the reported one.
- Every correction becomes structure: architecture first, then lint/test, then skill/rule; human review last.

## Shape of code

- No backward compatibility by default; no legacy fallbacks, shims, or dual-path support unless explicitly requested.
- Collapse one-caller wrappers and pass-through layers; no speculative indirection.
- Prefer pure functions, locals over fields, fields over module state; derive instead of sync.
- Pass object arguments, not positional (skip on hot paths).
- Error messages describe the failure state ("session not found"), not expectations ("session must exist").
- No `console.log` in shipped code; use structured logging with debuggable context.
- Delete dead code completely; no renamed `_vars` or "removed" tombstones.