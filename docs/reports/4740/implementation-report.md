# Implementation Report: Issue #4740

**Issue:** `martymcenroe/AssemblyZero#4740` (avoid calling `os.kill(pid, 0)` on Windows, which sends `CTRL_C_EVENT`)
**Branch:** `4740-windows-pid-liveness`
**Date:** 2026-12-03 (US Central)

## Changes

1. **`assemblyzero/workflows/orchestrator/resume.py` (R1–R2):**
   - Added `_is_pid_alive_windows(pid)` querying the process table via `psutil.Process(pid).status()` (`NoSuchProcess` -> `False`, `AccessDenied` -> `True`, `STATUS_ZOMBIE` -> `False`, `pid <= 0` -> `False`) without ever calling `os.kill`.
   - Updated `_is_pid_alive(pid)` to route `os.name == "nt"` to `_is_pid_alive_windows(pid)`, leaving the POSIX `os.kill(pid, 0)` branch unchanged.
   - Cleaned pre-existing Ruff `UP017` (`datetime.UTC`) and `I001` import sorting in the touched file.
2. **`tests/unit/test_agy_answer_then_hang.py` (R1 / R3):**
   - Replaced the unguarded `os.kill(pid, 0)` pre-check inside `_is_alive()` with direct `/proc/{pid}/stat` read handling `FileNotFoundError`/`ProcessLookupError` (matching `tests/unit/test_dependabot_outcomes.py`).
3. **`tests/unit/test_pid_liveness_4740.py` (T1–T3, AC1–AC2):**
   - T1 (`test_t1_windows_path_never_calls_os_kill`): patches `os.name == "nt"` and replaces `os.kill` with a failure sentinel; verifies `_is_pid_alive` returns `True` for `os.getpid()` and `False` for a reaped child PID (and non-positive PIDs).
   - T2 (`test_t2_posix_path_unchanged`): verifies POSIX `_is_pid_alive` returns `True` for `os.getpid()` and `False` for a reaped child PID.
   - T3 (`test_t3_no_unguarded_os_kill_zero_in_repository`): AST-scans every `.py` file under `assemblyzero/`, `tools/`, and `tests/` to fail if any `os.kill(..., 0)` call exists outside a POSIX-only branch (including a self-check proving an unguarded call is caught).
