# Implementation Report: Loud Failure for 9 Fleet & Utility Tools (#4050, #4085, #4088, #4091, #4094, #4095, #4099, #4101, #4127)

## Summary

Fixed 38 Standard 0034 (ADR 0236) loud-failure sweep-ledger sites across 9 fleet and utility tools in `tools/`, removing the baselined `swallowed_handler` in `tools/run_janitor_workflow.py` (`-1` baseline).

## Issues and Sites Resolved

1. **#4050 — `tools/fix_branch_protections.py` (6 sites):**
   - `:100` `get_default_branch` alerts and raises `RuntimeError` with `gh` stderr instead of defaulting to `"main"`.
   - `:120`, `:147` `verify_branch_protection` logs `ERROR:` to stderr and alerts operator on read or JSON parse failures.
   - `:331`, `:355` Protection PUT and wiki PATCH failures emit `ERROR:` to stderr and call `alert_operator`.
   - `:378` Wrapped batch execution in an exception handler that writes any partial report, logs `ERROR:`, alerts operator, and exits 1.
2. **#4085 — `tools/pat_smoke_test.py` (2 sites):**
   - `:86` Non-JSON `GET /user` body reported as its own parse failure with stderr `ERROR:`, operator alert, and exit 1.
   - `:95` Failed smoke test emits `ERROR:` to stderr and calls `alert_operator`; added `_cli_entry()`.
3. **#4088 — `tools/prove_idle_timeout.py` (2 sites):**
   - `:131` Failed proof half emits `ERROR:` to stderr and calls `alert_operator`.
   - `:135` Added `_cli_entry()` handler catching spawn/transport exceptions, emitting `ERROR:`, alerting operator, and exiting 1.
4. **#4091 — `tools/remediate_fleet_branch_protection.py` (6 sites):**
   - `:95`, `:97` `get_default_branch` alerts and raises `RuntimeError` with cause/status instead of returning `None`.
   - `:109`, `:113` `get_current_protection` alerts and raises `RuntimeError` on network/non-404 errors (only HTTP 404 returns `None`).
   - `:179` `apply_protection` emits `ERROR:` to stderr and alerts operator on PUT failure.
   - `:254` `main()` failure summary emits `ERROR:` to stderr and calls `alert_operator`; added `_cli_entry()`.
5. **#4094 — `tools/repo_drift_check.py` (4 sites):**
   - `:183` `detect_default_branch` alerts and raises `RuntimeError` when no default branch resolves (recorded as `branch_error` in `check_repo_drift`).
   - `:216` Empty `git rev-list` stdout alerts and raises `ValueError` instead of defaulting to `0`.
   - `:299` Missing handoff file calls `alert_operator` alongside `ERROR:` and exit 1.
   - `:316` Uncheckable-repos stderr block carries `ERROR:` prefix and calls `alert_operator`; added `_cli_entry()`.
6. **#4095 — `tools/require_status_check.py` (3 sites):**
   - `:134`, `:138`, `:181` Preserved operator verdict lines on stdout while emitting `ERROR:` to stderr and calling `alert_operator` on API errors and refusals; added `_cli_entry()`.
7. **#4099 — `tools/run_janitor_workflow.py` (4 sites, -1 baseline):**
   - `:85` `build_initial_state` checks `git rev-parse` return code, alerting and raising `RuntimeError` on failure.
   - `:157` Non-git directory always writes `ERROR:` to stderr and calls `alert_operator` even under `--silent`.
   - `:169` Missing `exit_code` in final graph state alerts and raises `KeyError`.
   - `:170` Graph exception handler always writes `ERROR:` with exception type to stderr and calls `alert_operator` directly inside `except Exception` (clears baselined `swallowed_handler`).
8. **#4101 — `tools/run_scout_workflow.py` (7 sites):**
   - `:149`, `:182`, `:188`, `:196`, `:200`, `:206`, `:211` Checked errors across internal-file load and all five scout nodes, distinguished search failures from clean empty searches, refused empty `gap_analysis`, emitted `ERROR:` to stderr, called `alert_operator`, and exited 1; added `_cli_entry()`.
9. **#4127 — `tools/verify_gpg_agent_ttl.py` (4 sites):**
   - `:35` `die()` prefixes `ERROR:` and calls `alert_operator` before exiting 2.
   - `:59`, `:94` Wrapped `gpgconf --list-dirs` and `--list-options` subprocess calls to route failures through `die()` with stderr and exit 2.
   - `:156` Non-compliant TTL emits `ERROR:` to stderr and calls `alert_operator`; added `_cli_entry()`.

## Regression Suite

Added `tests/unit/test_utility_tools_loud_failure_4085.py` with 38 tests (one per sweep site).
