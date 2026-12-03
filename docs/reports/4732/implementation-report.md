# Implementation Report: Issue #4732

**Issue:** `martymcenroe/AssemblyZero#4732` (bring each target's local primary checkout to `origin/main` after workflow landing)
**Branch:** `4732-lander-checkout-sync`
**Date:** 2026-12-03 (US Central)

## Changes

1. **`tools/land_staged_workflow.py` (R1–R10):**
   - Added `CheckoutResult`, `default_projects_root()` (`Path(__file__).resolve().parent.parent.parent`), `checkout_path(repo, projects_root=None)`, `sync_local_checkout(repo, projects_root=None)`, and `print_checkout_summary(results)`.
   - After a target lands (`merge_pr` + `delete_branch`) or returns early as already landed (`already exists` without `--replace`, or `identical` with `--replace`), `sync_local_checkout` brings `<Projects root>/<repo>` to `origin/main` via `git -C <checkout> fetch origin` followed by `git -C <checkout> merge --ff-only origin/main` ONLY when `git -C <checkout> branch --show-current` prints `main` (never switching branch, stashing, resetting, or rebasing).
   - Leaves absent paths, non-git directories, and checkouts on another branch (or detached HEAD) untouched as `"skipped"` (reported with reason; does not fail exit code).
   - Leaves failed fetches, refused fast-forwards (diverged local commits or conflicting uncommitted edits), and strictly-ahead `main` checkouts untouched as `"failed"` (reported with git's first error line or ahead count; causes non-zero exit code).
   - Prints exact per-target lines (`checkout <path>: fast-forwarded <old7>..<new7>`, `checkout <path>: already at origin/main`, or `checkout <path>: left behind -- <reason>`) and an end-of-run summary listing only checkouts not brought to `origin/main` with their reasons.
   - In `--dry-run`, touches no checkout and prints which checkout would be fast-forwarded.
2. **`tools/land_workflow_plan.py` (R1–R10):**
   - In `run()`, calls `lsw.sync_local_checkout(t["repo"], projects_root=projects_root)` immediately after each `"landed"` and `"already"` target, printing its checkout line; continues landing remaining targets on checkout failure and exits non-zero at the end after printing `lsw.print_checkout_summary(checkout_results)` when any checkout failed (never changing exit code for skipped checkouts).
   - In `dry_run()`, prints per target which checkout would be fast-forwarded without running git.
3. **`tests/unit/tools/test_land_staged_workflow.py` and `tests/unit/tools/test_land_workflow_plan.py` (T1–T7, AC1–AC5):**
   - Added real-git tests (bare origin + clone under `tmp_path`, zero git mocks) covering T1 (behind on `main` fast-forwarded), T2 (other branch untouched, exit 0), T3 (ahead + behind and strictly-ahead refused, exit 1), T4 (conflicting dirty file preserved byte-for-byte, exit 1), T5 (missing checkout reported, exit 0), T6 (dry run starts zero subprocesses and prints checkout paths), T7 (`"already"` still fast-forwards behind checkout), and multi-target R9/AC5 summary exclusivity.
