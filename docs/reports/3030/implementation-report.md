# Implementation report: batch D34 (issues 3030, 3031)

Both issues are in the testing workflow's N6 node,
`assemblyzero/workflows/testing/nodes/e2e_validation.py`, with one new key in
`assemblyzero/workflows/testing/state.py`. Built from origin/main at
`060ab3a2`. Both issues were open and unmet at that tip.

## 3031: N6's iteration fallback is the one declared constant

N6 capped its E2E retries with `state.get("max_iterations",
DEFAULT_E2E_MAX_ITERATIONS)`, where `DEFAULT_E2E_MAX_ITERATIONS = 5` was a
module constant of its own: a third inlined fallback for the shared cap that
#2344 made single-source as `state.DEFAULT_MAX_ITERATIONS`.

- The local constant is deleted.
- N6 imports `DEFAULT_MAX_ITERATIONS` from
  `assemblyzero.workflows.testing.state` beside `TestingWorkflowState`, and
  the fallback reads it.
- Nothing else in the tree named the old constant (fixed-string grep over
  `assemblyzero`, `tools` and `tests`: the definition and its one use only).

Both numbers were 5, so the behaviour does not change; the fix is the single
source. The issue's alternative, a separate E2E counter and cap, is a design
choice and is not built: the E2E loop's budget stays the shared one. Whether
`max_iterations` is seeded is answered in code: `orchestrator/stages.py`
seeds it into the payload for an orchestrated run.

## 3030: N6 leaves a trace when no E2E test is collected

The issue's two cases (exit 5, and the string fallback on another non-zero
exit) are now one condition. #3585 made it halt when E2E or integration files
were named but collected nothing; that halt is unchanged. The remaining case,
no such file and no marked test, still goes on to finalize as #3585 pinned it,
and used to leave no trace.

- Requirement 1: before that return N6 now calls `log_workflow_execution`
  with `event="e2e_not_run"`, `workflow_type="testing"`, the issue number,
  and `details={"reason": "no tests matched the e2e/integration markers"}`,
  the issue's own text, in the shape of the `e2e_failed` and `e2e_complete`
  calls. A failed write raises `WorkflowAuditError` and is not caught, as for
  the two sibling events: a lost event is loud.
- Requirement 2: `e2e_verdict: str` is declared once in
  `TestingWorkflowState`, next to `e2e_output`, and the not-run return
  carries `"e2e_verdict": "not_run"`. The key is declared, so the graph keeps
  it (#2018); no invoke payload needs it, as N6 writes it.

### Defaults chosen (reversible), for the operator's ruling

- The order's batch line read "Closes nothing; it serves #3030, #3031". The
  default built is that the PR closes both, each issue's requirements being
  met.
- Requirement 2 says the fact is carried in state "so the finalize node and
  the operator-facing report can say 'E2E: no tests collected'". The default
  built is that the state key meets it. The finalize report row is not
  changed: it still derives its E2E verdict from the raw pytest output, and
  for a not-run output it can print `Failed`. That row is open issue #3034's
  defect, and #3034 asks for the same key name, `e2e_verdict`, so it reads
  the key this batch declares.

## Not built

- A separate E2E iteration counter and cap (the 3031 alternative).
- A trace on the `skip_e2e` return. It is also a no-run path and unlogged,
  but it is requested by a flag, and the issue puts it outside its
  requirements, calling the flag case handled correctly. #3034 gives the
  skip its own verdict value, `skipped`, in state. No follow-up issue was
  filed.
- A value for `e2e_verdict` on the pass, fail, halt, circuit-breaker and skip
  returns, and any change to `finalize.py`, the lessons template or `audit.py`
  (all #3034).
- Any change to the #3585 halt for named E2E files, or making an absent E2E
  suite a failure (the operator's question, as the issue says).

## Files

- `assemblyzero/workflows/testing/nodes/e2e_validation.py`
- `assemblyzero/workflows/testing/state.py`
- `tests/unit/test_e2e_iteration_constant_3031.py` (new)
- `tests/unit/test_e2e_not_run_trace_3030.py` (new)
- `docs/reports/3030/implementation-report.md`, `docs/reports/3030/test-report.md`

No gate-registry row changes: no `return` is added or removed and no halt
site is added; the new key rides on the existing not-run return. No baseline
changes. No version bump (0.1.0).

## Verification

Full unit suite: 17441 passed, 66 skipped, 7 deselected, 6 xfailed, 37 warnings in 567.81s (0:09:27)
