# Implementation Report: Standard 0034 Loud-Failure Sweep — Fleet Operations Tools Batch

**Issues:** #4051, #4053, #4054, #4055, #4056, #4057, #4073, #4077  
**Parent:** #4017 (Standard 0034 loud-failure remediation)  
**Scope:** 8 fleet operations tools (62 non-compliant sweep sites)

## Summary of Changes

1. **`tools/fix_gemini_ack.py` (#4051 — 8 sites):**
   - `_gh_token`: catches subprocess/OS errors, emits stderr `ERROR:`, alerts the operator, and re-raises.
   - `_wait_mergeable`: logs stderr `ERROR:` and alerts on poll failure; raises `TimeoutError` with stderr `ERROR:` and operator alert on timeout rather than returning the last state silently.
   - `fix_repo`: raises `RuntimeError` when a PR stalls in a non-mergeable state (`dirty`) so it is counted as a failure.
   - `main` & `_cli_entry`: emit stderr `ERROR:` and call `alert.alert_operator` on per-repo errors, non-zero failure summaries, and unhandled exceptions.

2. **`tools/fleet_delete_pr_sentinel.py` (#4053 — 8 sites):**
   - `process_repo`: prefixes non-mergeable and merge-failure outcomes with `ERROR`, prints to stderr, and calls `alert.alert_operator`.
   - `main` & `_cli_entry`: catch code-search discovery errors (stderr `ERROR:`, alert, exit 1), emit stderr `ERROR:` on invalid arguments and safety-cap refusals (with alert), print stderr `ERROR:` + alert on per-repo HTTP/unexpected errors (with traceback), and exit 1 with an operator alert whenever `errors > 0`.
   - Updated legacy exit-code assertions in `tests/unit/tools/test_fleet_delete_pr_sentinel.py` (`test_per_repo_error_continues_queue`, `test_summary_line_counts_outcomes`) from `0` to `1` to enforce the new non-zero error contract.

3. **`tools/fleet_remove_claude_key.py` (#4054 — 7 sites):**
   - `wait_for_mergeable`: prints stderr `ERROR:` and alerts the operator on timeout before returning `timeout:<state>`.
   - `process_repo`: treats missing named repositories (`404`) as `ERROR:` with stderr + operator alert (exits 1), raises `KeyError` + alerts when `default_branch` is missing instead of defaulting to `main`, and logs stderr `ERROR:` + alerts when `merged=false`.
   - `main` & `_cli_entry`: alert on empty `--repos` (exit 2), log stderr `ERROR:` + alert on mid-cycle `GhError`/`KeyError`/`JSONDecodeError`, and wrap unhandled exceptions (such as `subprocess.TimeoutExpired`) with stderr `ERROR:` + operator alert + exit 1.

4. **`tools/fleet_set_delete_branch_on_merge.py` (#4055 — 7 sites):**
   - `process_repo`: emits stderr `ERROR:` and alerts the operator on GET errors, 404 (`not_found`), 403 (`permission_denied`), and PATCH errors.
   - `main` & `_cli_entry`: emit stderr `ERROR:` and alert on `/user` auth preflight failure (exit 1), repo discovery failure (exit 2), and unexpected per-repo exceptions; count `not_found` alongside `error`/`permission_denied` for exit 3; wrap unhandled exceptions in `_cli_entry`.

5. **`tools/fleet_set_permission_mode.py` (#4056 — 10 sites):**
   - `discover_repos`: paginates all search pages and raises `RuntimeError` with an operator alert if `incomplete_results` is true.
   - `already_set`: raises `JSONDecodeError` with an operator alert on malformed JSON instead of returning `False`.
   - `process_repo`: counts malformed JSON, non-mergeable PRs, and merge failures as `ERROR` with stderr output and operator alerts.
   - `main` & `_cli_entry`: emit stderr `ERROR:` + alert on safety-cap refusal, per-repo HTTP/unexpected exceptions, non-zero error summaries (exit 1), and unhandled exceptions.

6. **`tools/generate_dependabot_yml.py` (#4057 — 8 sites):**
   - `list_fleet_repos`: logs stderr `ERROR:` and alerts before exiting on `gh repo list` failure; raises `RuntimeError` + alerts on empty stdout.
   - `process_repo`: logs stderr `ERROR:` and alerts when a PR never becomes mergeable or merge fails.
   - `main` & `_cli_entry`: log stderr `ERROR:` + alert and exit 2 when targets exceed `MAX_REPOS_PER_RUN` (deferred work), on per-repo `RequestException`, and on non-zero error summaries; wrap unhandled non-request exceptions in `_cli_entry`.

7. **`tools/land_staged_workflow.py` (#4073 — 7 sites):**
   - `read_staged`: alerts the operator before exiting when the staged file is absent on `main`.
   - `ensure_branch`: when a branch already exists (`422`), checks `compare/{sha}...{branch}`, reusing only `identical`/`ahead` branches and raising `RuntimeError` + alerting on stale/diverged branches.
   - `main` & `workflow_name`: parses `workflow_name` before creating any branch or PR, alerting on missing top-level `name:`.
   - `report_wait` & `main`: alert on `no_run`, red workflow conclusions (without `--merge-on-red`), and non-mergeable PRs.
   - `delete_branch`: treats only HTTP `204` and `404` as success; logs stderr `ERROR:`, alerts, and raises on `422` or other errors.
   - `_cli_entry`: wraps unhandled exceptions with stderr `ERROR:` + operator alert + exit 1.

8. **`tools/merge_sentinel_permissions_prs.py` (#4077 — 7 sites):**
   - `find_open_prs`: alerts and raises `RuntimeError` (causing `main` to exit 1) on non-zero `gh search prs` exit, invalid JSON, or `len(prs) >= SEARCH_LIMIT` (100).
   - `_extract_pr_target`: validates `repository.nameWithOwner` and positive integer `number`, alerting and raising `ValueError` on malformed records.
   - `merge_pr` & `main`: emit stderr `ERROR:` and alert on `enforce_admins` disable failure, merge failure, and `enforce_admins` restore failure, stopping the batch immediately if protection is not restored; wrap unhandled exceptions in `_cli_entry`.

## Regression Coverage

- Added 62 dedicated loud-failure regression tests in `tests/unit/test_fleet_ops_loud_failure_4051.py` (one per remediated site across all 8 issues).
