# Test Report — Hooks, Usage & Worker Tools Loud Failure Batch

Issues: #4022, #4023, #4024, #4025, #4026, #4028, #4030, #4031

## Verification

- **Loud-failure baseline check:** `poetry run pytest tests/unit/test_loud_failure_check.py -q` -> `18 passed` (`BASELINE_CEILING = 96`, down from `99`; 3 `swallowed_handler` entries eliminated).
- **Targeted regression suite:** `230 passed, 1 skipped in 4.03s`.
- **Full unit test suite:** `poetry run pytest tests/unit -q` -> `15875 passed, 67 skipped, 7 deselected, 7 xfailed, 35 warnings in 523.59s` (`exit 0`).
- **Linter:** `ruff check` clean across all modified and added Python files.
