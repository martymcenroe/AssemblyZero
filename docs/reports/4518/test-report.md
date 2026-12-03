# Test Report: New-Repo Lock Sync, Indented Diff Headers & Unmeasured Vitest Gate (Issues #4518, #4559, #4488)

## Verification Summary

- **Lint (`ruff check assemblyzero/utils/diff_headers.py tests/unit/test_new_repo_diff_headers_vitest_4518.py`):** All checks passed (0 errors).
- **Targeted regression + affected test suites (13 files):** `410 passed` in `18.69s`
  - `tests/unit/test_new_repo_diff_headers_vitest_4518.py`
  - `tests/unit/test_diff_header_paths.py`
  - `tests/unit/test_n5_unmeasured_vitest_project.py`
  - `tests/unit/test_new_repo.py`
  - `tests/unit/test_new_repo_4810_4806_4802.py`
  - `tests/unit/test_new_repo_4818_4808_4803.py`
  - `tests/unit/test_new_repo_loud_failure_4083.py`
  - `tests/unit/test_new_repo_pypi.py`
  - `tests/unit/test_new_repo_python_version.py`
  - `tests/unit/test_audit_default_arg_patches.py`
  - `tests/unit/test_fail_open_audit.py`
  - `tests/unit/test_gate_registry.py`
  - `tests/unit/test_loud_failure_check.py`
- **Full unit test suite (`poetry run pytest tests/unit -q`):** `16490 passed, 67 skipped, 7 deselected, 7 xfailed` (0 failures)
