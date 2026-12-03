# Test Report: Issue #4732

**Issue:** `martymcenroe/AssemblyZero#4732`
**Branch:** `4732-lander-checkout-sync`
**Date:** 2026-12-03 (US Central)

## Verification Results

1. **Targeted workflow lander suites (`tests/unit/tools/test_land_staged_workflow.py` and `tests/unit/tools/test_land_workflow_plan.py`):**
   - Command: `poetry --directory /home/mcwiz/Projects/AssemblyZero-4732 run pytest tests/unit/tools/test_land_staged_workflow.py tests/unit/tools/test_land_workflow_plan.py -q`
   - Result: `122 passed, 1 warning in 2.70s`
   - Coverage (all against real git bare origin + clone repositories under pytest `tmp_path`, zero git mocks):
     - T1 (AC1, AC2, AC4, AC5): clone on `main` and behind fast-forwards to `origin/main`, prints `checkout <path>: fast-forwarded <old7>..<new7>`, excluded from left-behind summary, exit `0`.
     - T2 (AC2, AC4, AC5): clone on another branch leaves HEAD and branch unchanged, prints `checkout <path>: left behind -- on branch ..., not main`, listed in summary, exit `0`.
     - T3 (AC2, AC4, AC5): clone with local commit ahead of `origin/main` (both diverged and strictly ahead) refuses fast-forward, leaves HEAD unchanged, lists in summary, exits `1`.
     - T4 (AC3, AC4, AC5): clone with uncommitted change to an incoming file preserves bytes verbatim, leaves HEAD unchanged, lists in summary with git's error line, exits `1`.
     - T5 (AC4, AC5): absent checkout reported as `checkout absent`, listed in summary, exit `0`.
     - T6 (R10): dry run starts zero subprocesses (`subprocess.Popen.__init__` guard) and prints each target's checkout path.
     - T7 (R2): `"already"` targets (`already exists` / `identical` in `land_staged_workflow.py`, `"already"` in `land_workflow_plan.py`) still fast-forward behind checkouts.
     - Multi-target R9 / AC5 (`test_r9_ac5_checkout_failure_continues_landing_and_summary_lists_only_left_behind`): checkout failure on target 1 does not abort landing targets 2 and 3; summary lists only failed/skipped targets; final exit code is `1`.
2. **Full unit test suite:**
   - Command: `poetry --directory /home/mcwiz/Projects/AssemblyZero-4732 run pytest tests/unit -q`
   - Result: `15473 passed, 67 skipped, 7 deselected, 7 xfailed` (one unrelated timing flake in `tests/unit/test_gate/test_timeout_4758_4759.py` under concurrent CPU load; standalone re-run of `tests/unit/test_gate/test_timeout_4758_4759.py` passed `3 passed in 5.85s` and a dedicated follow-up issue was filed).
3. **Linter:**
   - Command: `poetry --directory /home/mcwiz/Projects/AssemblyZero-4732 run ruff check --config pyproject.toml tools/land_staged_workflow.py tools/land_workflow_plan.py tests/unit/tools/test_land_staged_workflow.py tests/unit/tools/test_land_workflow_plan.py`
   - Result: `All checks passed!`
