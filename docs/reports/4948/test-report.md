# Test report: #4948, pytest runs send no operator alert and write no real alerts log

Logs are in `data/scratch-2026-12-05-p0-4948/` of the primary checkout. Around every pytest run the real `~/.assemblyzero/alerts.jsonl` was measured by `wc -l`, `wc -c` and `sha256sum` only, recorded in `alerts-figures.txt`.

New file: `tests/unit/test_pytest_alert_isolation_4948.py`, 6 tests.

## Before the fix, `tests-before-fix.txt`

6 failed, 0 passed. Each child exited at its own check before alerting: the sitecustomize child printed `NO-SES-STUB`, the `-I` child `REAL-HOME`, the stdlib and own-sitecustomize children found no hook, the in-process check found the real log path, and the named-files test refused to start its child pytest (`HOME is the real home`). The real log was unchanged.

## After the fix

`tests-after-fix-new.txt`: 4 passed, 2 failed. The `-I` child was protected (`NoCredentialsError`) but the assertion expected the wrong wording; the child pytest showed that `test_pat_session_terminal.py` passed before only because the real email was delivered. The SES stand-in was changed from a hard failure to a recorder that returns success, and the stand-in home given a stand-in `alert.json`.

`tests-after-fix-new-2.txt`: 6 passed. `tests-after-fix-targeted.txt`: the new file, `tests/unit/test_pat_session_terminal.py`, `tests/unit/tools/test_open_issues_vs_main_4439.py`, `tests/unit/test_alert.py`, `tests/unit/test_alert_channel_at_start.py`, `tests/unit/test_orchestrator_lands_through_driver.py` and `tests/unit/test_home_state_guard.py`: 80 passed, 0 failed.

Real `~/.assemblyzero/alerts.jsonl` before the first run and after the last: 8605 lines, 3935022 bytes, SHA-256 `6e2edfa4bd2ddf98e17a683a9cb2ce3a96ef07ae330cce6652a61abab2529be1`, the same around every run.

`ruff check` on the four touched files: all checks passed.

## Full suite (R2)

SUITE_PENDING
