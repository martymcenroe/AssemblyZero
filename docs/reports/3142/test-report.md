# Test report: batch D62 (#3142, #3144, #3161)

Logs are in `data/scratch-2026-12-04-d62/` of the primary checkout. Every consolidation test builds its own `logs/active/` shards and history under pytest's `tmp_path` and runs the real `consolidate`, `main` and `ReviewAuditLog` in process; `main`'s `git rev-parse` runs against a real `git init` in `tmp_path`, with nothing patched. The autouse `operator_alerts` fixture records alerts; nothing is sent. The usage-ledger tests build a fake projects root in `tmp_path`. No tool was run against real data.

New file: `tests/unit/test_consolidate_logs_keeps_bad_lines_3144.py`, 10 tests (the order's cases a to i, with h as two tests).

## Before the fix (untouched code), `tests-before-fix.txt`

The new file, `tests/unit/test_reporting_tools_loud_failure_4128.py`, `tests/unit/test_factory_report.py` and `tests/unit/test_claude_usage_compute.py`, with the new and changed tests: 15 failed, 125 passed. The failures, each for the reason the change addresses:
- #3144: (a) to (g) and the 4128 file's `test_42` fail on `_MalformedLinesKept` not existing (the untouched run raised `ValueError` and merged nothing); (h) bad shard: stdout was empty, not the counts line; (h) clean shard: stdout was the old `Consolidated 1 audit shard(s)`.
- #3142: (j) the payload still held `divergence_placeholder`; (k) the `--output` row held `['divergence_placeholder']`; (l) the docstring did not say `divergence detection is not built`.
- #3161: the 4128 file's `test_88` and `test_factory_report.py`'s `test_missing_repo_is_an_error` got exit 1, not 2.
- (i), a malformed history line still refuses the whole run, passed on the untouched code, as the order expected (the control for default 2).

## After #3142, `tests-after-3142.txt`

`tests/unit/test_claude_usage_compute.py` and `tests/unit/test_hooks_usage_loud_failure_4022.py`: 85 passed, 0 failed.

## After #3144, `tests-after-3144.txt` and `tests-after-3144-integration.txt`

The new file, `tests/unit/test_reporting_tools_loud_failure_4128.py` whole (its #3161 assertion still at exit 1 for this step), `tests/unit/test_consolidate_logs_large_file.py`, `tests/unit/test_path_constants_absolute.py` and `tests/unit/test_cwd_independence_4279.py`: 57 passed, 6 xfailed (the large-file file's strict xfails, unchanged), 0 failed. The 4128 file's consolidation cleanup tests (each seeds a clean shard) pass unchanged.

`tests/integration/test_audit_sharding.py` `TestTailSkipsLocked` and `TestConsolidation`, run with `-m integration` because the file is marked integration and the default options deselect it: 4 passed, 0 failed. They rely on `consolidate()` returning the shard count, which it still does.

## After #3161, `tests-after-3161.txt`

`tests/unit/test_factory_report.py`, `tests/unit/test_reporting_tools_loud_failure_4128.py`, the new file, `tests/unit/test_claude_usage_compute.py`, `tests/unit/test_path_constants_absolute.py` and `tests/unit/test_cwd_independence_4279.py`, all whole: 146 passed, 0 failed.

## Audits and ruff

`audits.txt`: `tests/unit/test_fail_open_audit.py`, `tests/unit/test_gate_registry.py` and `tests/unit/test_audit_gate_hygiene_4248.py`: 108 passed, 0 failed.

`ruff-after.txt` and `ruff-after-concise.txt`: the three tools, the new test file and the three changed test files: 22 findings, all in `tests/unit/test_factory_report.py` (8 DTZ001, 1 DTZ005, 3 FLY002, 2 I001, 7 RUF100) and `tools/factory_report.py` (1 DTZ005, `datetime.now()` in `default_save_path`). `ruff-origin-*.txt`: origin/main's copy of each file, linted under its real path with `--stdin-filename` so the per-file config applies: the same 22 findings by rule in the same two files (the tool's DTZ005 moves from line 54 to 56 with the two added docstring lines); every other file passes on both sides. The change adds no finding and fixes none of the old ones.

## Full unit suite

`full-suite.txt`, run once by the lander in the worktree after rebasing the branch onto origin/main `3d27434f` (D60's merge), with rootdir `/home/mcwiz/Projects/AssemblyZero-3142`: 18054 passed, 66 skipped, 7 deselected, 6 xfailed, 0 failed, 39 warnings, in 630.47s (0:10:30).
