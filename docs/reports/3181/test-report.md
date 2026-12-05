# Test report: batch D65 (#3181, #3184)

Logs are in `data/scratch-2026-12-04-d65/` of the primary checkout. The audit-tool tests put a real fake `gh` and a fake `git` (Python scripts, executable, first on `PATH`) in `tmp_path`, so the tool's own `subprocess.run` starts real child processes that answer from a JSON file; the only other patch records `time.sleep`, so no test waits. The linter tests build real repositories with real `git` in `tmp_path` and fetch only from a source repository inside `tmp_path`. The autouse `operator_alerts` fixture records alerts; nothing is sent. Neither tool was run against a real repository or the real GitHub API.

New files: `tests/unit/test_protection_audit_rate_limit_3181.py`, 16 tests (the order's cases a to i; b and h parametrized); `tests/unit/test_lint_claude_md_ref_age_3184.py`, 6 tests (cases k to p).

## Before the fix (untouched code), `tests-before-fix.txt`

Both new files: 19 failed, 3 passed. The failures, each for the reason the change addresses:
- (a) the rate-limited 403 returned 403 after one call, not 0; (b) `retry-after` returned 403 and `429` returned 999, each after one call with no wait; (d) the 429 returned 999 after one call; (e) the stderr text `proxy error 403 at ...` made status 403, not 999; (f) the recorded argv held no `--include`; (g) P07 was `PROTECTED`, not `ERROR`, and no P43 row was written; (h) `_blocked_setting` did not exist, and `run_audit` gave A02 `PASS` on a protection blob holding neither key; (i) the report held no `INCOMPLETE` line.
- (k) `RepoResult` had no `fetch_read`; (l) the `repo-b` line was `repo-b: PASS` with no fetch suffix; (n) the JSON had no `origin_main_fetched` key; (o) `main` exited 0, as it does after the change, and printed no `Oldest origin/main fetch:` line; (p) `last_fetch_time` did not exist.
- The three that passed are the order's controls: (c) a 403 with no rate-limit header stays `PROTECTED` with no wait (default 1); (i) a report with no `ERROR` row has no `INCOMPLETE` line; (m) the working-tree output carries no fetch text.

## After #3181, `tests-after-3181.txt`

The new #3181 file, `tests/unit/test_protection_and_governance_loud_failure_4058.py`, `tests/unit/test_fix_branch_protections_3163_3164_3165.py`, `tests/unit/test_fix_branch_protections_audit_targets_3166.py`, `tests/unit/test_telemetry_repo_and_exit_3232.py`, `tests/unit/test_projects_roots_conversion_4774.py`, `tests/unit/test_path_constants_absolute.py` and `tests/unit/test_cwd_independence_4279.py`, all whole and unchanged except the new file: 123 passed, 0 failed.

## After #3184, `tests-after-3184.txt`

The new #3184 file, `tests/unit/test_lint_per_repo_claude_md.py`, `tests/unit/test_analytics_tools_loud_failure_4033.py`, `tests/unit/test_scaffolder_lint_integration.py`, `tests/unit/test_projects_roots_conversion_4774.py`, `tests/unit/test_path_constants_absolute.py` and `tests/unit/test_cwd_independence_4279.py`, all whole and unchanged except the new file: 114 passed, 0 failed.

## Audits and ruff

`audit-tests.txt`: `tests/unit/test_fail_open_audit.py`, `tests/unit/test_gate_registry.py` and `tests/unit/test_audit_gate_hygiene_4248.py`: 108 passed, 0 failed.

`ruff-branch.txt`: `ruff check` on the two tools and the two new test files: all checks passed. `ruff-main.txt`: the origin/main copy of each tool, written to the scratch folder and checked through `--stdin-filename`: all checks passed. The change adds no finding.

## Full unit suite

`full-suite.txt`, run by the lander after the branch was rebased onto origin/main `d1bbc68c`, rootdir `/home/mcwiz/Projects/AssemblyZero-3181`: 18109 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed, 39 warnings in 654.48s (0:10:54); exit code 0.
