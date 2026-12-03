# Implementation Report — Issue #4838

## Summary

Replaced the `try`/`except` + `# fail-open:` implementation of `_is_pid_alive_windows()` in `assemblyzero/workflows/orchestrator/resume.py` with `pid in psutil.pids()` (returning `False` for `pid <= 0`).

## Changes

- `assemblyzero/workflows/orchestrator/resume.py`: `_is_pid_alive_windows()` now checks `pid in psutil.pids()` without catching `psutil.NoSuchProcess`/`psutil.AccessDenied` or emitting `# fail-open:` markers, satisfying both `tests/unit/test_loud_failure_check.py` (ADR 0236 / Standard 0034) and `tests/unit/test_fail_open_audit.py` while preserving `#4740`'s guarantee that `os.kill(..., 0)` is never called on Windows.
