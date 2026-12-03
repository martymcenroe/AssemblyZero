# Test Report: Loud Failure for Utility & Workflow CLI Tools (#4050, #4085, #4088, #4091, #4094, #4095, #4099, #4101, #4127)

## Automated Checks

1. **Targeted unit tests + loud-failure gate:**
   - Command: `poetry --directory /home/mcwiz/Projects/AssemblyZero-4085 run pytest tests/unit/test_loud_failure_check.py tests/unit/test_utility_tools_loud_failure_4085.py -q`
   - Result: `56 passed` (`test_utility_tools_loud_failure_4085.py`: 38 passed; `test_loud_failure_check.py`: 18 passed, baseline `94`, `BASELINE_CEILING = 94`).

2. **Full unit test suite (uncontended):**
   - Command: `poetry --directory /home/mcwiz/Projects/AssemblyZero-4085 run pytest /home/mcwiz/Projects/AssemblyZero-4085/tests/unit -q`
   - Result: **`15947 passed, 67 skipped, 7 deselected, 7 xfailed, 35 warnings in 548.79s (0:09:08)`** (exit 0).

3. **Linter:**
   - Command: `poetry --directory /home/mcwiz/Projects/AssemblyZero-4085 run ruff check` on all 9 modified tools and 2 test files.
   - Result: `All checks passed!`.
