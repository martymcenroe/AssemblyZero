# Implementation Report: Issue #4779

## Summary

Updated `tools/dependabot_review.py` to locate target repository checkouts across every configured Projects root (`assemblyzero.core.projects_root`, `#4773`), refuse repositories duplicated across two roots as a counted error, keep missing checkouts counted, and surface Windows git `safe.directory` / `dubious ownership` refusals as counted, actionable errors without falling back to any other copy.

## Changes

- **`tools/dependabot_review.py`:**
  - Imported `assemblyzero.core.projects_root` and added `_search_roots()` and updated `resolve_target_repo_dir()` to search every configured Projects root (falling back to `[default_parent.parent]` when no `paths.projects_roots_file` pointer is configured), require every root to exist (`TargetRootsConfigError`), and refuse names held under multiple roots (`DuplicateTargetRepoError`) naming every copy.
  - Added `GitAccessRefusedError`, `is_git_access_refusal()`, and `diagnose_git_refusal()`, wired into `check_for_orphan_worktrees()`, `create_audit_worktree()`, and `process_repo()` so a git ownership/access refusal (such as Windows git refusing a `\\wsl.localhost` checkout) records `{repo}#git-access-refused` with the cause and `git config --global --add safe.directory` remediation, never falling back to another copy.
  - Updated `process_repo()` to catch `DuplicateTargetRepoError` (`#duplicate-clone`), `TargetRootsConfigError` (`#roots-config-error`), and `GitAccessRefusedError` (`#git-access-refused`), and to report every searched path on `#missing-clone`.
- **`tests/unit/test_dependabot_review.py`:**
  - Added `temporary_projects_roots` autouse fixture so existing unit tests do not read the host machine's `~/.assemblyzero/config.json`.
- **`tests/unit/test_dependabot_multi_root_4779.py` (new):**
  - Added regression tests covering T1 (R1), T2 (R2), and T3 (R3).

## Follow-Up

- T4 (observing the first nightly run from an updated scheduled checkout across moved ext4 repositories) is tracked in follow-up issue #4843.
