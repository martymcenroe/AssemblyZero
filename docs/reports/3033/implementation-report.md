# Implementation report: batch D37 (issues 3033, 3034)

Base: origin/main at `eb091942` (PR #5003). Branch
`3033-d37-n7-archival-guard-and-e2e-verdict`, worktree `../AssemblyZero-3033`.
Full unit suite: 17499 passed, 66 skipped, 7 deselected, 6 xfailed in 608.35s (exit 0).

## 3033: N7 archives only a run that succeeded

`assemblyzero/workflows/testing/nodes/finalize.py`

- `_archive_workflow_artifacts(state, failed_count: int = 0)`: the new
  parameter is the failed plus errored count of the green-phase output. The
  guard is now

  ```python
  workflow_success = (
      not (state.get("error_message") or "").strip() and failed_count == 0
  )
  ```

  in place of `state.get("workflow_success", True)`. The key
  `workflow_success` is no longer read anywhere: an explicit value in state is
  ignored, not honoured as an override (decision 1 of the order). The skip
  branch, which lists every LLD and report path in `skipped` and moves
  nothing, is unchanged and is now reachable.
- `finalize` passes the `failed_count` it already computes from the
  green-phase counts: `_archive_workflow_artifacts(state, failed_count)`. No
  reordering was needed.
- The module docstring's "Archives LLD and reports to done/ directories on
  success" is unchanged and is now true.

What this changes on the live path: `route_after_e2e` sends any
`error_message` to HALT, so N7 does not see one today, and the E2E cap the
issue names is halted before N7. The case the guard catches on the live path
is a green-phase output with a non-zero `failed` or `errors` count that still
reaches N7. The `error_message` half guards a route that does not exist today;
it is kept because the issue's expression has it, and it is tested by calling
the helper directly.

Not measured: whether any failed run was ever archived as done (the issue's
"What is NOT established").

Not changed: the header "Not archived (not under an active/ directory)" that
`finalize` prints over the skipped list, which now also prints for a run that
did not succeed; `workflow_status` in N7's return; `move_lineage_to_done`,
which still moves the lineage folder of a run that did not succeed.

Existing tests edited, one line each, no assertion changed: the state in
`tests/unit/test_issue_141.py::test_090`,
`tests/unit/test_testing_workflow.py::test_archive_workflow_artifacts_unsuccessful`
and `::test_archive_workflow_artifacts_skipped_on_failure` set
`"error_message": "E2E failed after 5 iterations"` in place of
`"workflow_success": False` (the run they model failed). `test_090`'s
docstring, which named the old key, was updated to match. The three
`"workflow_success": True` lines (`test_issue_141.py::test_150`,
`test_testing_workflow.py` near line 3935,
`test_vitest_empty_and_test_protection_4696_4697.py` line 375) are left: the
key is ignored and those runs are clean.

No new `except`, return, or `error_message` halt: the gate registry and the
three baselines under `tests/fixtures/` are unchanged.

## 3034: N6 carries the E2E verdict; N7 and the lessons file render it

`assemblyzero/workflows/testing/nodes/e2e_validation.py` sets
`e2e_verdict` from pytest's return code: `"passed"` for exit 0 and for the mock
run, `"failed"` for exit 1 on each of its three branches (loop back to N4, the
iteration cap, the circuit breaker), `"skipped"` for `skip_e2e`. The `"not_run"`
value from #3030 is unchanged (exit 5 and the halt on named files that collect
nothing).

`assemblyzero/workflows/testing/state.py`: `e2e_verdict` is now
`Literal["passed", "failed", "not_run", "skipped", ""]`.

`assemblyzero/workflows/testing/audit.py`: `TestReportMetadata.e2e_passed:
bool` is replaced by `e2e_verdict: str`. The one render helper is
`_e2e_status_label(verdict)`, over the map `_E2E_STATUS_LABELS` ("Passed",
"Failed", "Not Run", "Skipped"); a verdict no node wrote is "Unknown", never
guessed from pytest's output. The test report's row
`E2E Passed | Yes/No/Skipped` is now `E2E Status | <label>`.

`assemblyzero/workflows/testing/nodes/finalize.py`: N7 reads the verdict from
state (`"skipped"` when `skip_e2e` is set, because N5 routes that run past N6)
and no longer searches the output for the words "passed" and "failed";
`_generate_summary` uses `_e2e_status_label`.

`assemblyzero/workflows/testing/templates/lessons.py`: the `E2E Validation` row
uses the same helper, so N7's two documents and the lessons file cannot
disagree.

Existing tests edited: `tests/unit/test_issue_141.py` and
`tests/unit/test_testing_workflow.py` build their metadata with
`"e2e_verdict"` in place of `"e2e_passed"` (three lines, no assertion
changed). The docstring line of `test_090` in `test_issue_141.py` also changed
(under 3033, for the state key).

Departures from the order, by the first builder: the new N7 tests run
`generate_test_report` unpatched; the render helper is `_e2e_status_label`
with `_E2E_STATUS_LABELS`; test (h) fails on the old code through the report
half only; the skipped and unset cases of test (k) fail on the old code; eight
more test files joined the targeted set.

Gates: the three audit tests pass (108); no new `except`, return or
`error_message` halt, so the gate registry and baselines are unchanged.
