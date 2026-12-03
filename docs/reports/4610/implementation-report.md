# Implementation Report: Loud Failure for `nodes`, `metrics`, `telemetry/sync`, and `utils` (#4610, #4611, #4613, #4614, #4615, #4631, #4632, #4633, #4634)

## Scope

Brings 36 Standard 0034 / ADR 0236 sites across 9 modules into compliance, lowering `tests/fixtures/loud_failure_baseline.json` from `55` to `46` (`BASELINE_CEILING = 46`) and `tests/fixtures/fail_open_baseline.json` from `198` to `181`:

- **#4610 (`assemblyzero/metrics/cache.py`, 4 sites):** Raises `ValueError`/`TypeError`/`OSError` on corrupt JSON, non-dict cache content, unreadable cache file, or invalid `expires_at`; alerts operator and raises on `os.chmod(0o600)` failure.
- **#4611 (`assemblyzero/metrics/collector.py`, 7 sites, `-1` baseline):** Requires a GitHub token (`CollectionError`); narrows absent-directory handling strictly to `UnknownObjectException` (404) and raises `CollectionError` on all other `GithubException`s, empty `ContentFile` content, verdict read/decode errors, and report subdirectory errors.
- **#4613 (`assemblyzero/nodes/check_type_renames.py`, 6 sites, `-2` baseline):** Checks `git grep`, `git diff --staged`, and `git rev-parse --show-toplevel` returncodes (never falling back to `Path.cwd()`), raises on malformed grep lines or non-integer line numbers, and logs + re-raises search exceptions.
- **#4614 (`assemblyzero/nodes/inventory.py`, 2 sites, `-1` baseline):** `scan_docs_directory` raises `FileNotFoundError` naming the missing directory; `update_inventory_node` logs `ERROR` to stderr, calls `alert_operator`, and returns `error_message` to route LangGraph to HALT.
- **#4615 (`assemblyzero/nodes/smoke_test_node.py`, 5 sites, `-1` baseline):** `discover_entry_points` raises `FileNotFoundError` when `tools/` is missing; `run_smoke_test` logs `ERROR`, alerts, and re-raises subprocess launch infrastructure errors; `integration_smoke_test` logs `ERROR`, alerts, and returns `error_message` on missing `project_root`, missing/empty entry points, or failed smoke tests.
- **#4631 (`assemblyzero/telemetry/sync.py`, 2 sites):** Checks telemetry enabled state, DynamoDB client availability, `flush()` exceptions, and remaining unsynced buffer files, emitting stderr `ERROR`, alerting, and exiting 1 on any failure instead of printing a success line and exiting 0.
- **#4632 (`assemblyzero/utils/github_metrics_client.py`, 2 sites):** Logs `ERROR` and re-raises the original exception on retry exhaustion (`retry_error_callback`); logs `ERROR`, alerts, and re-raises on rate-limit fetch failure instead of returning `0/0`.
- **#4633 (`assemblyzero/utils/markdown_inventory.py`, 2 sites):** Raises `ValueError` when an existing inventory file lacks bounding tags or contains a malformed table row with fewer than 4 cells.
- **#4634 (`assemblyzero/utils/metrics_aggregator.py`, 6 sites, `-4` baseline):** Logs `ERROR`, alerts, and re-raises sub-collection and label-fetch failures instead of substituting zeroed metrics; raises `ValueError` naming the issue number on unparseable timestamps and raises `ValueError` on verdict filenames lacking approve/block markers instead of defaulting to approval.

## Verification Artifacts

- `tests/unit/test_nodes_metrics_utils_loud_failure_4610.py`
- Updated legacy fail-open assertions in `tests/unit/test_metrics_cache.py`, `tests/unit/test_metrics_collector.py`, `tests/unit/test_inventory_node.py`, and `tests/unit/test_smoke_test_node.py`.
