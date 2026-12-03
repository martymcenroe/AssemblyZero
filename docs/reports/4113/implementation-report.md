# Implementation Report — Tool Helpers Loud Failure Batch

Issues: #4113, #4114, #4116, #4123, #4124, #4125, #4126, #4129

## Summary

Fixed all 23 Standard 0034 (ADR 0236) loud-failure sites across eight tool helper modules (eliminating 3 baselined `swallowed_handler` entries):

1. **`tools/test_gate/auditor.py` (#4113, 3 sites):** Raise `FileNotFoundError` with `ERROR:` and alert when an explicit `audit_file` does not exist; log `ERROR:` and alert on unclosed audit blocks; raise `ValueError` with `ERROR:` and alert on malformed table rows.
2. **`tools/test_gate/parser.py` (#4114, 2 sites):** Prefix timeout stderr with `ERROR:` and alert on `TimeoutExpired` (preserving `#4758`/`#4759` output tail and last-started test reporting) and `FileNotFoundError`.
3. **`tools/update-doc-refs.py` (#4116, 4 sites, -2 baseline):** Log `ERROR:`, alert, and re-raise in `scan_project()` and `apply_fixes()`; emit `ERROR:` on `stderr` and alert on missing project path and report-write/entry-point failures.
4. **`tools/verdict_analyzer/database.py` (#4123, 2 sites):** Enable `PRAGMA foreign_keys = ON` on connection so `DELETE FROM verdicts` cascades cleanly to `blocking_issues`; raise `RuntimeError` with `ERROR:` and alert when opening a database with a newer schema version.
5. **`tools/verdict_analyzer/parser.py` (#4124, 3 sites):** Raise `ValueError` with `ERROR:` and alert when verdict type cannot be determined, when verdict decision cannot be parsed, or when a non-empty blocking-issues section matches neither format.
6. **`tools/verdict_analyzer/patterns.py` (#4125, 1 site):** Raise `ValueError` with `ERROR:` and alert on unknown categories instead of silently defaulting to `"Implementation Notes"`.
7. **`tools/verdict_analyzer/scanner.py` (#4126, 5 sites, -1 baseline):** Raise with `ERROR:` and alert on missing registered repositories, `discover_verdicts`/`_scan_directory` `OSError`s, and `scan_repos` parse/upsert failures.
8. **`tools/wait_for_pr.py` (#4129, 3 sites):** Log `ERROR:` with return code/stderr or raw stdout and alert in `fetch()`, and log `ERROR:` on `stderr` + alert on timeout (`EXIT_TIMEOUT`) or unexpected errors in `main()`.

## Regression Tests

- Added `tests/unit/test_helpers_loud_failure_4113.py` (23 regression tests, one per ledger site, verified with `operator_alerts`).
- Updated legacy silent-failure expectations in `test_gate/test_auditor.py`, `test_gate/test_timeout_4758_4759.py`, `test_issue_104.py`, `test_verdict_analyzer_parser.py`, `test_verdict_analyzer_patterns.py`, and `test_verdict_analyzer_scanner.py`.
