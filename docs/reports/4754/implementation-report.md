# Implementation Report: Issue #4754

**Issue:** `martymcenroe/AssemblyZero#4754` (prevent `TestProcessPrDeferralStaleBranchPriority` from running real `git` against fixed `/tmp` paths)
**Branch:** `4754-dependabot-cleanup-stub`
**Date:** 2026-12-03 (US Central)

## Changes

1. **`tests/unit/tools/test_dependabot_review.py` (R1–R2, AC1–AC2):**
   - Updated `TestProcessPrDeferralStaleBranchPriority._stub_pipeline()` to accept `tmp_path`, stub `dependabot_review.cleanup_worktree` (returning `None` instead of spawning real `git worktree remove` / `git branch -d`), and return `tmp_path / "fake"` as the stubbed worktree path.
   - Updated all three deferral tests (`test_stale_branch_triggers_rebase_not_recreate`, `test_current_branch_multi_package_still_recreates`, `test_current_branch_single_package_neither_action`) to pass `tmp_path / "main"` instead of `Path("/tmp/main")`, keeping all existing assertions unchanged.
   - Added `test_deferral_tests_start_no_subprocess`, which records calls to `subprocess.Popen.__init__` across all three deferral scenarios and fails if any subprocess is started (AC1).
   - Replaced all remaining fixed `Path("/tmp/wt")` calls across `tests/unit/tools/test_dependabot_review.py` with `tmp_path / "wt"` so `grep -n '"/tmp/' tests/unit/tools/test_dependabot_review.py` returns zero matches (AC2).
   - Cleaned three pre-existing Ruff lint warnings in `tests/unit/tools/test_dependabot_review.py` (`RUF100`, `RUF059`, `ISC004`).
