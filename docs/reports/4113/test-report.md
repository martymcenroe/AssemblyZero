# Test Report — Tool Helpers Loud Failure Batch

Issues: #4113, #4114, #4116, #4123, #4124, #4125, #4126, #4129

## Verification

- **Loud-failure baseline check:** `poetry run pytest tests/unit/test_loud_failure_check.py -q` -> `18 passed` (`BASELINE_CEILING = 99`, down from `102`; 3 `swallowed_handler` entries eliminated).
- **Targeted regression suite:** `poetry run pytest tests/unit/test_issue_104.py tests/unit/test_helpers_loud_failure_4113.py tests/unit/test_loud_failure_check.py -q` -> `102 passed, 1 warning in 3.12s`.
- **Full unit test suite:** `poetry run pytest tests/unit -q` -> `15836 passed, 67 skipped, 7 deselected, 7 xfailed, 35 warnings in 577.83s` (`exit 0`).
- **Linter:** `ruff check` clean across all modified and added Python files.
