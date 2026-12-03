# Test Report — Ops Tools Loud-Failure Batch (#4046, #4082, #4103, #4104)

## Full Unit Suite

- Command: `poetry --directory /home/mcwiz/Projects/AssemblyZero-4046 run pytest /home/mcwiz/Projects/AssemblyZero-4046/tests/unit -q`
- Result: **`15813 passed, 67 skipped, 7 deselected, 7 xfailed`** (`exit 0`, 526.42s)
- Regression coverage: 33 dedicated tests in `tests/unit/test_ops_tools_loud_failure_4046.py` (one per sweep-ledger site across `#4046`, `#4082`, `#4103`, `#4104`), plus updated legacy test expectations in `tests/unit/tools/test_modernize_dependencies.py`.
- Loud-failure check: `tests/unit/test_loud_failure_check.py` passed cleanly.
- Lint: `ruff check` clean across all modified and added files.
