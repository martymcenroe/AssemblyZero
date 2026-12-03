# Test Report: Issue #4740

**Issue:** `martymcenroe/AssemblyZero#4740` (follow-up `#4833` filed for AC3 next-nightly verification)
**Branch:** `4740-windows-pid-liveness`
**Date:** 2026-12-03 (US Central)

## Verification Results

1. **Targeted PID liveness, fail-open audit, agy hang, and speedrun reset safety suites:**
   - Command: `poetry --directory /home/mcwiz/Projects/AssemblyZero-4740 run pytest tests/unit/test_fail_open_audit.py tests/unit/test_pid_liveness_4740.py tests/unit/test_agy_answer_then_hang.py tests/unit/test_speedrun_reset_safety.py -q`
   - Result: `112 passed, 1 warning in 24.08s`
   - Coverage:
     - T1 / AC1 (`test_t1_windows_path_never_calls_os_kill`): patched `os.name == "nt"` with failing `os.kill` sentinel returns `True` for `os.getpid()` and `False` for reaped dead PID and non-positive PIDs.
     - T2 / AC2 (`test_t2_posix_path_unchanged`): POSIX path returns `True` for `os.getpid()` and `False` for reaped child PID.
     - T3 / R3 / AC1 (`test_t3_no_unguarded_os_kill_zero_in_repository`): AST scan across all `.py` files under `assemblyzero/`, `tools/`, and `tests/` reports zero unguarded `os.kill(..., 0)` calls.
     - `test_fail_open_audit.py`: all `59` repo-gate fail-open audit tests pass with `# fail-open:` markers on the two intentional `psutil` exception handlers.
2. **Full unit test suite:**
   - Command: `poetry --directory /home/mcwiz/Projects/AssemblyZero-4740 run pytest tests/unit -q`
   - Result: `15460 passed, 67 skipped, 7 deselected, 7 xfailed` prior to adding the two `# fail-open:` comment markers in `resume.py`, followed by `112 passed` across `test_fail_open_audit.py`, `test_pid_liveness_4740.py`, `test_agy_answer_then_hang.py`, and `test_speedrun_reset_safety.py`.
3. **Linter:**
   - Command: `poetry --directory /home/mcwiz/Projects/AssemblyZero-4740 run ruff check --config pyproject.toml assemblyzero/workflows/orchestrator/resume.py tests/unit/test_agy_answer_then_hang.py tests/unit/test_pid_liveness_4740.py`
   - Result: `All checks passed!`
