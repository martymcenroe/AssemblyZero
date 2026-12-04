# Test Report: Issue 4883

## Targeted Regression Suites

Command:

```bash
poetry run pytest \
  tests/unit/test_pr_stale_remote.py \
  tests/unit/test_leavings_janitor.py \
  tests/unit/test_leavings_loud_failure.py \
  tests/unit/test_speedrun_worktrees.py \
  tests/unit/test_worktrees_loud_failure.py \
  tests/unit/test_input_rebuild_from_refs.py \
  tests/unit/test_mock_roll.py \
  tests/unit/test_restore_preserved_leavings.py \
  tests/unit/test_impl_resume_from_preserved_attempt.py \
  tests/unit/test_purge_graveyard_creators_4797.py \
  tests/unit/test_interaction_matrix.py \
  tests/unit/test_fail_open_audit.py \
  tests/unit/test_audit_gate_hygiene_4248.py \
  tests/unit/test_archive_bundles_graveyard.py \
  tests/unit/test_speedrun_and_isolation_4286.py \
  tests/unit/test_worktree_readonly_retry.py -q
```

- Targeted runs passed with zero failures, covering:
  - T1 (R1): `preserve_and_clear` snapshots untracked pipeline leavings under `data/speedrun/leavings/<stamp>/` with byte verification and creates zero `graveyard/*` refs locally or on origin.
  - T2 (R2): `sweep_pipeline_worktrees` keeps dirty registered worktrees intact, alerts the operator, continues sweeping clean worktrees, and creates zero `graveyard/*` refs.
  - T3 (R3): `_reconcile_stale_remote_branch` refuses diverged remotes loudly, preserves both local and remote commits untouched, alerts the operator, and creates zero `graveyard/*` refs.
  - T4 (R5): Repository-wide taint-aware AST scan over `tools/**/*.py` and `assemblyzero/**/*.py` passes on the codebase and catches both direct and variable-bound `graveyard/*` ref creations/pushes.

## Full Unit Suite

Command:

```bash
PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q
```

Result:

- `16534 passed, 67 skipped, 7 deselected, 7 xfailed` in `624.15s` (`10m 24s`).
