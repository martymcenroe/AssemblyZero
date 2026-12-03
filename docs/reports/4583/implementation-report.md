# Implementation Report: Loud Failure for Janitor Workflow (`assemblyzero/workflows/janitor/*`)

Issues: `#4583`, `#4584`, `#4585`, `#4588`, `#4589`, `#4591`, `#4595`, `#4596`, `#4597`

## Scope

Brings all 36 non-compliant Standard 0034 / ADR 0236 sites across the Lu-Tze janitor workflow, fixers, reporter, and 5 registered probes into full loud-failure compliance, removing 4 entries from `tests/fixtures/loud_failure_baseline.json` (`fixers.py::create_fix_pr`, `probes/__init__.py::run_probe_safe`, `probes/drift.py::probe_drift`, `probes/harvest.py::probe_harvest`) and clearing stale entries from `tests/fixtures/fail_open_baseline.json`:

- **#4583 (`assemblyzero/workflows/janitor/fixers.py`, 6 sites):** `fix_broken_links` logs `ERROR`, alerts, and re-raises `OSError` on unreadable files; `fix_stale_worktrees` checks `git worktree remove` return code and alerts + raises `RuntimeError`; `create_fix_commit` logs `ERROR` and alerts on `git add` or non-"nothing to commit" `git commit` failures before re-raising; `create_fix_pr` logs `ERROR`, alerts, and raises on branch/push/`gh pr create` errors or empty PR URL.
- **#4584 (`assemblyzero/workflows/janitor/graph.py`, `state.py`, `tools/run_janitor_workflow.py`, 4 sites):** Added `halt_reason` on `JanitorState`, `janitor_halt_node` wired as `"HALT"` calling `alert_operator` and setting `exit_code=2`, conditional `"HALT"` routing from `n0_sweeper` (on any probe `status="error"` or `halt_reason`) and `n1_fixer` (when `create_fix_pr` returns no URL), and a guard in `n2_reporter` refusing errored sweeps.
- **#4585 (`assemblyzero/workflows/janitor/probes/__init__.py`, 1 site):** `run_probe_safe` logs `ERROR` + stderr and calls `alert_operator` before returning `ProbeResult(status="error")` for HALT routing.
- **#4588 (`assemblyzero/workflows/janitor/probes/drift.py`, 1 site):** `probe_drift` logs `ERROR` + stderr, calls `alert_operator`, and re-raises on drift analysis failure.
- **#4589 (`assemblyzero/workflows/janitor/probes/harvest.py`, 4 sites):** `probe_harvest` logs `ERROR`, alerts, and raises on missing harvest script (`FileNotFoundError`), non-zero exit (`RuntimeError` with stderr), timeout (`RuntimeError`), or execution exceptions.
- **#4591 (`assemblyzero/workflows/janitor/probes/links.py`, 3 non-compliant sites; line 118 compliant preserved):** `find_markdown_files` and `find_likely_target` log `ERROR` and raise `RuntimeError` on `git ls-files` failure; `extract_internal_links` logs `ERROR` and re-raises `OSError`; `resolve_link` security boundary check (`ValueError -> False`) preserved.
- **#4595 (`assemblyzero/workflows/janitor/probes/todo.py`, 4 sites):** `find_source_files` and `get_line_date` raise `RuntimeError` on git failures; `extract_todos` logs `ERROR` and re-raises `OSError`; `get_line_date` raises `ValueError` on missing or unparseable `author-time`.
- **#4596 (`assemblyzero/workflows/janitor/probes/worktrees.py`, 4 sites):** `list_worktrees`, `get_branch_last_commit_date`, and `is_branch_merged` raise `RuntimeError` on non-zero git commands; `get_branch_last_commit_date` raises `ValueError` on empty or invalid ISO 8601 dates.
- **#4597 (`assemblyzero/workflows/janitor/reporter.py`, 9 non-compliant sites; line 69 compliant preserved):** `GitHubReporter._validate_gh_cli`, `find_existing_report`, `create_report`, and `update_report` log `ERROR`, call `alert_operator`, and raise loudly on timeouts, non-zero `gh` exits, and malformed JSON (preserving `GITHUB_TOKEN` fallback); `build_report_body` logs `ERROR` and alerts when called with errored probes.

## Verification Artifacts

- `tests/unit/test_janitor_loud_failure_4583.py`
- Updated legacy fail-open assertions in `tests/unit/test_janitor/test_fixers.py`, `tests/unit/test_janitor/test_probes.py`, and `tests/unit/test_janitor/test_reporter.py`.
