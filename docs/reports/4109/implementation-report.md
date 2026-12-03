# Implementation Report — Issue #4109 (`tools/speedrun_roll.py`)

## Summary

Applied Standard 0034 (ADR 0236) loud-failure handling across all live non-compliant sweep sites in `tools/speedrun_roll.py` (80 live non-compliant rows in `docs/audits/0908-loud-failure-sweep-ledger.md`; 2 rows already compliant at `:1149` and `:2173`; 3 rows already addressed in prior PRs `#4264`, `#3585`, `#4257`) and cleared all 17 remaining `tools/speedrun_roll.py` baseline entries (`swallowed_handler` + `fail_open_tag`) from `tests/fixtures/loud_failure_baseline.json`.

## Key Changes

- **Alerting & error emission (`tools/speedrun_roll.py`):**
  - Added module-level `alert_operator(*args, **kwargs)` dispatching through `assemblyzero.core.alert`, plus `_emit_error()` logging at `ERROR` and writing `ERROR:` lines to `stderr`.
  - Removed silent `ImportError` suppression for `assemblyzero.core.no_console` and `assemblyzero.core.utf8_console`.
  - Updated `EventLog.write` to mirror failure-prefixed records to `stderr` at `ERROR` level, and updated `Heartbeat._beat` / `Heartbeat.__exit__` to log `ERROR`, alert, stop any active child process, and raise `RuntimeError` when heartbeat writes fail.
- **Base, git, resume, and binding-doc sync checks:**
  - Enforced `returncode` checks and loud `RuntimeError` / `ValueError` propagation in `next_attempt_name`, `resolve_attempt_branch` (with alert), `find_checkpoint`, `_lld_landed_on_base`, `_open_lld_pr_exists`, `_preserved_inventory`, `check_assemblyzero_tree`, and `restore_repo`.
  - Removed withdrawn `# fail-open:` tags and replaced silent fallbacks with loud error + alert + stop/raise in `settlement_inputs`, `settled_artifact_names`, `_profile_label`, `persisted_profile_name`, `resume_plan`, `run_still_writing`, and `_dispose_after_kill`.
  - Hardened `sync_binding_docs_to_arc` to check `git fetch`, `git rev-parse`, both `git merge --abort` calls, and `git worktree remove`.
- **Detach, stop, kill, follow, prereqs, verdict, archive, and CLI entry:**
  - Enforced `USERNAME` presence in `current_user`, checked `tasklist` returncode in `is_live_python`, reported real `schtasks /End` failures with `stderr` in `_end_task_for`, alerted and returned non-zero on `taskkill` / `tree_kill` / log-stamp / post-kill disposal failures, and treated unreadable `Last Result` (`None`) in `follow_roll` as failure (`exit 1`) rather than coercing to `0`.
  - Distinguished `resolve_attempt_branch` failure from absent arc in `check_already_completed`, logged/alerted on unreadable `prereqs.json` and offline `gh` queries, alerted and returned `False` from `print_verdict` / `_render_verdict` on verdict/archive skip/mismatch/failure, stopped `main()` with exit `91` on sweep/janitor/sync/resume-plan errors, forced non-zero exit when `RESTORE` or archiving fails, and wrapped CLI invocation in `_cli_entry()` to alert on unhandled exceptions while preserving exception propagation out of `main()`.
- **Tests:**
  - Added `tests/unit/test_speedrun_roll_loud_failure_4109.py`.
  - Aligned legacy fail-open tests and fake-repo fixtures to Standard 0034 contracts.
