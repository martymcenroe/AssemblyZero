# Implementation Report: Loud Failure for Orchestrator (`assemblyzero/workflows/orchestrator/*`)

Issues: `#4599`, `#4600`, `#4601`, `#4602`

## Scope

Brings all 54 non-compliant Standard 0034 / ADR 0236 sites across `assemblyzero/workflows/orchestrator/{config,graph,resume,stages}.py` into full loud-failure compliance, eliminating ALL 22 remaining orchestrator entries in `tests/fixtures/loud_failure_baseline.json` and clearing stale entries in `tests/fixtures/fail_open_baseline.json`:

- **#4599 (`assemblyzero/workflows/orchestrator/config.py`, 1 site):** `load_config` logs `ERROR`, alerts operator, and raises `ValueError` naming any unknown top-level override key instead of dropping it silently.
- **#4600 (`assemblyzero/workflows/orchestrator/graph.py`, 8 non-compliant sites; line 296 compliant preserved):** `_record_stage_entry` and `_record_terminal` drop `# fail-open:` tags and log `ERROR` + alert + re-raise on failure; `_run_stage_node` logs `ERROR` and alerts before raising `MissingStageRunnerError`; `_terminal_gate_key` logs `ERROR` and returns `KEY_UNKNOWN_FAILURE` (`"orchestrator.unknown_failure"`) instead of `KEY_FINALIZE` on empty `error_message`; `_write_run_record` logs `ERROR` with path + cause, alerts, and re-raises `OSError`; `orchestrate` logs `ERROR` + alerts before returning failed `OrchestrationResult` on base-branch or config validation failure, and populates a non-empty `error_summary` naming `final_stage` and `stage_results` on any non-success run with empty `error_message`.
- **#4601 (`assemblyzero/workflows/orchestrator/resume.py`, 4 sites):** `load_orchestration_state` returns `None` only when absent and logs `ERROR`, alerts, and raises on unreadable files (`OSError`), corrupt/malformed JSON (`ValueError`/`TypeError`), missing required keys (`ValueError`), or `issue_number` mismatch (`ValueError`); `acquire_orchestration_lock` logs `ERROR`, alerts, and raises `RuntimeError` on corrupt/unreadable lock files instead of deleting silently; `live_orchestrator_pid` drops its `# fail-open:` tag and logs `ERROR`, alerts, and raises `RuntimeError` so destructive callers refuse on unreadable/corrupt locks.
- **#4602 (`assemblyzero/workflows/orchestrator/stages.py`, 41 non-compliant sites; compliant lines preserved):**
  - `fetch_issue_body` and `settle_stage` drop `# fail-open:` tags and log `ERROR`, alert, and re-raise.
  - `_unresolved_test_failures` returns `None` (distinct from `0`) when green-phase measurement keys are missing/unreadable, and `run_impl_stage` fails the stage when `None`.
  - `_classify_halt_transience` logs `ERROR` naming path and cause on unreadable recovery plan JSON.
  - `_synthesize_brief_summary` logs `ERROR`, alerts, and raises `RuntimeError` on provider error or empty output; `_fetch_issue_body_to_temp_brief` fails triage on empty summary instead of raw passthrough; `run_triage_stage` fails triage with path + cause when canonical brief persistence fails.
  - `run_lld_stage` fails on any non-`APPROVED` verdict even when the human gate is disabled.
  - `_ride_spec_on_lld_pr` logs `ERROR`, alerts, and raises `RuntimeError` on missing LLD worktree, spec outside target repo, `git check-ignore` error (rc not in `(0, 1)`), copy `OSError`, `git add`, `git commit`, or `git push` failure; `run_spec_stage` verifies the return value and fails if `False`, fails if lineage dir creation fails or exhausts 100 attempts, and fails on spec resume when no prior draft-and-verdict seed exists.
  - `_record_spec_convergence_failure` logs `ERROR`, alerts, and re-raises.
  - `run_visual_stage` drops the withdrawn `# fail-open:` tag and logs `ERROR`.
  - `_classify_leftover_branch`, `_recoverable_attempt_branch` (dropping `# fail-open:`), and `_best_measured_attempt` distinguish git "missing / not-ancestor" (exit 1) from git errors and raise loudly on git failures or unparseable rev-list counts.
  - `run_impl_stage` fails loudly when base branch cannot be resolved, when impl resume finds no resumable preserved attempt, or when a leftover branch blocks resuming a preserved attempt.
  - `_reconcile_stale_remote_branch` distinguishes missing remote ref from fetch errors and raises loudly on fetch, `rev-parse`, preserve-push, or delete-push failures.
  - `_delete_landed_working_copies` and `_remove_orchestrator_worktrees` (`_remove_with_retry`, `get_worktree_branch`, `delete_local_branch`, LLD and impl worktree removal) log `ERROR`, alert, and raise loudly; `run_cleanup_stage` fails cleanup unless LLD landing (`lld_pr_url`) is confirmed.
  - Outer `except Exception` handlers in `run_lld_stage`, `run_spec_stage`, `run_impl_stage`, and `run_pr_stage` log `ERROR` via `logger.exception` + stderr and call `alert_operator` before returning their registered failed `StageResult`.

## Verification Artifacts

- `tests/unit/test_orchestrator_loud_failure_4599.py`
- Updated legacy fail-open tests across orchestrator unit test suites.
