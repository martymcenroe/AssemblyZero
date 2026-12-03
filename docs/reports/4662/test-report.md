# Test Report — Backfill Tools Loud Failure Batch

Issues: #4662, #4663, #4664, #4665

## Commands & Results

1. **Targeted unit tests (with loud-failure baseline check at `BASELINE_CEILING = 103`):**
   - `poetry --directory /home/mcwiz/Projects/AssemblyZero-4662 run pytest tests/unit/test_loud_failure_check.py tests/unit/test_backfill_tools_loud_failure_4662.py tests/unit/test_backfill_assemblyzero_flag.py tests/unit/test_backfill_canonical_labels.py tests/unit/tools/test_backfill_issue_audit.py -q`
   - Result: `153 passed` (`exit 0`)
2. **Full unit test suite (uncontended):**
   - `poetry --directory /home/mcwiz/Projects/AssemblyZero-4662 run pytest /home/mcwiz/Projects/AssemblyZero-4662/tests/unit -q`
   - Result: `15753 passed, 67 skipped, 7 deselected, 7 xfailed, 35 warnings in 514.57s` (`exit 0`)
3. **Lint:**
   - `ruff check` on all modified and added Python files: `All checks passed!`
