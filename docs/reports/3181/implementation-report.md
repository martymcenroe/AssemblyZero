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

`tools/lint_per_repo_claude_md.py`:
- `RepoResult` gains `last_fetch` and `fetch_read`.
- `last_fetch_time(repo_root)` runs `git -C <repo_root> rev-parse --absolute-git-dir` and returns the modification time of `<git dir>/FETCH_HEAD` in UTC, or None when the clone has no `FETCH_HEAD`. An `OSError`, a `SubprocessError` or a non-zero exit alerts the operator and raises `RuntimeError`, which `main` already turns into exit 1.
- `scan_fleet` sets both fields on every verdict it reads from origin/main; DUPLICATE, SKIPPED and allowlisted rows are not read.
- `format_text` adds ` [origin/main fetched <when>]` to each such row, `<when>` being `%Y-%m-%d %H:%M UTC` or `never (no FETCH_HEAD)`, and directly after the `Summary:` line prints `Oldest origin/main fetch: <repo>, <when>`, with `, <N> days ago` after a dated one. A never-fetched clone is the oldest; a tie goes to the first row.
- `format_json` adds `origin_main_fetched`: the ISO time, `"never"`, or null when not read.
- The `read_claude_md_text` docstring and the `--source` help say the scan prints each clone's last fetch. `main`'s exit codes, the `--source` default and every detector are unchanged.

## Departures from the order

1. Default 1: a 403 that is not rate limited stays `PROTECTED`, because probe mode asks what the token can do and that 403 is the answer. The issue body's own fix is built; the third comment's wider "a 403 in probe mode is WARN or ERROR, never PROTECTED" is not.
2. Default 2: the status comes only from the status line `--include` prints; with none, a non-zero exit is 999 (`ERROR`). This relies on `gh api --include` printing the status line and headers for an error answer as for a success; the fake `gh` reproduces that, and it was not checked against GitHub.
3. Default 3: three retries; the wait is `Retry-After`, else the reset time less now (at least 1 s), else 60 s, capped at 900 s; then status 0. No fixed delay between calls.
4. Default 5: an absent or malformed `allow_force_pushes` or `allow_deletions` is `WARN`, which is not fatal.
5. Default 8: "when fetched" is the modification time of the clone's `FETCH_HEAD`, not the issue's `git log -1 --format=%cr origin/main`, which dates the tip commit, not the fetch; a clone with no `FETCH_HEAD` is "never".
6. Default 10: no fetch and no fetch flag; the exit codes stay as they are.
7. A correction to the earlier verdict: no probe or audit call used `gh_api`. The live path was `gh_api_silent`, which passed no `--include`, so the headers the issue calls "in the output it is parsing" were never fetched, and it held the same stderr-substring rule as `gh_api`.
8. A correction to the earlier verdict: the 4058 tests patch `subprocess.run`, not a fake `gh` on `PATH`; they run unchanged and pass.
9. The branch is `3181-d65-protection-audit-pacing-ref-age`, as the builder's prompt names it, not the order's `3181-d65-protection-403-lint-ref-age`.
10. The test's wait recorder patches `sleep` on the `time` module, not on `gpa.time`. It is the same function once the tool imports `time`; patching the module lets the test run against code that had not imported it, so the before-fix log shows each behaviour failure rather than a fixture error.
11. The fake `gh` prints only the body when `--include` is absent, as the real `gh` does, so the before-fix run exercises the old status-less path.
12. With no status line, `gh_api` takes the whole stdout as the body, as `gh_api_silent` did, so a status-less zero exit still parses its JSON. The order did not say.
13. `Retry-After` and `X-RateLimit-Reset` are read only as whole ASCII numbers, through a small helper, so no new `except` block is needed; any other value takes the 60 s default.
14. Test (p) sets `GIT_CEILING_DIRECTORIES` to `tmp_path`, so `git` cannot find a repository above the plain directory wherever pytest puts `tmp_path`.
15. The new linter test carries its own copy of the lean template that `tests/unit/test_lint_per_repo_claude_md.py` uses rather than importing from that test file.
16. Test (h) also asserts A01 is `PASS`, and test (i) asserts the `INCOMPLETE` line's exact text.
17. The report drafts were committed with the #3181 fix, because the commit gate needs both report files before the first commit; this report and the test report were finished in a later commit.
18. The follow-up the order names (`run_probes` treating every repo whose P07 answered 200 as having its wiki enabled) is not filed here: the builder's prompt leaves it to the lander.
