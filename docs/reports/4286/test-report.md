# Test Report: Speedrun Report, Worktree Sweep & Test Isolation (Issues #4286, #4287, #4288, #4289)

## Verification Summary

- **Lint (`ruff check tests/unit/test_speedrun_and_isolation_4286.py tests/home_state_guard.py tests/conftest.py`):** All checks passed (0 errors).
- **Targeted regression + affected test suites (12 files):** `318 passed` (initial gate + `154 passed` after syncing onto `adb4db55`).
  - `tests/unit/test_speedrun_and_isolation_4286.py`
  - `tests/unit/test_factory_report.py`
  - `tests/unit/test_factory_report_loud_failure.py`
  - `tests/unit/test_worktrees_loud_failure.py`
  - `tests/unit/test_speedrun_worktrees.py`
  - `tests/unit/test_home_state_guard.py`
  - `tests/unit/test_circular_imports.py`
  - `tests/unit/test_cascade_events.py`
  - `tests/unit/test_audit_default_arg_patches.py`
  - `tests/unit/test_fail_open_audit.py`
  - `tests/unit/test_gate_registry.py`
  - `tests/unit/test_loud_failure_check.py`
- **Full unit test suite (`poetry run pytest tests/unit -q`):** `16480 passed, 67 skipped, 7 deselected, 7 xfailed` (0 failures; unit-test real-`workflow_state` read guard passed across all 16,480 unit tests).
