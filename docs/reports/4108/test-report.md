# Test Report: Loud Failure for tools/speedrun_reset.py (4108)

## Verification Results

1. **Targeted regression & loud-failure check suite:**
   - Command: `poetry --directory /home/mcwiz/Projects/AssemblyZero-4108 run pytest tests/unit/test_speedrun_reset_loud_failure_4108.py tests/unit/test_restore_branch_disposition.py tests/unit/test_branch_decoration_parsing.py tests/unit/test_orphaned_roll_guards.py tests/unit/test_rmtree_sites_are_gated.py tests/unit/test_speedrun_launch_gates.py tests/unit/test_kill_disposes_the_attempt_branch.py tests/unit/test_speedrun_reset.py tests/unit/test_stage_finality_launcher.py tests/unit/test_loud_failure_check.py -q`
   - Result: `151 passed, 0 failed` (114 + 37 across targeted suites)
2. **Linter (Ruff):**
   - Command: `poetry --directory /home/mcwiz/Projects/AssemblyZero-4108 run ruff check tools/speedrun_reset.py tests/unit/test_speedrun_reset_loud_failure_4108.py tests/unit/test_restore_branch_disposition.py tests/unit/test_speedrun_launch_gates.py tests/unit/test_kill_disposes_the_attempt_branch.py tests/unit/test_speedrun_reset.py tests/unit/test_stage_finality_launcher.py`
   - Result: `All checks passed!`
3. **Full unit test suite:**
   - Command: `poetry --directory /home/mcwiz/Projects/AssemblyZero-4108 run pytest tests/unit -q`
   - Result: `16139 passed, 67 skipped, 7 deselected, 7 xfailed, 0 failed in 543.30s`
4. **Loud-failure baseline:**
   - Unchanged at `84` (`tools/speedrun_reset.py` held no parser-visible baseline entries).
