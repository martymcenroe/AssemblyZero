# Test Report: Loud Failure for Fleet Operations Tools (#4051, #4053, #4054, #4055, #4056, #4057, #4073, #4077)

## Automated Checks

1. **Targeted unit tests + loud-failure gate:**
   - Command: `poetry --directory /home/mcwiz/Projects/AssemblyZero-4051 run pytest tests/unit/test_loud_failure_check.py tests/unit/test_fleet_ops_loud_failure_4051.py tests/unit/tools/test_fleet_delete_pr_sentinel.py -q`
   - Result: `118 passed in 2.89s` (`test_loud_failure_check.py`: 18 passed, baseline `89`, `BASELINE_CEILING = 89`).

2. **Full unit test suite (uncontended):**
   - Command: `poetry --directory /home/mcwiz/Projects/AssemblyZero-4051 run pytest /home/mcwiz/Projects/AssemblyZero-4051/tests/unit -q`
   - Result: **`16009 passed, 67 skipped, 7 deselected, 7 xfailed, 35 warnings in 569.02s (0:09:29)`** (exit 0).

3. **Linter:**
   - Command: `poetry --directory /home/mcwiz/Projects/AssemblyZero-4051 run ruff check` on all 8 modified tools and 3 test files.
   - Result: `All checks passed!`.
