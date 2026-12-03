# Implementation Report: Standard 0034 Loud-Failure Sweep — Medium Tools Batch

**Issues:** #4029, #4037, #4084, #4090, #4105, #4106, #4640  
**Parent:** #4017 (Standard 0034 loud-failure remediation)  
**Scope:** 7 medium-sized CLI and helper tools (65 non-compliant sweep sites)

## Summary of Changes

1. **`tools/claude-usage-scraper.py` (#4029 — 10 sites, -3 baseline):**
   - `_require_winpty`: writes stderr `ERROR:` and alerts the operator alongside the existing JSON stdout error before exiting 1.
   - `PtyReader._reader_thread` & `scrape_usage`: records non-EOF PTY read exceptions on `self.read_error` with stderr `ERROR:` + alert and surfaces them in `scrape_usage`; requires all three usage fields (`session`, `weekly_all`, `weekly_sonnet`) instead of reporting partial parses as success; emits stderr `ERROR:` (with exception type) and alerts on process death, parse failure, missing `claude`, generic exceptions, `/exit` cleanup failure, and `terminate()` failure.
   - `main`: emits stderr `ERROR:` and alerts the operator whenever scraping fails before exiting 1.

2. **`tools/dependabot_morning_status.py` (#4037 — 10 sites):**
   - `check_log_tail`, `check_open_prs`, `check_review_count`, `check_closed_today`: return explicit success booleans, emit stderr `ERROR:` + operator alerts on missing/empty logs, non-zero nightly exit, wrapper errors, and `gh` failures, and raise `RuntimeError` + alert on empty `gh` stdout instead of defaulting to `"[]"` or `"?"`.
   - `main` & `_cli_entry`: track section failures, emit stderr `ERROR:` + alert, and exit 1 when any section fails or an unhandled exception occurs.

3. **`tools/orchestrate.py` (#4084 — 8 sites):**
   - `main`: emits stderr `ERROR:` + operator alerts on missing merge driver (exit 2), invalid model profile (exit 2), exhausted provider capacity (exit 2), `ConcurrentOrchestrationError` (exit 2), `ValueError` (exit 1), and unhandled exceptions (exit 1); writes failed-stage banners and error summaries to stderr in addition to stdout.
   - Note: site `:360` (legacy unverified-requirements banner) was previously removed in `#4264`.

4. **`tools/readonly_attribute_audit.py` (#4090 — 9 sites):**
   - `is_readonly`, `child_dirs`, `newest_marked_and_oldest_unmarked`: emit stderr `ERROR:`, alert the operator, and raise on `OSError` / missing Windows `st_file_attributes` rather than returning `None`/`[]` or silently skipping entries.
   - `main` & `_cli_entry`: alert on invalid root / non-Windows exit 2, raise + alert on file-listing or staging-directory `mtime` errors, emit stderr `ERROR:` + alert when marking is spreading (exit 1), and wrap unhandled exceptions.
   - Updated legacy missing-path test in `tests/unit/test_readonly_attribute_audit.py`.

5. **`tools/speedrun_clean_check.py` (#4105 — 11 sites):**
   - `_gh_repo_with_error` & `find_open_pr_debris`: carry `git remote get-url origin` stderr into the `ERROR:` finding.
   - `find_remote_branch_debris`: reports malformed `git ls-remote` lines as `ERROR:` findings instead of skipping them.
   - `resolve_base_ref` & `find_committed_artifact_debris`: check `git fetch origin` exit codes when `origin` is requested or configured, separate absent-ref (`rc == 1`) from git errors (`rc != 0, 1`) in `git rev-parse --verify`, and report fetch/rev-parse failures as `ERROR:` findings with stderr + alert.
   - `main` & `_cli_entry`: refuse with stderr `ERROR:` + alert (exit 2) when `origin` exists and divergence against `origin/HEAD` cannot be measured without `--base-branch`, as well as on non-repo, detached HEAD, undeclared divergent base, check errors, and unhandled exceptions.

6. **`tools/speedrun_new_attempt.py` (#4106 — 7 sites):**
   - `current_branch`, `remote_branch_exists`, `local_branch_exists`: emit stderr `ERROR:`, alert, and raise `RuntimeError` on git command failures (preserving detached HEAD and `rc == 1` absent-branch checks).
   - `check_preconditions`: checks `git worktree list` return code and reports failures as precondition problems with stderr + alert.
   - `main` & `_cli_entry`: emit stderr `ERROR:` and alert on precondition refusal (exit 1), mid-change git step failure (exit 2), postcondition failure (exit 2), and unhandled exceptions (exit 2).

7. **`tools/_pat_session.py` (#4640 — 10 sites):**
   - Emits operator alerts (naming only the secret's display label and path, never secret material) before raising `FileNotFoundError`, `PinentryUnavailable`, or `RuntimeError` across `classic_pat_session`, `cerberus_pem_session`, `pr_sentinel_app_session`, `gpg_secret_session`, `_stop_if_no_prompt`, and `_ask_passphrase`.

## Regression Coverage

- Added `tests/unit/test_medium_tools_loud_failure_4029.py` covering all 65 sweep sites across the 7 issues.
