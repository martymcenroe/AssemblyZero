# Test Report — Issues 3200, 3201, 3202, 3203, 3204

## Verification Commands and Results

1. **The new tests against the unchanged tool (red)**
   - The new test file was written first and run in the worktree while `tools/modernize_dependencies.py` was still origin/main `07655bf3`:
     `poetry run pytest tests/unit/tools/test_modernize_dependencies_safety_3200.py -q -p no:cacheprovider`
   - Result: `14 failed, 1 passed`. The bare-run test failed because a bare run called `poetry add ruff@latest --no-interaction` (3200). The other thirteen failures are argparse rejecting `--apply`, `--issue` and `--branch`, which main does not have (exit 2, `unrecognized arguments`); the rollback-timeout test would also stop at the missing `ROLLBACK_INSTALL_TIMEOUT_SECONDS`. The one pass is `test_dry_run_flag_names_the_default`: `--dry-run` was already a non-mutating mode on main, and the test pins that it stays one.

2. **The new tests after the change (green)**
   - Same command.
   - Result: `15 passed`.

   What each requirement's tests assert, all with real git and real files:
   - 3200: a bare run makes exactly one `poetry` call, `show --outdated --top-level`; HEAD and `pyproject.toml` are unchanged; the report's status is `dry_run`. `--apply` updates, commits once and leaves a clean tree. `--apply --dry-run` exits 2 with argparse's `not allowed with argument`.
   - 3201: `--apply` without `--issue` exits 2 before any `poetry` call; with `--issue 77` the commit subject, read back with `git log -1 --format=%s`, is `deps: update ruff 0.9.9 -> 0.11.0` followed by the closing keyword and issue 77 in parentheses.
   - 3202: `--apply` without `--branch` exits 2; on `main`, on a branch other than the one named, on a detached HEAD and on a dirty tree (an untracked file and a modified `pyproject.toml`, both named) it exits 1 with no `poetry` call and HEAD unchanged.
   - 3203: with the stand-in's tests failing and its `install` sleeping 30 seconds against a 1-second limit, the run exits 1, the report exists and names `ruff` as `rollback_failed` with `timed out after 1s`, `pyproject.toml` is restored, and the alert names `restore_lockfiles`. With `install` exiting 1, the report carries the install's stderr.
   - 3204: with `.git/index.lock` held, the run exits 1 and the report records `stage_failed` with git's `index.lock` message. With a pre-commit hook that refuses, HEAD does not move, the summary has `uncommitted: 1`, `updated: 0`, `failed: 0`, the entry is `commit_failed` with the hook's stderr, stdout has no `OK: ruff` and reads `1 uncommitted`, and the run exits 1.

3. **Targeted tests for every touched file, plus the three audit tests**
   - Command:
     `poetry run pytest tests/unit/tools/test_modernize_dependencies.py tests/unit/tools/test_modernize_dependencies_safety_3200.py tests/unit/test_ops_tools_loud_failure_4046.py tests/unit/test_fail_open_audit.py tests/unit/test_gate_registry.py tests/unit/test_audit_gate_hygiene_4248.py -q -p no:cacheprovider`
   - Before the existing tests were updated, the first two existing files gave `9 failed, 12 passed` for the modernize tests: each called the loop without `apply`, or passed the removed `dry_run`, or expected `commit_update` to return a bare bool.
   - Result after the update: `170 passed, 1 warning`. The audit tests scan `tools/`, so they cover this change.

4. **Linter**
   - Command: `poetry run ruff check` on `tools/modernize_dependencies.py`, `tests/unit/tools/test_modernize_dependencies.py` and `tests/unit/test_ops_tools_loud_failure_4046.py` on origin/main, and on those three plus the new test file on this branch.
   - Result: one finding on each side, the same one: `DTZ005` on the `datetime.now()` call in `_save_report`, unchanged by this batch (line 374 on main, 562 here). The new test file has none. The change adds no finding.

5. **Full unit suite**
   - Command: `PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q`, run once in the worktree after the last code and report edit.
   - Result: given in the pull request body, which is written after the run.
