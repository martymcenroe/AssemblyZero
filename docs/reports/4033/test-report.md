# Test Report: Loud Failure for Analytics & Lint Tools (#4033, #4034, #4045, #4060, #4075, #4079, #4080, #4086, #4087)

## Automated Checks

1. **Targeted unit tests (new + updated legacy + loud-failure gate):**
   - Command: `poetry --directory /home/mcwiz/Projects/AssemblyZero-4033 run pytest tests/unit/test_analytics_tools_loud_failure_4033.py tests/unit/test_lint_per_repo_claude_md.py tests/unit/test_mine_verdict_patterns.py tests/unit/test_prompt_telemetry.py tests/unit/test_prompt_revision_rank.py tests/unit/test_loud_failure_check.py -q`
   - Result: all passed (`test_analytics_tools_loud_failure_4033.py`: 34 passed; `test_loud_failure_check.py`: 18 passed, baseline `95`, `BASELINE_CEILING = 95`).

2. **Full unit test suite (uncontended):**
   - Command: `poetry --directory /home/mcwiz/Projects/AssemblyZero-4033 run pytest /home/mcwiz/Projects/AssemblyZero-4033/tests/unit -q`
   - Result: **`15909 passed, 67 skipped, 7 deselected, 7 xfailed, 35 warnings in 500.00s (0:08:19)`** (exit 0).

3. **Linter:**
   - Command: `poetry --directory /home/mcwiz/Projects/AssemblyZero-4033 run ruff check` on all changed and added Python files.
   - Result: `All checks passed!`.
