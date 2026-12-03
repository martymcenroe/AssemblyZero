# Implementation Report: Loud Failure for Spelunking Audit Probes (`assemblyzero/workflows/janitor/probes/*`)

Issues: `#4586`, `#4587`, `#4590`, `#4592`, `#4593`, `#4594`

## Scope

Brings all 11 non-compliant Standard 0034 / ADR 0236 sites across the 6 spelunking audit probes under `assemblyzero/workflows/janitor/probes/` into full loud-failure compliance:

- **#4586 (`adr_collision.py`, 1 site):** `probe_adr_collision` logs `ERROR`, calls `alert_operator`, and raises `FileNotFoundError` when `adr_dir` is missing instead of returning `passed=True` with `"skipping"`.
- **#4587 (`dead_references.py`, 3 sites):** `probe_dead_references` logs `ERROR`, alerts, and raises `FileNotFoundError` when a requested `doc_dir` is missing; decodes markdown strictly as UTF-8 (alerting and raising `UnicodeDecodeError` instead of `errors="ignore"`); counts any non-`MATCH` verification result (`ERROR`, `UNVERIFIABLE`, `MISMATCH`) as a failure.
- **#4590 (`inventory_drift.py`, 1 site):** `probe_inventory_drift` logs `ERROR`, calls `alert_operator`, and raises `FileNotFoundError` when the inventory file is missing instead of returning `passed=True`.
- **#4592 (`persona_status.py`, 1 site):** `probe_persona_status` logs `ERROR`, calls `alert_operator`, and raises `FileNotFoundError` when the persona file is missing instead of returning `passed=True`.
- **#4593 (`readme_claims.py`, 2 sites):** `probe_readme_claims` logs `ERROR`, alerts, and raises `FileNotFoundError` when `README.md` is missing; counts any non-`MATCH` verification result as a failure.
- **#4594 (`stale_timestamps.py`, 3 sites):** `probe_stale_timestamps` logs `ERROR`, alerts, and raises `FileNotFoundError` when a requested `doc_dir` is missing; decodes markdown strictly as UTF-8 (alerting and raising `UnicodeDecodeError`); counts and reports `ERROR` and `UNVERIFIABLE` findings in `summary` so a failed run never reports `"No stale timestamps found"`.

## Verification Artifacts

- `tests/unit/test_spelunking_probes_loud_failure_4586.py`
- Updated legacy fail-open assertions in `tests/unit/test_spelunking/test_probes.py` and `tests/unit/test_spelunking/test_engine.py`.
