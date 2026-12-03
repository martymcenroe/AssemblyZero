# Implementation Report — Hooks, Usage & Worker Tools Loud Failure Batch

Issues: #4022, #4023, #4024, #4025, #4026, #4028, #4030, #4031

## Summary

Fixed all 39 Standard 0034 (ADR 0236) loud-failure sites across eight operations/usage tools (eliminating 3 baselined `swallowed_handler` entries):

1. **`tools/batch_cleanup_quality_hooks.py` (#4022, 5 sites, -1 baseline):** Validate `.claude/settings.json` before deleting hook files and raise on malformed JSON; enforce `check=True` on `git pull --ff-only`; emit `stderr` `ERROR:` and alert on missing default branch, per-repo failures (noting partial state), and summary errors.
2. **`tools/batch_cleanup_security_hooks.py` (#4023, 7 sites, -1 baseline):** Fail loudly when `gh repo list` hits the 200-repo truncation limit; validate `settings.json` before hook deletion; count uncloned repos as `ERROR`; enforce `check=True` on pull; act on `clean_settings_json` returning `False`; emit `stderr` `ERROR:`, alert, and stop the batch on per-repo errors.
3. **`tools/batch_deploy_hooks.py` (#4024, 6 sites, -1 baseline):** Raise on malformed `settings.json` in `repo_has_hooks()` and `deploy_to_repo()` (never overwriting existing settings); raise when neither `main` nor `master` exists; enforce `check=True` on pull; emit `stderr` `ERROR:` and alert on per-repo failures and summary errors.
4. **`tools/campaign_timing_dashboard.py` (#4025, 4 sites):** Raise with `stderr` `ERROR:` and alert when `gh issue view` fails, ledger JSON is unparseable, or `git remote get-url origin` fails / is not GitHub; emit `stderr` `ERROR:` and alert when no parseable runs exist.
5. **`tools/cerberus_worker_key.py` (#4026, 4 sites):** Emit `stderr` `ERROR:` and alert on `wrangler secret put` failure, missing `npx`, `wrangler secret list` non-zero exit, and unhandled entry-point exceptions (never logging key material).
6. **`tools/check_requirements_form.py` (#4028, 2 sites):** Alert on `PrecheckError` and wrap `main()` in an entry-point handler that logs `ERROR:` to `stderr`, alerts, and exits `2`.
7. **`tools/claude_spend_lock.py` (#4030, 6 sites):** Exit non-zero with `stderr` `ERROR:` and alert when settings are unreadable under `--status`; stop at the first failing home in multi-home runs; emit `stderr` `ERROR:` and alert on unusable JSON, replace failure, read-back mismatch, and half-applied lock-file failures.
8. **`tools/claude_usage_compute.py` (#4031, 5 sites):** Raise with `stderr` `ERROR:` and alert on unparseable timestamps, missing projects root, corrupt JSONL lines, and session file `OSError`s; wrap `main()` in an alerting entry-point handler.

## Regression Tests

- Added `tests/unit/test_hooks_usage_loud_failure_4022.py` (39 regression tests, one per ledger site, verified with `operator_alerts`).
- Updated legacy silent-failure expectations in `tests/unit/test_claude_usage_compute.py`.
