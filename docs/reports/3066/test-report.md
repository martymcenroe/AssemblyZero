# Test report: issues 3066, 3073 and 3086 (batch D44)

New files: `tests/unit/test_playwright_counts_last_attempt_3066.py` (9 tests), `tests/unit/test_lessons_number_from_audit_sequence_3073.py` (5 tests), `tests/unit/test_non_pytest_stagnation_shared_guards_3086.py` (14 tests). Logs are in the batch's scratch folder.

## Before the change (untouched code at `6c88d9d5`)

Log `new-tests-before-fix.txt`: 23 failed, 5 passed.

| Test | Issue | Before | Why it failed |
|---|---|---|---|
| failed, failed, passed is one pass | 3066 | failed | (passed, failed, total) was (1, 2, 3) |
| a repeat pass is one pass | 3066 | failed | (passed, total) was (2, 2) |
| a pass then a failure is a failure | 3066 | failed | (passed, failed, total) was (2, 1, 3) |
| a ten-test suite with three retried tests is ten | 3066 | failed | total was 16 |
| nested suites count a retried test once | 3066 | failed | (passed, failed, total) was (2, 1, 3) |
| an empty `results` array is one error | 3066 | failed | (errors, total) was (0, 0) |
| a final `timedOut` is an error | 3066 | failed | the test has two attempts, passed then timedOut: (errors, passed, total) was (1, 1, 2) |
| an unknown final status is an error | 3066 | passed | pins the conservative reading |
| the fixture report reads as before | 3066 | passed | pins the one-attempt fixture |

## After each step

- #3066 (log `3066-after-fix.txt`): the new #3066 file with `test_playwright_runner.py`, `test_playwright_runner_loud_failure.py`, `test_json_runner_reads_stdout.py` and `test_runner_registry.py`, all unchanged: 47 passed.

## Full unit suite

SUITE_PENDING
