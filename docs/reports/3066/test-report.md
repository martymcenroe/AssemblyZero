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
| an empty audit directory starts at one | 3073 | passed | pins the ordinary case |
| the number follows the directory sequence (`001-prompt-x.md`, `002-response-x.md`) | 3073 | failed | `001-lessons-learned.md`, not `003-` |
| deleting a lessons file never overwrites a survivor | 3073 | failed | the third call rewrote the surviving `002-` file |
| a gap (`001-`, `005-`) takes the maximum plus one | 3073 | failed | `001-lessons-learned.md`, not `006-` |
| a missing audit directory behaves as before | 3073 | passed | pins today's `FileNotFoundError` from `write_text`, naming `001-lessons-learned.md` |
| (a) a coverage gain of exactly 1.0 is not stagnant | 3086 | failed | the inline `coverage_achieved <= previous_coverage + 1.0` printed "stagnant" |
| (b) a rising pass count is progress (passed 20 to 22, coverage +0.5) | 3086 | failed | "stagnant" printed: the inline copy ignored the pass count (#2029) |
| (c) a flat plateau is a strike first and advised second | 3086 | failed | "Coverage stagnant" printed on the first comparison |
| a run with none passing never judges coverage | 3086 | passed | pins that coverage is not judged in the failing branch; the before log names it `test_zero_passing_never_judges_coverage` |
| (d) the first repeat of a nonzero count is a strike | 3086 | failed | "Test count stagnant" printed on the first repeat |
| (d) the second repeat is advised | 3086 | failed | the old text said "(unchanged from previous iteration)", not "(unchanged across 3 iterations)" |
| a changed count clears the strikes | 3086 | failed | the return carried no `count_plateau_strikes` (`KeyError`) |
| (e) zero passing is advised on the first repeat | 3086 | failed | the line printed, but as "(unchanged from previous iteration)", not "(unchanged across 2 iterations)" |
| the failing circuit breaker carries the count | 3086 | failed | the return carried no `count_plateau_strikes` |
| the coverage circuit breaker carries both | 3086 | failed | the return carried neither strike count |
| success clears both | 3086 | failed | the `N7_finalize` return carried no `coverage_plateau_strikes` (`KeyError`) |
| (f) the coverage line is one text in both branches | 3086 | failed | the non-pytest line ended "(< 1% improvement)." without the shared message's iteration count |
| (f) the count line is one text in both branches | 3086 | failed | "(unchanged from previous iteration)" against the pytest branch's "(unchanged across N iterations)" |
| (g) neither branch keeps a copy of either guard | 3086 | failed | `_verify_green_pytest_single`'s source did not contain `count_plateau_verdict(` |

## After each step

- #3066 (log `3066-after-fix.txt`): the new #3066 file with `test_playwright_runner.py`, `test_playwright_runner_loud_failure.py`, `test_json_runner_reads_stdout.py` and `test_runner_registry.py`, all unchanged: 47 passed.
- #3073 (log `3073-after-fix.txt`): the new #3073 file with `test_testing_workflow.py` (whole; it holds the three calls of `generate_lessons_learned`, at lines 1176, 3727 and 4476), `test_e2e_verdict_carried_3034.py` and `test_document_loud_failure.py`, all unchanged: 340 passed.
- #3086, first run (log `3086-after-fix.txt`): the new #3086 file with the fifteen existing files that name `_verify_green_non_pytest` or a stagnation helper (`test_verify_green_stagnation_both_branches.py`, `test_non_pytest_zero_collected.py`, `test_green_phase_real_run_defects.py`, `test_verify_phases_loud_failure.py`, `test_green_loop_contract.py`, `test_full_suite_gate_every_framework.py`, `test_framework_integration.py`, `test_per_framework_coverage_target.py`, `test_vitest_measures_coverage.py`, `test_implementation_gate_defects.py`, `test_testing_execution_batch3_4299_4312.py`, `test_tooling_and_testing_batch4_4188_4270.py`, `test_lld_decides_new_test_frameworks.py`, `test_new_repo_diff_headers_vitest_4518.py`, `test_verify_green_stagnation.py`): 378 passed, 1 failed. The failure was `test_framework_integration.py::TestN5GreenPhaseNonPytest::test_stagnation_detection_reports`, which drove a first repeat (`previous_passed` 2, no `count_plateau_strikes`) and expected the advisory #3086 removes; see departure 6 in the implementation report.
- #3086, after that test's input gained `"count_plateau_strikes": 1` (log `3086-after-test-edit.txt`): the same sixteen files, 379 passed.
- Audit tests (`test_fail_open_audit.py`, `test_gate_registry.py`, `test_audit_gate_hygiene_4248.py`; log `audit-after-test-edit.txt`): 108 passed; no baseline row changed.
- `ruff check` on `verify_phases.py`, `test_framework_integration.py` and the new #3086 file: 16 findings, the same 16 (by rule and count) as origin/main's copies of the two existing files; the change adds none.

## Full unit suite

Run once by the lander, after rebasing the branch onto origin/main `2ac0e9d5`, in the background without the quiet flag (log `full-suite.txt`, rootdir `/home/mcwiz/Projects/AssemblyZero-3066`): 17669 passed, 66 skipped, 7 deselected, 6 xfailed, none failed, 39 warnings, in 788.01s (0:13:08). Exit code 0.
