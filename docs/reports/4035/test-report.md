# Test Report — CLI & Scorecard Tools Loud-Failure Batch (#4035, #4047, #4081, #4112)

## Full Unit Suite

- Command: `poetry --directory /home/mcwiz/Projects/AssemblyZero-4035 run pytest /home/mcwiz/Projects/AssemblyZero-4035/tests/unit -q`
- Result: **`15780 passed, 67 skipped, 7 deselected, 7 xfailed`** (`exit 0`, 517.71s)
- Loud-failure baseline: lowered from `103` to `102` (`BASELINE_CEILING = 102`), verified by `tests/unit/test_loud_failure_check.py`.
- Regression coverage: 27 dedicated tests in `tests/unit/test_cli_tools_loud_failure_4035.py` (one per sweep site across `#4035`, `#4047`, `#4081`, `#4112`), plus updated legacy tests in `tests/unit/test_profile_bench.py`, `tests/unit/test_model_scorecard.py`, and `tests/unit/test_gate/test_integration.py`.
- Lint: `ruff check` clean across all modified and added files.
