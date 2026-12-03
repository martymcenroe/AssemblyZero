# Implementation Report: Loud Failure for `assemblyzero/spelunking/*` & `assemblyzero/visual_gate/*` (#4627, #4628, #4629, #4630, #4635, #4636)

## Scope

Brings all 22 non-compliant Standard 0034 / ADR 0236 sites across `assemblyzero/spelunking/*` (10 sites, 4 issues) and `assemblyzero/visual_gate/*` (12 sites, 2 issues) into full compliance, removing 8 baseline entries from `tests/fixtures/loud_failure_baseline.json` (`63 -> 55`) and 4 stale entries from `tests/fixtures/fail_open_baseline.json` (`202 -> 198`):

- **#4627 (`assemblyzero/spelunking/engine.py`, 2 sites):** `run_probe` logs via `logger.exception` and re-raises instead of converting crashes into `ProbeResult`; `run_all_probes` logs via `logger.exception`, alerts the operator via `alert_operator`, and re-raises so crashes stop the sweep.
- **#4628 (`assemblyzero/spelunking/extractors.py`, 1 site):** `extract_claims_from_markdown` logs `ERROR` and raises `FileNotFoundError` naming the missing document instead of returning `[]`.
- **#4629 (`assemblyzero/spelunking/models.py` + `report.py`, 1 site):** `DriftReport.drift_score` returns `None` when there are no verifiable claims (never `100.0`), and `_format_drift_score_badge` renders `[CANNOT-CHECK] no verifiable claims`.
- **#4630 (`assemblyzero/spelunking/verifiers.py`, 6 sites):** `verify_claim` raises `ValueError` for unsupported claim types and logs + re-raises verifier crashes; `verify_file_count`, `verify_unique_prefix`, and `verify_timestamp_freshness` log `ERROR` naming missing dirs / bad dates with source line; `verify_no_contradiction` raises `OSError` naming unreadable source files instead of skipping them.
- **#4635 (`assemblyzero/visual_gate/gate.py`, 7 non-compliant sites; 2 compliant preserved):** `_open_review_page` emits `ERROR` to stderr and calls `alert_operator` on both browser-decline and browser-exception paths (removing the `# fail-open:` tag); `run_gate` computes `sha256` and runs `_codify_on_approve` BEFORE `stamp_approved` and `_mark_consumed` so failed codification halts with `ERROR` + `alert_operator`, writes no `approved.json`, and preserves `feedback.json` unconsumed for resume; Modify model pass failures log `ERROR` + call `alert_operator` (removing the `# fail-open:` tag) while keeping resumable-halt behavior intact.
- **#4636 (`assemblyzero/visual_gate/server.py`, 5 sites):** `_Handler` overrides `log_error` to emit `ERROR` while keeping access logs quiet; `_escalate` logs `ERROR` and escalates toast failures via `alert_operator` and logs `ERROR` + raises `AlertDeliveryError` on backstop email failures without writing the once-ever sentinel; `pending_url` returns `""` quietly only when absent and emits `ERROR` + calls `alert_operator` naming path and cause on corrupt/unreadable sentinels (removing the `# fail-open:` tag).

## Verification Artifacts

- `tests/unit/test_spelunking_loud_failure_4627.py`
- `tests/unit/test_visual_gate_loud_failure_4635.py`
- Updated legacy fail-open assertions in `tests/unit/test_spelunking/test_engine.py`, `test_extractors.py`, `test_report.py`, and `tests/unit/test_gate_escalation.py`.
