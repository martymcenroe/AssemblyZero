# Implementation report: batch D65 (#3181, #3184)

Base: origin/main `9ec89d87`. Worktree `AssemblyZero-3181`, branch `3181-d65-protection-audit-pacing-ref-age`. No version bump (0.1.0).

## #3181: the protection audit never reads a rate-limited 403 as PROTECTED

`tools/github_protection_audit.py`:
- `gh_api` runs `gh api -X <method> <endpoint> --include` up to `RATE_LIMIT_RETRIES + 1` (4) times. It keeps the status-line parse and its `ValueError` and alert as they were, and reads each header line between the status line and the blank line into a dict keyed by the lower-cased name. A 429, or a 403 carrying `X-RateLimit-Remaining: 0` or a `Retry-After` header (`_rate_limited`), is retried after `_rate_limit_wait`: `Retry-After` seconds, else `X-RateLimit-Reset` less now (at least 1), else 60, capped at 900. It prints `rate limited (HTTP <n>) on <method> <endpoint>; waiting <s>s` to stderr before each wait; when the limit persists it prints `ERROR: gh api <method> <endpoint> still rate limited after 3 retries (HTTP <n>)` and returns status 0, which `classify_verdict` makes `ERROR` and `main` makes fatal (exit 1).
- The status comes only from the status line. With none, a zero exit is 200 and any other exit is 999 with the existing `ERROR: unclassified gh api failure` line; the three stderr-substring branches are gone.
- `gh_api_silent`, the path every probe and audit call takes, is now `return gh_api(method, endpoint, timeout=timeout)`; its name and signature are unchanged, so its callers and the patches in the 4058 tests are unchanged.
- `classify_verdict` still returns `PROTECTED` for a 403; its docstring says that a 403 reaching it is a permission answer because `gh_api` retries a rate-limited one.
- `run_probes`: when a repo's P07 row is `ERROR`, the wiki loop writes a P43 `ERROR` row naming P07 and goes to the next repo.
- `run_audit`: A02 and A03 take their `actual` and `status` from `_blocked_setting`, which returns `PASS` or `FAIL` only when the setting is a dict with a bool `enabled`, and `WARN` otherwise.
- `format_report`: when any probe verdict or audit status is `ERROR`, the line after the title block is `**INCOMPLETE: <n> probe ERROR(s), <m> audit ERROR(s). This audit could not complete; it is not a clean result (#3181).**`.

Requirement 7 (`list_repos` returning `[]` on a failure) was already met at `9ec89d87`: `list_repos` raises `RuntimeError` on a non-zero `gh repo list`, a timeout or a missing `gh`. Not built.

## #3184: the CLAUDE.md drift linter prints when each origin/main ref was fetched

IMPL_3184_PENDING

## Departures from the order

DEPARTURES_PENDING
