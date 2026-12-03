# Implementation Report: Standard 0034 Loud Failure for `tools/speedrun_reset.py` (#4108)

## Summary

Fixed all 32 Standard 0034 (ADR 0236) non-compliant sweep sites in `tools/speedrun_reset.py` (including documenting the two remote-branch preservation sites already remediated by #4215).

## Sites Resolved

- **PR cleanup (`close_open_prs` — `:113`, `:117`, `:127`):** `gh pr list` failure, invalid JSON, and `gh pr close` failure now write `ERROR:` to stderr, call `alert_operator`, and raise `RuntimeError` instead of warning and continuing.
- **Worktree handling (`worktree_is_dirty`, `_remove_worktree_at`, `_forget_worktree` — `:140`, `:208`, `:226`):** `git status` failure logs `ERROR:` to stderr and alerts while keeping the safety-first `True` return; unregistered worktree rename failure emits stderr `ERROR:`, alerts, and raises `RuntimeError`; `_forget_worktree` checks returncode and alerts on errors other than "is not a working tree".
- **Branch handling (`current_branch`, `dispose_pipeline_branches`, `_default_base_ref`, `delete_remote_branches` — `:233`, `:262`, `:343`, `:408`, `:450`, `:462`, `:485`):** `current_branch`, `dispose_pipeline_branches`, and `_default_base_ref` log stderr `ERROR:`, alert, and raise `RuntimeError` on git failures rather than falling back to `""` or `"HEAD"` (and empty candidate lists return early without requiring `origin/HEAD`); `delete_remote_branches` preserves and alerts via `_refuse()` (#4215).
- **Lineage & checkpoint preservation (`archive_lineage_dirs`, `pin_checkpoint`, `_is_git_tracked` — `:532`, `:537`, `:563`, `:571`, `:585`):** Replaced `assert target.is_dir()` with an explicit `if not target.is_dir(): raise OSError(...)`; archive failures, real `git log` errors (distinguished from absent refs), `git update-ref` failures, and `git ls-files` errors (rc != 0 and != 1) all emit stderr `ERROR:`, alert, and raise `RuntimeError`.
- **Artifact relocation & issue reopen (`relocate_lld_artifacts`, `reopen_issue` — `:650`, `:656`, `:668`, `:672`, `:683`):** Relocation failures and `gh issue view`/`reopen`/JSON errors emit stderr `ERROR:`, alert, and raise `RuntimeError`; empty `drafts/` removal errors log `ERROR:` and alert.
- **CLI entry & verification (`all_logged_issues`, `main`, `_cli_entry` — `:761`, `:772`, `:795`, `:801`, `:823`, `:839`, `:844`, `:849`, `:859`):** Missing or corrupt `run-log.jsonl` raises `FileNotFoundError`/`ValueError` with line number and alert; missing repo, unreadable remote, live orchestrator, verification errors (exit 2), and remaining debris (exit 1) emit stderr `ERROR:` and alert; unreadable verification branch raises instead of defaulting to `"HEAD"`; `_cli_entry()` catches unhandled exceptions, alerts, and exits 1.
- **Legacy test & fixture alignment:** Added bare `origin` remote with `origin/HEAD -> main` in local git fixtures (`tests/unit/test_restore_branch_disposition.py`, `tests/unit/test_speedrun_launch_gates.py`, `tests/unit/test_kill_disposes_the_attempt_branch.py`), initialized git in `tests/unit/test_stage_finality_launcher.py`'s `repo` fixture so `git ls-files` runs in a real repository, and updated `tests/unit/test_speedrun_reset.py::TestCurrentBranch` from asserting silent `""` fallback to asserting `RuntimeError` + alert.

## Regression Suite

Added `tests/unit/test_speedrun_reset_loud_failure_4108.py` covering all 32 sweep sites.
