# Implementation Report: Issues #4637, #4638, #4639, #4641, #4642, #4027, #4059, #4061, #4111, and #4648

## Summary

Enforced Standard 0034 (ADR 0236) loud-failure handling across helper, audit, and reporting tools in `tools/`, added regression tests injecting each failure and asserting the raise/non-zero exit and `operator_alerts` delivery, and updated the sweep ledger (`docs/audits/0908-loud-failure-sweep-ledger.md`) including already-fixed `#4027` (`tools/check_requirements.py`) and retired `#4648` (`tools/audit_cerberus_health.py`).

## Changes

- **`tools/_gate.py` (`#4637`, 3 sites):**
  - `:73` EOF on stdin logs an `ERROR` line to stderr naming EOF as the cause and calls `alert_operator()` before exiting `2`.
  - `:89` `OSError` writing the refusal log logs `ERROR` with path and cause, calls `alert_operator()`, and exits `2`.
  - `:92` phrase mismatch logs `ERROR` to stderr and calls `alert_operator()` before exiting `2`.
- **`tools/_gh_retry.py` (`#4638`, 1 site):**
  - `:101` non-integer `Retry-After` (and `X-RateLimit-Reset`) header logs `ERROR`, calls `alert_operator()`, and raises `requests.HTTPError` carrying the offending header value.
- **`tools/_npm_manifest.py` (`#4639`, 2 sites):**
  - `:68` unreadable or corrupt `package.json` logs `ERROR`, calls `alert_operator()`, and raises `OSError` / `ValueError` naming the manifest and cause.
  - `:70` non-object JSON root logs `ERROR`, calls `alert_operator()`, and raises `ValueError` naming the manifest.
- **`tools/answer_key_audit.py` (`#4641`, 3 sites):**
  - `:50` missing `--repo` directory logs `ERROR` to stderr and calls `alert_operator()` before exiting `2`.
  - `:53`, `:60` entry-point handler catches `audit()` and report-save exceptions, logs `ERROR` to stderr, calls `alert_operator()`, and exits `1`.
- **`tools/append_session_log.py` (`#4642`, 2 sites):**
  - `:172` argument validation logs `ERROR` to stderr and calls `alert_operator()` before exiting `1`.
  - `:194` entry-point handler catches write/format exceptions, logs `ERROR` to stderr, calls `alert_operator()`, and re-raises.
- **`tools/golden_disasters.py` (`#4059`, 1 site):**
  - `:66` missing/unreadable fixture during `--list` logs `ERROR` naming case and path, calls `alert_operator()`, and exits `1`.
- **`tools/heal_report.py` (`#4061`, 1 site):**
  - `:156` distinguishes missing `--repo`, missing `heals.jsonl`, and unreadable `heals.jsonl` (each logging `ERROR`, calling `alert_operator()`, and exiting non-zero) from an existing empty ledger (`exit 0`).
- **`tools/stash_audit.py` (`#4111`, 1 site):**
  - `:236` calls `alert_operator()` on `AuditError` before returning `EXIT_ERROR`.
- **`tools/check_requirements.py` (`#4027`, 1 site):**
  - Already fixed and tested in `#3585` (`tests/unit/test_precheck_loud_failure.py`); ledger row updated.
- **`tools/audit_cerberus_health.py` (`#4648`, 5 sites):**
  - File retired and deleted in PR #4727 (`f06e4075`); ledger rows marked retired.
- **`tests/unit/test_helper_tools_loud_failure_4637.py` (new):** 14 regression tests covering all newly fixed sites.
- **`tests/unit/test_gate_tool.py`, `test_npm_manifest.py`, `test_answer_key.py`, `test_healing_ledger.py`:** Updated four assertions for Standard 0034 stderr / raise / missing-vs-empty-ledger behavior.
- **`docs/audits/0908-loud-failure-sweep-ledger.md`:** Marked all 20 ledger rows `FIXED` / `RETIRED`.
