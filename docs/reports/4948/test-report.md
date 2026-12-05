# Test report: #4948, pytest runs send no operator alert and write no real alerts log

Logs are in `data/scratch-2026-12-05-p0-4948/` of the primary checkout. Around every pytest run the real `~/.assemblyzero/alerts.jsonl` was measured by `wc -l`, `wc -c` and `sha256sum` only, recorded in `alerts-figures.txt`.

New file: `tests/unit/test_pytest_alert_isolation_4948.py`, 7 tests.

## Before the fix, `tests-before-fix.txt`

6 failed, 0 passed. Each child exited at its own check before alerting: the sitecustomize child printed `NO-SES-STUB`, the `-I` child `REAL-HOME`, the stdlib and own-sitecustomize children found no hook, the in-process check found the real log path, and the named-files test refused to start its child pytest (`HOME is the real home`). The real log was unchanged.

## After the fix

`tests-after-fix-new.txt`: 4 passed, 2 failed. The `-I` child was protected (`NoCredentialsError`) but the assertion expected the wrong wording; the child pytest showed that `test_pat_session_terminal.py` passed before only because the real email was delivered. The SES stand-in was changed from a hard failure to a recorder that returns success, and the stand-in home given a stand-in `alert.json`.

`tests-after-fix-new-2.txt`: 6 passed. `tests-after-fix-targeted.txt`: the new file, `tests/unit/test_pat_session_terminal.py`, `tests/unit/tools/test_open_issues_vs_main_4439.py`, `tests/unit/test_alert.py`, `tests/unit/test_alert_channel_at_start.py`, `tests/unit/test_orchestrator_lands_through_driver.py` and `tests/unit/test_home_state_guard.py`: 80 passed, 0 failed.

Real `~/.assemblyzero/alerts.jsonl` before the first run and after the last: 8605 lines, 3935022 bytes, SHA-256 `6e2edfa4bd2ddf98e17a683a9cb2ce3a96ef07ae330cce6652a61abab2529be1`, the same around every run.

`ruff check` on the four touched files: all checks passed.

## Mend after the first full suite

The first full suite on this branch, `full-suite.txt`, had 18128 passed and 2 failed: both `tests/unit/test_drive_root_guard.py` tests that call `pytest_sessionstart` with a stand-in session, which has no temp-path factory (`AttributeError` at `tests/conftest.py:75`). Its home-state guard also named three files: the nested pytest children of `tests/unit/test_home_state_guard.py` re-installed the isolation from the inherited real home, so the `HOME` they set was replaced by a stand-in whose links reach the real home, and their writes landed in the real `~/.assemblyzero/telemetry-buffer/2026-11-11.jsonl`, `~/.assemblyzero/workflow_state/testing-1.json` and `~/.claude/assemblyzero/hourglass/history.json`. The real alerts log was unchanged.

The install now runs once per process tree. New test `test_the_isolation_is_there_at_collection_and_a_stand_in_session_leaves_it`: the isolation was in place when the module was collected, and `pytest_sessionstart` and `pytest_sessionfinish` with a stand-in session leave every variable it sets unchanged. Against the built fix, `mend-test-before.txt`: 1 failed, the same `AttributeError`. A throwaway suite whose first install cannot get a temp folder, `mend-failclosed.txt`: exit 3, INTERNALERROR naming #4948, no test run.

After the mend, each to its own log:

| Log | Files | Result |
|-----|-------|--------|
| `mend-t1-4948.txt` | the #4948 file | 7 passed |
| `mend-t2-drive-root.txt` | `tests/unit/test_drive_root_guard.py` | 11 passed |
| `mend-t3-pat-session.txt` | `tests/unit/test_pat_session_terminal.py` | 6 passed |
| `mend-t4-open-issues.txt` | `tests/unit/tools/test_open_issues_vs_main_4439.py` | 9 passed |
| `mend-t5-alert-fixtures.txt` | `test_alert.py`, `test_alert_channel_at_start.py`, `test_alert_loud_failure.py` | 34 passed |
| `mend-t6-conftest-callers.txt` | every other file that imports `tests/conftest.py` | 90 passed, 1 deselected |

No run printed a guard failure. The three home files kept their size and modification time through every run, and the real alerts log kept 8605 lines, 3935022 bytes and the same SHA-256. `ruff check` on the two touched files: all checks passed (`mend-ruff.txt`).

## Full suite (R2)

SUITE_PENDING
