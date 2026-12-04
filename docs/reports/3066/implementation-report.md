# Implementation report: issues 3066, 3073 and 3086 (batch D44)

Base: origin/main `6c88d9d5` (the order was read at `a56a961c`; batches D41 and D42 merged since and touched none of this batch's files, so every line range in the order held at the base). Worktree `../AssemblyZero-3066`, branch `3066-d44-n5-n8-playwright-last-attempt-lessons-number-non-pytest-stagnation`. Full unit suite (run by the lander after rebasing onto origin/main `2ac0e9d5`): 17669 passed, 66 skipped, 7 deselected, 6 xfailed, none failed, in 788.01s (log `full-suite.txt`).

## #3066: a Playwright test is counted once, by its last attempt

`assemblyzero/workflows/testing/runners/playwright_runner.py`, `_count_suite`: the inner loop over every entry of a test's `results` array is replaced. The test's `results` is read once; when it is empty the test is one error and the loop moves on; otherwise the status of the last entry, `results[-1]`, goes through the unchanged status chain (passed or expected, failed or unexpected, skipped, the explicit `timedOut` branch and the unknown-status error). The recursion into nested suites is unchanged, and so is the `try` in `parse_results` that turns a `TypeError` or `AttributeError` into a `RunnerError`. The `parse_results` docstring gains one paragraph: a test's outcome is its last attempt.

Default, named: an empty `results` array counts as one error and prints nothing. It reaches the green phase through the `errors` count `parse_results` returns. No new print and no `raise`: a raise would halt a whole run on one odd test, and the file already raises for an unreadable report.

The fixture `tests/fixtures/playwright_json_report.json` gives each of its four tests one `results` entry, the skipped test included (status `skipped`), so it reads as before. Whether a real Playwright run leaves a skipped test's `results` empty was not observed; if it does, this change counts that test as an error, as the issue asks for the empty case.

Not measured (the issue says so): whether a target repository configures retries.

## #3073: the lessons file takes the audit directory's next number

`assemblyzero/workflows/testing/templates/lessons.py`: the import at line 12 gains `next_file_number`, and the count over `*-lessons-learned.md` becomes `file_num = next_file_number(audit_dir) if audit_dir.is_dir() else 1`. The number is now the directory's shared sequence, the one `completeness_gate.py`, `e2e_validation.py`, `finalize.py` and `orchestrator.py` use, so deleting a file can no longer make the next run overwrite a survivor, and a lessons file no longer shares a numeric prefix with another node's file. Nothing else in the function changed; `nodes/document.py` was not edited (it creates the directory before it calls the generator).

Default, named: the guard is `is_dir()`, not the issue's `exists()`. Since ADR 0236 `next_file_number` raises `FileNotFoundError` on a path that is not a directory, so the guard matches the helper's own test and the helper's raise is never reached from here. A missing directory keeps today's behaviour: the number is 1 and `write_text` fails where it failed before. No `raise`, no `except` and no halting `return` was added. The issue's second form, a per-kind sequence over lessons files only, was not built.

Not measured (the issue says so): whether a lessons file was ever overwritten in a real run.

## #3086: the non-pytest green phase runs the shared stagnation guards

`assemblyzero/workflows/testing/nodes/verify_phases.py`:

- New helper `count_plateau_verdict(state, passed_count, previous_passed) -> (strikes, advise)` beside `coverage_plateau_verdict`: the pytest branch's #2062 rule moved out whole (a repeat is a strike, a change clears the count, `strikes_needed = 1 if passed_count == 0 else 2`). New `_count_stagnant_message(passed, failed, strikes)` beside `_coverage_stagnant_message`, the pytest branch's text unchanged.
- Pytest branch: its inline count rule is replaced by the helper call; its advisory text comes from the message helper. Its printed text and returned strikes are the same as before; `test_verify_green_stagnation_both_branches.py`, `test_verify_green_stagnation.py` and `test_green_loop_contract.py` pass unchanged.
- `_verify_green_non_pytest`, tests-failing branch: the strikeless `passed == previous_passed` copy is replaced by `count_plateau_verdict`, advised through the shared message. Returns changed: the failing circuit-breaker return and the tests-failing routing return now carry `count_plateau_strikes`.
- All-passing coverage-gap branch (inside the kept `if coverage_judged and coverage_achieved < coverage_target`): the `coverage_achieved <= previous_coverage + 1.0` copy is replaced by `coverage_plateau_verdict(state, coverage_achieved, previous_coverage, passed, previous_passed, [], [])`, gated by `passed > 0` as the pytest branch is, and advised through `_coverage_stagnant_message`. Returns changed: the coverage circuit-breaker return and the `N4c_augment_tests` return carry `coverage_plateau_strikes` and `count_plateau_strikes: 0`, as the pytest coverage-gap return does.
- Success: the full-suite-gate return, the `N7_finalize` return and the `N6_e2e_validation` return carry both strikes as 0.
- Returns left alone: the two iteration-cap returns and every return before the stagnation block (the zero-collected route, the crash and exit halts).

Both sites stay advisory (#2723): `advised(...)` prints that route nowhere. `coverage_has_stagnated`, `coverage_plateau_verdict`, `_coverage_stagnant_message` and the plateau constants are unchanged. The fewer-failures leg of `coverage_has_stagnated` cannot apply at the all-passing coverage site, so the two failure lists are empty there. The `passed > 0` gate cannot be false at that site (a run with nothing passing and nothing failing returns earlier as zero collected, #3085), so no test drives it false. `state.py` was not edited: the audit tests did not ask for a `coverage_plateau_strikes` declaration.

Not observed (the issue says so): a live framework run giving a false advisory.

## Departures from the order

1. Expected text in #3086 cases (c) and (d): the order says the second comparison names "across 2 iterations". Both shared messages print `strikes + 1`, so the second comparison (strikes 2) reads "across 3 iterations", as `test_green_loop_contract.py` line 352 already pins for the pytest branch. The new tests assert "across 3 iterations"; the zero-passing first repeat (strikes 1) reads "across 2 iterations".
2. The helper is named `count_plateau_verdict`, not the order's example `test_count_plateau_verdict`: a module-level name starting `test_` imported into a test file is collected by pytest as a test.
3. A second small helper, `_count_stagnant_message`, was added beside `_coverage_stagnant_message`, so the count advisory's text has one home as well as its rule; without it the non-pytest branch would keep a second copy of the sentence.
4. #3066 case (e): the `timedOut` test gives the test two attempts (passed, then timedOut), so it failed before the change ((errors, passed, total) was (1, 1, 2)) rather than passing before and after; the unknown-status case passes before and after as the order says.
5. The coverage circuit-breaker and success returns are pinned by three tests the order did not list (`TestTheStrikesRideEveryLaterReturn`), and a count-reset case was added.
6. One existing test was edited, against the order's default that none would be: `tests/unit/test_framework_integration.py::TestN5GreenPhaseNonPytest::test_stagnation_detection_reports`. Its input state gave `previous_passed: 2` with no `count_plateau_strikes` and asserted that a "stagnant" advisory prints, which is the first-repeat firing #3086 removes. Its state now carries `"count_plateau_strikes": 1`, so it drives the second repeat under the shared rule; its assertions are unchanged, and nothing else in it or in any other existing test was edited. The coordinator chose this as a reversible default: #3086 itself asks for the shared rule in the non-pytest branch, the test pinned the old first-repeat firing only through its input, and the new tests already pin that the first repeat stays silent.
7. The order says to reset both strikes to 0 on the success return "as 3669-3671 does". Those pytest lines are the coverage-gap return to `N4c_augment_tests` (the count and identity strikes set to 0, the coverage strikes carried), and the pytest branch's success returns reset no strike. Both strikes are set to 0 on all three non-pytest success returns (the full-suite-gate return, the `N7_finalize` return and the `N6_e2e_validation` return); the pytest success returns are unchanged.
