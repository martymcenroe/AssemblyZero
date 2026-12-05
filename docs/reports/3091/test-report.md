# Test report: batch D54 (#3091, #3092, #3093, #4978)

Logs are in `data/scratch-2026-12-04-d54/` of the primary checkout.

## Before the fix (untouched code), `tests-before.txt`

14 failed, 85 passed. The failures, each for the reason the change addresses:
- #3091: `test_correct_phrase_returns_normally` (no record), `test_approval_that_cannot_be_recorded_is_refused` (did not raise), `test_wrong_phrase_logs_refusal` and `test_eof_exits_2_and_logs` (`KeyError: 'outcome'`), `test_multi_target_loop_each_prompt_independent` (no records), `test_multi_target_loop_records_the_approval_then_the_refusal` (one record, not two).
- #3092 (`tests/unit/test_gh_retry_after_forms_3092.py`): the HTTP-date case and the past-date case (`HTTPError` from `int()`), the `"-5"` case (`ValueError: sleep length must be non-negative` escapes), `"999999"` (slept 999999), the ten-day 403 reset (slept 864000). The `"5"` guard passed.
- #3093: the two classic PAT message tests (no runbook; `/dev/clipboard` present) and the Cerberus test (no runbook; `~/Downloads/` present).
- #4978: the four parametrised cancel cases passed on the untouched file.

## Mutation proof (#4978), `mutation-4978.txt`

The four `_decrypt_once(...)` calls replaced by `_run_gpg(<path>, b"")`: 4 failed. Restored by Edit; `git diff --quiet -- tools/_pat_session.py` exited 0 (`mutation-4978-restored-diff-quiet.txt`).

## After the fix, `tests-after.txt`

The same files plus `test_gh_retry.py`, `test_gh_actions_secret.py`, `test_batch_hook_tools_dry_run_default_3135.py`, `test_security_hooks_cleanup_verifies_global_3136.py`, `test_speedrun_launch_gates.py` and `test_speedrun_reset_safety.py`: 208 passed. After the ruff fixes, `tests-after-ruff.txt` (the #3092 file, `tests/unit/tools/test_pat_session.py`, `test_gh_retry.py`, the 4637 file): 63 passed.

## Audits and ruff

`audits.txt`: `test_fail_open_audit.py`, `test_gate_registry.py`, `test_audit_gate_hygiene_4248.py`: 108 passed.

`ruff-after.txt`: 6 findings across the nine touched Python files, all in `tests/unit/tools/test_pat_session.py` (one RUF100, four SIM117) and `tests/unit/test_speedrun_reset_verify.py` (one RUF100). `ruff-origin.txt`: origin/main's copies of those two files give the same 6. The other seven files give none. The change adds no finding.

## Full unit suite

Run once by the lander after rebasing onto origin/main 8e4d6ced: `PYTHONUNBUFFERED=1 poetry --directory <worktree> run pytest --rootdir <worktree> <worktree>/tests/unit/`, rootdir the worktree, exit 0, log `full-suite.txt`: 17836 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed, 39 warnings in 927.66s.
