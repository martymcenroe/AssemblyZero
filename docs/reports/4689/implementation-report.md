# Implementation Report: Issue #4689

## Summary

Fixes resumed implementation runs that halted on iteration 0 after N4 wrote its planned files so N3 recognizes them as a later attempt and routes through the green gate instead of halting as pre-existing implementation.

## Changes

- **`assemblyzero/workflows/testing/state.py`:**
  - Declared `is_resumed_run: bool` in `TestingWorkflowState` so the resume state survives past N2.5's clearing of `resume_pass`.
- **`assemblyzero/workflows/testing/nodes/validate_tests_mechanical.py`:**
  - Preserved `#4508`'s clearing of `scaffold_reused` and `resume_pass` after N2.5 while recording `is_resumed_run = True` whenever `state.get("resume_pass")` was set.
- **`assemblyzero/workflows/testing/nodes/verify_phases.py`:**
  - Updated `_implementation_already_exists()` so `is_later_attempt` is True when `retry_mode`, `resume_pass`, or `is_resumed_run` is set, or `iteration_count > 0`, ensuring both the red marker and planned-file signals are consulted on iteration-0 resumes while keeping first-attempt runs subject to the `#2337` pre-existing-implementation guard.
- **`tools/run_implement_from_lld.py`:**
  - Seeded `initial_state["is_resumed_run"] = True` alongside `initial_state["resume_pass"] = True` when `--resume` is passed.
- **`tests/unit/test_resume_iter0_red_phase_4689.py` (new):**
  - Added regression tests covering T1 (R1/R2 unit, N2->N2.5->N3, and LangGraph resume routing to `N5_verify_green`) and T2 (R3 fresh run on identical tree still halting at N3).
