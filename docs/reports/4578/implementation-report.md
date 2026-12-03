# Implementation Report: Loud Failure for `checkpoint.py` & `assemblyzero/workflows/death/*` (#4578, #4579, #4580, #4581, #4582)

## Scope

Brings all 25 non-compliant Standard 0034 / ADR 0236 sites across `assemblyzero/workflows/checkpoint.py` (2 sites) and `assemblyzero/workflows/death/*` (23 sites) into full compliance, removing 8 entries from `tests/fixtures/loud_failure_baseline.json` and clearing stale entries from `tests/fixtures/fail_open_baseline.json`:

- **#4578 (`assemblyzero/workflows/checkpoint.py`, 2 sites; line 31 compliant preserved):** `get_repo_root` logs `ERROR` and re-raises `FileNotFoundError` when `git` is missing (instead of conflating with not-in-a-repo); `get_checkpoint_db_path` calls `alert_operator` before exiting 1.
- **#4579 (`assemblyzero/workflows/death/age_meter.py`, 1 site; compliant lines preserved):** `load_age_meter_state` returns `None` only when the state file does not exist and logs `ERROR`, calls `alert_operator`, and re-raises on corrupt or unreadable files.
- **#4580 (`assemblyzero/workflows/death/drift_scorer.py`, 4 sites):** `scan_readme_claims`, `scan_inventory_accuracy`, and `scan_architecture_docs` log `ERROR` and raise `FileNotFoundError` when asked to scan a missing path; `build_drift_report` scans each entry in `docs_to_scan` and raises `FileNotFoundError` when any requested doc is missing.
- **#4581 (`assemblyzero/workflows/death/hourglass.py` + `models.py`, 12 sites, `-8` baseline):** Added `halt_reason` to `HourglassState`, `_node_halt` (logs `ERROR` + calls `alert_operator`), and conditional HALT routing across every node in `create_hourglass_graph()`; all node failures (`walk_field`, `harvest`, `archive`, `chronicle`, `rest` save/history) log `ERROR`, alert, and route to `HALT`; `should_death_arrive` logs `ERROR`, alerts, and re-raises trigger-check errors; `run_death` alerts and raises `RuntimeError` when `errors`/`halt_reason` is non-empty or no `reconciliation_report` was produced.
- **#4582 (`assemblyzero/workflows/death/reconciler.py`, 6 sites):** `walk_the_field` raises `KeyError` on unknown drift categories; `harvest`, `archive_old_age`, and `chronicle` log `ERROR`, alert, and re-raise `OSError`; `archive_old_age` raises `FileNotFoundError` on missing source; `chronicle` raises `FileNotFoundError` on missing target and `ValueError` when `old_content` is absent or unmatched.

## Verification Artifacts

- `tests/unit/test_checkpoint_death_loud_failure_4578.py`
