# Implementation Report: Issues #4735 and #4834

**Issues:** `martymcenroe/AssemblyZero#4735` (prevent four green-phase unit tests from probing the working directory's real Poetry environment) and `martymcenroe/AssemblyZero#4834` (anchor `tmp_path` `pytest.ini` and give `test_4759_t1` startup headroom under load)
**Branch:** `4735-green-unit-tests-no-cwd-poetry`
**Date:** 2026-12-03 (US Central)

## Changes

1. **`tests/unit/test_green_collection_failure_on_planned_module.py` (#4735 R1 / AC1):**
   - Updated `TestContinueOnCollectionErrors.test_run_pytest_passes_the_flag_when_asked` to patch `verify_phases.require_pytest` alongside `verify_phases.run_command`, so the flag-construction test no longer depends on the working directory having a Poetry environment.
2. **`tests/unit/test_green_loop_contract.py` (#4735 R1–R2 / AC1–AC2):**
   - Updated `TestCoverageScopeIsTheWholeFeature._capture` (shared by `test_one_cov_flag_per_target_in_order`, `test_a_single_string_is_a_one_entry_list`, and `test_no_targets_means_no_cov_flags`) to patch `verify_phases.require_pytest` alongside `verify_phases.run_command`.
   - Added `TestCoverageScopeIsTheWholeFeature.test_run_pytest_refuses_directory_without_environment` (T2 / R2 / AC2), calling `run_pytest` against both an empty `tmp_path` directory and a `tmp_path` directory holding a `pyproject.toml` with no installed Poetry environment, verifying it raises `PhaseStepError` caused by `TargetEnvironmentError` naming the target directory and never invokes `run_command`.
3. **`tests/unit/test_gate/test_timeout_4758_4759.py` (#4834 R1–R2 / AC1):**
   - Updated `_write_sleeping_test()` to write `pytest.ini` inside `tmp_path` so inner pytest anchors `rootdir` to `tmp_path` instead of walking upward to the home directory.
   - Updated `test_4759_t1_timeout_preserves_collection_line_and_names_sleeping_test` to run a 10-second sleeper with `--timeout 3` so collection and `test_fast_pass` reliably complete before timeout triggers even under concurrent CPU load.
