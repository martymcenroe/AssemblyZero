# Implementation Report — Orchestrator & Cleanup Batch 2 (#4296, #4298, #4302, #4308)

## Summary

Resolved four orchestrator and testing-cleanup defects from the #3585 loud-failure sweep:

1. **#4296 (`assemblyzero/workflows/orchestrator/stages.py`)**: Updated `_best_measured_attempt` to pass `target_repo or "."` to `read_measurement`, matching the repository `_git()` queries when `target_repo` is empty so `_best_measured_attempt` and `_recoverable_attempt_branch` agree on repository resolution.
2. **#4298 (`assemblyzero/workflows/testing/nodes/cleanup_helpers.py`, `assemblyzero/workflows/orchestrator/stages.py`, `assemblyzero/workflows/testing/nodes/cleanup.py`)**:
   - Added required `repo_root` parameter (no cwd fallback) to `remove_worktree`, `get_worktree_branch`, and `delete_local_branch`, invoking `git -C <repo_root>` for all three operations.
   - Normalized worktree paths against `repo_root` and `Path.resolve(strict=False).as_posix()` in `get_worktree_branch` so porcelain output matches from any current working directory.
   - Updated both callers (`_remove_orchestrator_worktrees` with `target_repo` and N9 `cleanup` with `repo_root`).
3. **#4302 (`assemblyzero/workflows/orchestrator/stages.py`)**:
   - On `get_worktree_branch` exceptions, `_remove_orchestrator_worktrees` records a note naming the worktree and saying the LLD branch was not checked, emits `ERROR` to stderr, alerts, and raises `RuntimeError`.
   - When `lld_merged=True` and `get_worktree_branch` returns `None`, records an explicit note naming the worktree and saying no branch was found (never skipping silently).
   - Restricts the squash-orphan note strictly to `CalledProcessError` whose stderr reports `"not fully merged"` (via `_is_squash_orphan_refusal`); all other `delete_local_branch` failures emit `ERROR` with cause, alert, and fail `run_cleanup_stage` so the orchestrator routes to HALT.
4. **#4308 (`assemblyzero/workflows/testing/nodes/cleanup.py`, `assemblyzero/workflows/testing/nodes/__init__.py`, `assemblyzero/workflows/testing/graph.py`, `assemblyzero/workflows/testing/atlas.py`, `assemblyzero/core/gate_registry.py`)**:
   - Added `stop_after_document` and wrapped `N8_document` with `_records_its_stop`, updated `N8_document`'s conditional edge map to `{"N9_cleanup": "N8_5_final_suite", "HALT": "HALT"}`.
   - Added `route_after_cleanup` and replaced N9's unconditional edge to `END` with a conditional edge routing `error_message` to `HALT` and clean runs to `END`.
   - Updated N9 `cleanup` to return `{"error_message": ...}` after logging `ERROR` on stderr so HALT saves state, recovery plan, and operator alert naming the N8/N9 cause.
   - Updated `atlas.py` successors and registered the new halt-return sites in `gate_registry.py`.

## Modified Files

- `assemblyzero/core/gate_registry.py`
- `assemblyzero/workflows/orchestrator/stages.py`
- `assemblyzero/workflows/testing/atlas.py`
- `assemblyzero/workflows/testing/graph.py`
- `assemblyzero/workflows/testing/nodes/__init__.py`
- `assemblyzero/workflows/testing/nodes/cleanup.py`
- `assemblyzero/workflows/testing/nodes/cleanup_helpers.py`
- `tests/unit/test_cleanup.py`
- `tests/unit/test_cleanup_helpers.py`
- `tests/unit/test_cleanup_helpers_loud_failure.py`
- `tests/unit/test_cleanup_loud_failure.py`
- `tests/unit/test_cleanup_stage.py`
- `tests/unit/test_orchestrator_stages.py`
- `tests/unit/test_testing_graph_halts_through_halt.py`
- `tests/unit/test_cleanup_orchestrator_batch2_4296_4308.py`
