# Test report: batch D60 (#3130, #3131, #3133, #3140)

Logs are in `data/scratch-2026-12-04-d60/` of the primary checkout. Every test builds its directories under pytest's `tmp_path` and runs the real `process_repo` and `main` (flag tool), `backfill_issue`, `backfill_repo`, `fetch_issues`, `write_audit_files` and `print_summary` (issue-audit tool), and `main` with a real `logging.StreamHandler` on a real cp1252 `io.TextIOWrapper` (collector), in process. Only the GitHub boundary is replaced: `run_gh_command` by a recorder that answers the list call and every comments call, or `fetch_with_backoff` returning no comments; for the collector, `load_config`, `GitHubMetricsClient`, `MetricsAggregator` and `write_metrics_output`, as the existing collector tests do. Nothing reaches GitHub. The autouse `operator_alerts` fixture records alerts.

New files:
- `tests/unit/test_backfill_flag_unreadable_config_3130.py`, 5 tests: (a) a `{corrupt` flag config file gives `ERROR_UNREADABLE_CONFIG` with `cannot read or parse` in its detail, previewed and applied (the applied case returns before any git call in a directory that is not a repository); (b) the same where the config file is a directory; the file's name is read off the path the real `process_repo` asks `exists()` of on a probe directory; (c) three repositories, the middle one corrupt: `main` returns 2, the third is reached, the summary lists `ALREADY_TRUE: 1`, `ERROR_UNREADABLE_CONFIG: 1` and `NEEDS_FLIP: 1`, stderr names the corrupt one, one alert.
- `tests/unit/test_backfill_issue_audit_status_and_ceiling_3131_3133.py`, 9 tests: (d) `case01` to `case04`, real and dry runs with and without a directory: `created` exactly when none existed, and a dry run writes nothing; (e) `backfill_repo` with `force` over two issues, the first directory made beforehand, then `print_summary`: `Created: 1`, `Updated: 1`; (f) `fetch_issues` asks for `--limit` `ISSUE_FETCH_CEILING`, never `1000`, with `timeout=600`; (g) at a ceiling of 2, a two-issue answer raises `RuntimeError` holding `Failed to fetch issues` and `2` and neither `rate limit` nor `429`, and a one-issue answer returns one issue; (h) at the ceiling `backfill_repo` raises `_AlertedBackfillError`, stderr holds `ERROR:`, one alert, no audit directory written; (i) `--limit 2` with two issues prints `stopped at --limit 2`, `--limit 5` prints `Found 2 issues` and no `stopped`.
- `tests/unit/test_metrics_console_encoding_3140.py`, 2 tests: (j) with `sys.stderr` a cp1252 wrapper and a handler on it, `main` returns 0 and the bytes hold `✓ a/b collected successfully` and no `Logging error`; (k) after `main`, `sys.stderr.encoding` is `utf-8`.

## Before the fix (untouched code), `tests-before-fix.txt`

14 failed, 2 passed. The two that pass are (d) `case02` and `case03`, which the order said pass now. Failures: (a) and (b) `ValueError: cannot read or parse` raised out of `process_repo`; (c) `main` returned 1; (d) `case01` gave `updated`, `case04` gave `created`; (e) `Created: 0`, `Updated: 2`; (f) no `ISSUE_FETCH_CEILING`; (g) and (h) did not raise; (i) no `stopped at --limit 2`; (j) and (k) `UnicodeEncodeError` on U+2713 raised out of `main` (see the implementation report, item 8).

## After #3130, `tests-after-3130.txt`

The #3130 file with `test_backfill_assemblyzero_flag.py` and `test_backfill_tools_loud_failure_4662.py`, unchanged: 78 passed, 0 failed.

## After #3131, `tests-after-3131.txt`

The #3131 and #3133 file with `tests/unit/tools/test_backfill_issue_audit.py` and `test_backfill_tools_loud_failure_4662.py`, unchanged: 96 passed, 4 failed; the four are (f) to (i), the #3133 tests, which wait for the next commit.

## After #3133, `tests-after-3133.txt`

The same three files: 100 passed, 0 failed.

## After #3140, `tests-after-3140.txt`

The #3140 file with `test_collect_cross_project_metrics.py`, `test_analytics_tools_loud_failure_4033.py` (run whole), `test_path_constants_absolute.py` and `test_cwd_independence_4279.py`, unchanged: 55 passed, 0 failed.

## After the mend (implementation report, item 15), `tests-mend-targeted.txt`

The three new files and every existing file named above, in one run: 187 passed, 0 failed. `tests-mend-before-3130.txt`: the mended #3130 file against origin/main's copy of the flag tool, written into the worktree and then replaced by the branch's copy: 5 failed, (a) and (b) on `ValueError: cannot read or parse`, (c) on `main` returning 1. `audits-mend.txt`: the three audit tests, 108 passed. `ruff-mend.txt`: the flag tool and the #3130 test file, all checks passed.

## Audits and ruff

`audits.txt`: `test_fail_open_audit.py`, `test_gate_registry.py`, `test_audit_gate_hygiene_4248.py`: 108 passed.

`ruff-after.txt`: the three tools and the three new test files: all checks passed. `ruff-origin.txt`: origin/main's copies of the three tools, written by `git show` into the scratch folder: all checks passed. The change adds no finding.

## Full unit suite

`full-suite.txt`, run by the lander after rebasing the branch onto origin/main `121f5962`, rootdir `/home/mcwiz/Projects/AssemblyZero-3130`: 18042 passed, 66 skipped, 7 deselected, 6 xfailed, 0 failed, 39 warnings in 640.20s; exit 0.
