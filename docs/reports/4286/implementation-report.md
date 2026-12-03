# Implementation Report: Speedrun Report, Worktree Sweep & Test Isolation (Issues #4286, #4287, #4288, #4289)

## Summary

Fixed four defects across speedrun reporting, worktree preservation alerting, and unit-test home-state isolation:

1. **#4286 (`assemblyzero/speedrun/factory_report.py`):**
   - Updated `read_halt_bundles` so that when `since is not None`, a halt bundle with a missing, empty, or `None` `halted_at` stamp alerts via `_alert` naming the bundle path and raises `ValueError` instead of skipping the window check and being silently counted. Behavior with `since=None` is unchanged.

2. **#4287 (`assemblyzero/speedrun/worktrees.py`):**
   - Routed failed `git checkout -b` and failed `git commit` (when output does not contain `"nothing to commit"`) in `_preserve_dirty` through `_sweep_failed`, alerting the operator with the worktree, command, exit code, stderr/output, and consequence while keeping the worktree and letting the sweep continue. `"nothing to commit"` continues without alerting.

3. **#4288 (`assemblyzero/speedrun/factory_report.py`, `tests/home_state_guard.py`, `tests/conftest.py`):**
   - Updated `build_report` to accept an optional `workflow_state_dir` parameter defaulting to `assemblyzero.core.state_persistence.STATE_DIR` (already redirected to each test's `tmp_path` by `home_state_guard.redirect`) instead of hardcoding `Path.home() / ".assemblyzero" / "workflow_state"`.
   - Added a `sys.addaudithook`-backed unit-test read guard in `tests/home_state_guard.py` (wired into `tests/conftest.py`) that refuses and records any unit-test `open`, `os.scandir`, or `os.listdir` against the real `~/.assemblyzero/workflow_state`.

4. **#4289 (`tests/unit/test_circular_imports.py`):**
   - Isolated `TestHooksTelemetryCrossImport::test_cascade_action_calls_telemetry_at_runtime` by pointing the child process's `HOME` and `USERPROFILE` at `tmp_path / "home"` and installing an alert stand-in that refuses real SES/toast transport and records alerts to a temp file, verifying the real `~/.claude/assemblyzero/cascade-events.jsonl` is untouched.
   - Added `test_cascade_action_child_alerts_hit_stand_in_not_real_sender` verifying that a telemetry write failure in the child delivers its alert to the stand-in without reaching the real alert sender.
