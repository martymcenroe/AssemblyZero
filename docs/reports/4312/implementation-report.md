# Implementation Report: Testing Execution Loud-Failure & Validation Batch

Issues addressed: `#4299`, `#4300`, `#4309`, `#4310`, `#4312`.

## Summary of Changes

1. **Edit-script output validation in N4 (issue `#4299`)**
   - `assemblyzero/workflows/testing/nodes/implementation/orchestrator.py`: After `try_edit_script_fix` applies a patch (when `outcome.no_edit is None` and `code is not None`), N4 now calls `validate_code_response(code, filepath, existing_content, repo_root=..., planned_paths=planned_paths, spec_text=lld_content)` before writing to disk.
   - When validation rejects the patch (syntax error, unresolvable import, size gate, etc.), N4 prints `[EDIT-SCRIPT] validation failed for <filepath>: <reason>` and clears `code = None`, so implementation files fall back to `generate_file_with_retry` while protected test files remain unchanged on disk.
   - `no_edit` declines bypass validation untouched.

2. **Fail loud on missing or unreadable listed test files in N4 (issue `#4300`)**
   - `assemblyzero/workflows/testing/nodes/implementation/orchestrator.py`: When building `test_content` from `state["test_files"]`, N4 checks both the given path and `repo_root / tf_path` for relative paths. If a listed test file does not exist or raises `OSError`/`UnicodeDecodeError` when read, N4 writes an `ERROR` line to `sys.stderr` naming the file (and exception on read failure) and returns `{"error_message": ..., "implementation_files": []}` to route through `HALT`, never appending an orphan `# From <file>` header.

3. **Route `RunnerError` and scenario coverage `ValueError` through `HALT` (issue `#4309`)**
   - `assemblyzero/workflows/testing/nodes/verify_phases.py`: Added `_halt_runner_failed(node, label, error)` helper writing `ERROR` to stderr and returning `{"next_node": "end", "error_message": ...}`.
   - `_verify_red_non_pytest` catches `(CoverageReportError, RunnerError)` around `runner.run_tests(...)` and routes through `_halt_runner_failed`.
   - `_verify_green_non_pytest` catches `(CoverageReportError, RunnerError)` around `runner.run_tests(...)` and catches `ValueError` around `runner.compute_scenario_coverage(...)`, routing through `_halt_runner_failed` / `_halt_coverage_unreadable`.
   - `_full_suite_gate` catches `(CoverageReportError, RunnerError)` around `runner.run_tests(test_paths=None)` and routes through `_halt_full_suite_gate`.
   - Unexpected exceptions (such as `KeyError`) remain uncaught and escape loudly.

4. **Route `PhaseStepError` and `SymbolCheckError` in N4c through `HALT` (issue `#4310`)**
   - `assemblyzero/workflows/testing/nodes/augment_tests.py`: Catches `SymbolCheckError` around both `_candidate_failures` calls (generation and repair) and `PhaseStepError` around both `_keep_passing_additions` calls (generation and repair), restoring the original test file and returning `_halt_augment_cannot_run(...)` so the workflow routes through `HALT`. Unexpected exceptions still escape.

5. **Distinguish absent pytest `TOTAL` coverage row from `0.0%` (issue `#4312`)**
   - `assemblyzero/workflows/testing/audit.py`: `parse_pytest_output` now sets `"coverage": None` when no `TOTAL` coverage row appears in pytest output instead of fabricating `0.0`.
   - `assemblyzero/workflows/testing/nodes/verify_phases.py`: `_verify_green_pytest_single` formats `None` coverage safely (`"not measured"`) and raises `CoverageReportError("pytest printed no coverage TOTAL row, so coverage was not measured")` when all tests pass without a `TOTAL` row, so the existing `CoverageReportError` handler discards any coverage report and halts loudly through `HALT`.

6. **Gate Registry & Test Fixture Alignment**
   - `assemblyzero/core/gate_registry.py`: Registered the two new `orchestrator.py::implement_code` halt returns under `impl.input_precondition` and `verify_phases.py::_halt_runner_failed` under `impl.runner_unavailable`.
   - Updated `tests/unit/test_testing_audit_loud_failure.py` (removed strict `xfail` on `test_320_no_total_row_is_not_measured`), `tests/unit/test_testing_workflow.py`, `tests/unit/test_failed_patch_on_a_test_file_leaves_it.py`, `tests/unit/test_failure_attribution_by_frame.py`, `tests/unit/test_modify_on_missing_is_an_add.py`, `tests/unit/test_orchestrator_loud_failure.py`, and `tests/unit/test_planned_imports_resolve.py` to match the tightened contracts.
   - Added comprehensive regression tests in `tests/unit/test_testing_execution_batch3_4299_4312.py`.
