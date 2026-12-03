# Implementation Report: Loud Failure for Protection Audit & Governance Suite (#4058, #4115)

## Summary

Fixed 49 live Standard 0034 (ADR 0236) loud-failure sweep sites across `tools/github_protection_audit.py` (19 sites) and `tools/test_governance_system.py` (30 live sites; 2 additional rows belonged to T09, retired by #4719).

## Issues and Sites Resolved

1. **#4058 — `tools/github_protection_audit.py` (19 sites):**
   - `:95`, `:162` `gh_api` / `gh_api_silent` timeout and `FileNotFoundError` emit stderr `ERROR:`.
   - `:112` Malformed/unparseable HTTP status line in `gh_api` emits stderr `ERROR:`, alerts operator, and raises `ValueError` with the raw line instead of inferring status.
   - `:142`, `:176` Unclassified `gh` failures (status 999) emit stderr `ERROR:` and `classify_verdict` classifies `0`/`999`/unknown/5xx as `"ERROR"` rather than `"INFORMATIONAL"`.
   - `:204` `detect_token_type` emits stderr `ERROR:` and alerts operator on `gh auth token` failure/timeout/missing binary.
   - `:236` `list_repos` emits stderr `ERROR:`, alerts operator, and raises `RuntimeError` instead of silently returning `[]`.
   - `:515` Wiki `git ls-remote` errors in `run_probes` record an `"ERROR"` `ProbeResult` and log stderr `ERROR:`.
   - `:768`, `:776`, `:782`, `:802`, `:808` Signatures API, branch protection, rulesets API, wiki `git ls-remote`, and repo API failures in `run_audit` emit stderr `ERROR:` and record `"ERROR"` checks instead of `WARN`/`PASS`.
   - `:903`, `:920`, `:945`, `:970`, `:993` Unreadable local/global hook files in `run_hook_verification` emit stderr `ERROR:` and record `"ERROR"` `HookCheck` entries instead of passing silently.
   - `:1402` `main()` counts `FAIL`, `ERROR`, and `VULNERABLE` results across probes, audits, and hooks, emits stderr `ERROR:`, calls `alert_operator`, and exits 1; added `_cli_entry()`.
2. **#4115 — `tools/test_governance_system.py` (30 live sites; 2 T09 sites retired by #4719):**
   - `:102`, `:104` `run_gh` timeout / `FileNotFoundError` emit stderr `ERROR:`, alert operator, and raise `RuntimeError`.
   - `:117`, `:118` `run_curl` checks returncode, output format, and timeout/missing binary, emitting stderr `ERROR:`, alerting, and raising `RuntimeError`.
   - `:132` `get_all_repos` emits stderr `ERROR:`, alerts, and raises `RuntimeError` on `gh` or JSON failure.
   - `:151`, `:159`, `:165` `create_test_issue` and `close_test_issue` emit stderr `ERROR:` and alert operator on failures.
   - `:176`, `:191`, `:210` `create_test_branch` emits stderr `ERROR:` and alerts on SHA/branch/file failures, deleting the temporary branch if the file PUT fails.
   - `:231`, `:236` `create_test_pr` emits stderr `ERROR:` and alerts on PR creation or number parsing failures.
   - `:248`, `:263`, `:285`, `:294` `wait_for_checks` raises `RuntimeError`/`ValueError` with stderr `ERROR:` + alert on SHA lookup, unparseable check-run JSON, or `gh api` failures, and emits stderr `ERROR:` + alert on timeout.
   - `:299`, `:302` `cleanup_test_pr` / `delete_test_branch` check return codes, emit stderr `ERROR:`, and alert operator.
   - `:328`, `:376`, `:424`, `:472`, `:514`, `:554` `T01`–`T06` delete the created temporary branch whenever PR creation fails.
   - `:628`, `:637` Retired with T09 (#4719).
   - `:735`, `:745` `audit_repo_protection` emits stderr `ERROR:` and alerts on non-200/404 responses and invalid JSON.
   - `:983`, `:992`, `:996` `main()` reports repo-listing and test/audit failures to stderr with `alert_operator`, and `_cli_entry()` wraps unhandled exceptions.

## Regression Suite

Added `tests/unit/test_protection_and_governance_loud_failure_4058.py`.
