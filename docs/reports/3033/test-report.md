# Test report: batch D37 (issues 3033, 3034)

Every new test drives the real N7 `finalize()` or its archival helper, and the
real N6 `e2e_validation()`, with real files in pytest's `tmp_path` and the
central audit log pointed at a file under `tmp_path`. For N6 only the pytest
child process (`run_command`) and the circuit breaker are patched, the same
seams `tests/unit/test_e2e_not_run_trace_3030.py` patches. N7 runs unpatched:
`generate_test_report` writes its report under the test's repository. No mock
is written to make a test pass.

Logs are kept in the batch's scratch folder (`data/scratch-2026-12-04-d37/`
in the primary checkout).

Full unit suite: 17499 passed, 66 skipped, 7 deselected, 6 xfailed in 608.35s (exit 0).

## Against the untouched code

`new-tests-before-fix-2.txt`: 24 failed, 5 passed (the two new files).
(`new-tests-before-fix.txt` is the first run, before the N7 tests were
reordered to read the summary row before the report row; same counts.)

- 3033: 6 fail. (a), (b), the blank-error case and (d) with
  `workflow_success: True` call the helper with `failed_count`, which it does
  not take (`TypeError`). (d) with `workflow_success: False` and a clean run
  lists all three files in `skipped` and moves none (the old key's skip
  branch). (e) `finalize` with `3 passed, 2 failed` moves the LLD to `done/`
  (`archived_files` holds it). The two
  guards pass: (c) a clean run archives, (f) `finalize` with `3 passed`
  archives.
- 3034: 18 of the 21 tests in `tests/unit/test_e2e_verdict_carried_3034.py`
  fail. N6 writes no `e2e_verdict` for exit 0, exit 1 (below the cap, at the
  cap, breaker tripped), `skip_e2e` or mock mode (tests a to d); N7's summary
  and test report and the lessons file do not render the verdict (f, g, i,
  j for failed and not_run, k for passed, failed, not_run, skipped and unset);
  and the state's `e2e_verdict` is not the five-value literal (l). The three
  that pass on the old code: both cases of (e) (exit 5 is still `not_run`,
  and named E2E files that collect nothing still halt without a verdict) and
  the skipped case of (j) (the old lessons file already printed "Skipped").
  Test (h) fails on the report half only: the old summary already printed
  "E2E Status | Skipped" for `skip_e2e`, while the old test report had the
  row "E2E Passed", so the "E2E Status" row the test reads is absent.
  Test (k) fails on the old code for all five cases, the skipped and unset
  cases included (`new-tests-before-fix-2.txt`).
  Total over both files: 24 failed, 5 passed.

## Existing tests

`existing-tests-before.txt`: 627 passed, the targeted set below at the
untouched tip.

## New test files

- `tests/unit/test_n7_archival_guard_3033.py` (8 tests)
- `tests/unit/test_e2e_verdict_carried_3034.py` (21 tests)

## After both fixes

`targeted-after-both.txt`: 656 passed (627 existing plus 29 new). The
targeted set after the 3033 fix alone was 417 passed (`after-3033-fix.txt`);
it grew to 656 by eight more test files, per the first builder. The logs do
not record the file list.

The three audit tests (`test_fail_open_audit.py`, `test_gate_registry.py`,
`test_audit_gate_hygiene_4248.py`): `audit-tests-after.txt`, 108 passed.

`ruff check` on the nine touched files (`ruff-branch.txt`, `ruff-main.txt`):
103 findings on the branch, 105 on main (the two extra on main are the two new
test files, absent there). Every finding on the branch is on main at the same
code, shifted only by the lines this branch added; the change adds none.

## Departures from the order for 3034

- The N7 tests of both files run `generate_test_report` unpatched, writing
  its report under the test's repository.
- `tests/unit/test_issue_141.py::test_090` has its docstring line changed too,
  not only its state line (see the implementation report).
- Existing tests edited for 3034: `test_issue_141.py` and
  `test_testing_workflow.py` pass `"e2e_verdict"` in place of `"e2e_passed"`
  in the metadata they build (three lines).
