# Implementation Report: Issues #4758 and #4759

**Issues:** `martymcenroe/AssemblyZero#4758` (`--timeout <seconds>` on `tools/test-gate.py`) and `martymcenroe/AssemblyZero#4759` (preserve pytest output tail and last started test on timeout)
**Branch:** `4758-test-gate-timeout`
**Date:** 2026-12-03 (US Central)

## Changes

1. **`tools/test_gate/parser.py` (#4758 R1, #4759 R1):**
   - Added `DEFAULT_PYTEST_TIMEOUT = 1800`, `TIMEOUT_TAIL_LINES = 50`, `extract_last_started_test()`, and `tail_lines()`.
   - Updated `run_pytest(args, timeout=DEFAULT_PYTEST_TIMEOUT)` so `timeout=0` or `timeout=None` disables the subprocess timeout cap while keeping `1800` as the default.
   - Launched pytest with `PYTHONUNBUFFERED=1` so verbose collection and test-start lines flush into pipes immediately; on `subprocess.TimeoutExpired`, kills the process, drains captured stdout/stderr, preserves at least the last 50 lines of pytest output, and prints `Last test started: <node_id>` alongside `pytest timed out after <N> seconds` while still returning exit code `1`.
2. **`tools/test-gate.py` (#4758 R1):**
   - Added `--timeout <seconds>` (supporting both `--timeout N` and `--timeout=N`, validating non-negative integers with exit `2` on invalid input, `0` meaning no timeout, default `1800`) and passed `timeout=timeout` to `run_pytest(...)`.
   - Cleaned pre-existing Ruff lint notices (`_strict`, `SIM102`, `datetime.UTC`, `print(file=sys.stderr)`).
3. **`tests/unit/test_gate/test_timeout_4758_4759.py` (#4758 T1, #4759 T1):**
   - Real subprocess tests against a 3-second sleeping pytest fixture proving `--timeout 1` exits non-zero with timeout message, collection line, and sleeping test ID (`test_sleeper.py::test_slow_sleeper`), while `--timeout 0` passes (`2 passed`).
   - Verifies `TIMEOUT_TAIL_LINES >= 50` and `DEFAULT_PYTEST_TIMEOUT == 1800`.
