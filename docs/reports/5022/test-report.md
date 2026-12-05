# Test report: #5022, tools/_gate.py loads under the stdlib /usr/bin/python3

Logs are in `data/scratch-2026-12-05-p0-5022/` of the primary checkout. Around every pytest run the real `~/.assemblyzero/alerts.jsonl` was measured by `wc -l`, `wc -c` and `sha256sum` only, recorded in `alerts-figures.txt`.

New file: `tests/unit/test_gate_stdlib_python_5022.py`. Each test starts the real `/usr/bin/python3 -I -B` (Python 3.14.4 on this host) with its own `HOME`, a `PATH` of `/usr/bin:/bin` and no project virtual environment on `sys.path`, which the child reports and the test checks. Where `/usr/bin/python3` does not exist, each of those tests is skipped with the reason `SKIPPED_NO_SYSTEM_PYTHON`. The child's SES client is a recorder put where `alert._ses_client` is; no mail leaves a test.

## Before the fix, `red-run-origin-main.txt`

6 failed, 0 passed, against origin/main 0dbbda55 with only the new test added. Each child stopped at its import with `ModuleNotFoundError: No module named 'orjson'`, raised from `assemblyzero/telemetry/store.py` line 17. The real log was unchanged.

## After the fix

`new-test-after-fix.txt`: 7 passed, the six above and an in-process test that each of the package's eighteen exported names loads, as the same object, from its module.

`r3-probe-yaml-import.txt`, for requirement 3: with `import yaml` added for the run to `assemblyzero/core/alert.py` (the system interpreter has `yaml` installed), the import test failed with `non-stdlib modules on the import chain: ['_cython_3_1_6', 'cython_runtime', 'yaml']`. The line was then removed and `alert.py` is unchanged.

`targeted-after-fix.txt`: 226 passed, 0 failed, for the new file with `test_gate_tool.py`, `test_helper_tools_loud_failure_4637.py`, `test_alert.py`, `test_alert_channel_at_start.py`, `test_alert_loud_failure.py`, `test_operator_notify_loud_failure.py`, `test_pytest_alert_isolation_4948.py`, `test_workspace_context.py`, `test_circular_imports.py`, `test_batch_hook_tools_dry_run_default_3135.py`, `test_security_hooks_cleanup_verifies_global_3136.py`, `test_speedrun_reset_safety.py`, `test_speedrun_reset_verify.py`, `test_narration_loud_failure.py` and `test_speedrun_launch_gates.py`, all under `tests/unit/`.

`audit-tests.txt`: `tests/unit/test_fail_open_audit.py`, `tests/unit/test_gate_registry.py` and `tests/unit/test_audit_gate_hygiene_4248.py`, 108 passed, 0 failed.

`ruff check` on `assemblyzero/core/__init__.py` and the new test: 2 findings, `I001` and `RUF022`, both in `__init__.py` and both on origin/main's copy of it, which has the same 2 (`ruff-origin-main.txt`, `ruff-touched-2.txt`). The new test has none.

Real `~/.assemblyzero/alerts.jsonl` before the first run and after the last: 8605 lines, 3935022 bytes, SHA-256 `6e2edfa4bd2ddf98e17a683a9cb2ce3a96ef07ae330cce6652a61abab2529be1`, the same around every run.

## Full suite

18138 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed, 39 warnings, in 1102.18s (0:18:22), exit code 0. One run, in the background, of `tests/unit/` in this worktree, whose rootdir line names the worktree; log `full-suite.txt`. The log holds no firing of the home-state guard or the drive-root guard.

Measured by `wc -l`, `wc -c` and `sha256sum` only, at 01:17:00 CST before the run and at 01:35:42 CST after it, each figure the same both times:

- `~/.assemblyzero/alerts.jsonl`: 8605 lines, 3935022 bytes, SHA-256 `6e2edfa4bd2ddf98e17a683a9cb2ce3a96ef07ae330cce6652a61abab2529be1`.
- `~/.assemblyzero/telemetry-buffer/2026-11-11.jsonl`: 237201 bytes, SHA-256 `1e12cd1f0161ce4886ff39cef335a8dbc5b9a0f46bc07e1b0dec77ff0e8d6104`.
- `~/.claude/assemblyzero/hourglass/history.json`: 191598 bytes, SHA-256 `7881620a667d40c6e5c053b27d10581f777f5f135163fe637379fee9b693c9ef`.
- `~/.assemblyzero/workflow_state/testing-1.json`: 2 bytes, SHA-256 `44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a`.

Follow-ups: #5093 (a real refusal under the system interpreter exits 1, not 2) and #5094 (the other tools that import the alert module, unchecked under the system interpreter).
