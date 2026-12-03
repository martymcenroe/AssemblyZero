# Implementation Report: Loud Failure for `assemblyzero/workflows/parallel/*` & `assemblyzero/workflows/scout/*` (#4603, #4604, #4605, #4606, #4607, #4608, #4609)

## Scope

Brings all 22 non-compliant Standard 0034 / ADR 0236 sites across `assemblyzero/workflows/parallel/*` (4 sites, 2 issues) and `assemblyzero/workflows/scout/*` (18 sites, 5 issues) into full compliance, lowering `tests/fixtures/loud_failure_baseline.json` from `46` to `40` (`BASELINE_CEILING = 40`) and `tests/fixtures/fail_open_baseline.json` from `181` to `174`:

- **#4603 (`assemblyzero/workflows/parallel/coordinator.py`, 3 sites):** `execute_parallel` checkpoints unsubmitted items when shutdown arrives during submission, checkpoints undone futures during collection, logs `ERROR` + calls `alert_operator`, and raises `ParallelInterruptedError` naming the checkpointed items; `_execute_item` logs `ERROR` via `logger.exception` + stderr and calls `alert_operator` naming `item_id` and cause before returning `WorkflowResult(success=False, ...)`.
- **#4604 (`assemblyzero/workflows/parallel/credential_coordinator.py`, 1 site; timeout contract preserved):** `release` logs `ERROR` and raises `ValueError` (with truncated key preview) when called for a credential not currently in use.
- **#4605 (`assemblyzero/workflows/scout/budget.py`, 1 site):** `estimate_tokens` logs `ERROR` via `logger.exception` + stderr and re-raises on `tiktoken` failure instead of guessing `len(text) // 4`.
- **#4606 (`assemblyzero/workflows/scout/graph.py`, 1 site):** Added `halt_reason` to `ScoutState`, `route_after_node`, alerting `scout_halt_node`, and compiled `build_scout_graph()` with conditional HALT edges after every node.
- **#4607 (`assemblyzero/workflows/scout/instrumentation.py`, 2 sites):** `setup_tracing` logs `ERROR`, calls `alert_operator`, and re-raises on LangSmith setup failure; `log_api_call` logs `success=False` at `ERROR` (logger + stderr) and calls `alert_operator`.
- **#4608 (`assemblyzero/workflows/scout/nodes.py`, 13 sites):** `_get_github_client` logs `ERROR` and raises on non-zero `gh auth token`, empty token, timeout, or missing `gh` (no silent anonymous fallback); `explorer_node` returns `halt_reason` on empty topic or `GithubException`; `extractor_node` logs `ERROR`, alerts, and returns `halt_reason` on pre/post-fetch budget exhaustion or repo/README fetch errors; `gap_analyst_node` loads `internal_file_path` (halting if missing/empty/unreadable), rejects empty LLM responses, and alerts + returns `halt_reason` on LLM failure; `scribe_node` halts on empty `gap_analysis`; `confirmation_node` returns `halt_reason` for HALT routing; `tools/run_scout_workflow.py::_node_error_detail` checks `halt_reason`.
- **#4609 (`assemblyzero/workflows/scout/templates.py`, 1 site):** `generate_innovation_brief` logs `ERROR` and raises `ValueError` when `gap_analysis` is empty or whitespace-only.

## Verification Artifacts

- `tests/unit/test_parallel_scout_loud_failure_4603.py`
- Updated legacy fail-open assertions in `tests/unit/test_parallel_module.py`, `tests/unit/test_scout_budget.py`, `tests/unit/test_scout_nodes.py`, and `tests/unit/test_scout_templates.py`.
