# Implementation Report: Issue 4883

## Summary

Purged the remaining `graveyard/*` branch creators inside `assemblyzero/` following the 2026-11-15 operator ruling withdrawing ADR-0217 Option G' (follow-up to #4797). Zero modules under `tools/` or `assemblyzero/` now create, rename into, or push `graveyard/*` refs.

## Changes

- `assemblyzero/speedrun/leavings.py` (R1): Removed `GRAVEYARD_LEAVINGS_PREFIX` and git branch/push preservation in `preserve_and_clear()`. Pipeline file leavings are now snapshotted under gitignored `data/speedrun/leavings/<stamp>/` with byte-for-byte `filecmp.cmp(..., shallow=False)` verification before unlinking originals. Any snapshot, verification, or unlink failure leaves originals intact, logs at ERROR, and alerts the operator.
- `assemblyzero/speedrun/restore.py` (R4): Added `leavings_snapshot_files()` (newest-first across main checkout and worktree) and updated `_sources()` / `restore_artifact()` to search preserved snapshots after live `{issue}-lld` branches and before read-only legacy `graveyard/*` refs, enforcing `settled_sha` content-hash checks on snapshots too.
- `assemblyzero/speedrun/worktrees.py` (R2): Rewrote `_preserve_dirty()` to keep dirty registered worktrees intact on disk (`action="kept-dirty"`, `ok=False`, `branch=None`), previewing dirty files from `git status --short` and alerting the operator via `_sweep_failed` without creating or pushing `graveyard/*` branches or using `--force`.
- `assemblyzero/workflows/orchestrator/stages.py` (R3): Updated `_reconcile_stale_remote_branch()` so a diverged remote branch logs an error, alerts the operator, and raises `RuntimeError` naming `origin/<branch>` and its tip SHA without pushing `graveyard/<branch>-<stamp>` or deleting the remote branch; updated stale operator guidance at line 2011.
- `assemblyzero/core/interaction_matrix.py` (R4): Updated the `leavings-janitor <-> restore-machinery` and `launch-sweep <-> restore-machinery` cell invariants to reflect byte-verified snapshot preservation.
- Tests (R4, R5): Extended `tests/unit/test_purge_graveyard_creators_4797.py` with taint-aware AST scanning across both `tools/**/*.py` and `assemblyzero/**/*.py` plus T1/T2/T3 tests for `leavings`, `worktrees`, and `stages`, and updated the unit tests covering those three modules and restore behavior.

## Verification

- Ruff clean across modified production and new/updated test modules.
- Full unit suite passed cleanly (`16534 passed, 67 skipped, 7 deselected, 7 xfailed`).
- Public membrane scan confirmed zero private repository names in staged diff, reports, commit message, and PR body.
