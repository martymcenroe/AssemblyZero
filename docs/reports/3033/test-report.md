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

Full unit suite: SUITE_PENDING.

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

## Existing tests

`existing-tests-before.txt`: 627 passed, the targeted set below at the
untouched tip.

## New test files

- `tests/unit/test_n7_archival_guard_3033.py` (8 tests)
