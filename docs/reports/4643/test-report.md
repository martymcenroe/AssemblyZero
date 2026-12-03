# Test Report — AssemblyZero Core Tools Loud Failure Batch

Issues: #4643, #4644, #4645, #4646

## Commands & Results

1. **Targeted unit tests (with loud-failure scanner & lineage/archival/rmtree guards):**
   - `poetry --directory /home/mcwiz/Projects/AssemblyZero-4643 run pytest tests/unit/test_az_tools_loud_failure_4643.py tests/unit/test_loud_failure_check.py tests/unit/test_archival_tool_passes_the_guard.py tests/unit/test_archive_keeps_venv.py tests/unit/test_worktree_cleanup.py tests/unit/test_rmtree_sites_are_gated.py tests/unit/test_assemblyzero_generate.py -q`
   - Result: `125 passed` (`exit 0`)
2. **Full unit test suite (uncontended):**
   - `poetry --directory /home/mcwiz/Projects/AssemblyZero-4643 run pytest /home/mcwiz/Projects/AssemblyZero-4643/tests/unit -q`
   - Result: `15707 passed, 67 skipped, 7 deselected, 7 xfailed, 35 warnings in 536.65s` (`exit 0`)
3. **Lint:**
   - `ruff check` on all modified and added Python files: `All checks passed!`
