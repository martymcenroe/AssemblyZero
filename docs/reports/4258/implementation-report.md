# Implementation Report: Requirements & Telemetry Bugs (Issues #4258, #4259, #4262, #4263, #4268, #4269)

## Summary

Fixed six defects across the requirements workflow, narration, and workflow telemetry packages:

1. **#4258 (`assemblyzero/workflows/requirements/verdict_summarizer.py`):**
   - Aligned `extract_blocking_issues` with `VERDICT_SCHEMA` by introducing `BLOCKING_ISSUE_TEXT_FIELD = "issue"` (verified against `VERDICT_SCHEMA["properties"]["blocking_issues"]["items"]["properties"]`) and rejecting items with missing, non-string, or blank `"issue"` text loudly with `ValueError` naming the item.
   - Updated verdict fixtures and legacy tests (`sample_verdict_iteration_1.json`, `sample_verdict_iteration_2.json`, `test_feedback_window.py`, `test_verdict_summarizer_loud_failure.py`) to match `VERDICT_SCHEMA`.

2. **#4259 (`assemblyzero/workflows/requirements/audit.py`):**
   - `move_lineage_to_done` now merges `audit_dir` non-destructively into an existing `done/` directory (preserving existing `done/` files untouched, moving colliding filenames beside them with a `-dup{N}` suffix, and removing `active/` via `rmdir()`) so it never reports success while `active/` remains behind. If the destination exists as a non-directory file, it alerts and raises `FileExistsError` naming both paths.

3. **#4262 (`assemblyzero/workflows/requirements/nodes/load_input.py`):**
   - `_get_repo_name` now removes only the exact `.git` suffix via `removesuffix(".git")` (preserving trailing `.`, `g`, `i`, `t` characters in repo names like `digit`) and raises `RepoNameError` naming the URL on unparseable or non-GitHub origins instead of returning `"unknown/unknown"`.

4. **#4263 (`assemblyzero/workflows/requirements/nodes/finalize.py`):**
   - `_commit_and_push_files` now runs the durable LLD copy check after every landing regardless of whether `commit_and_pr` returned a PR URL, and treats an empty PR URL as a failure naming the returned `commit_sha` and `pr_url`.

5. **#4268 (`assemblyzero/workflows/requirements/state.py`, `load_input.py`, `graph.py`, `narration.py`):**
   - Added `repo_root` to `RequirementsWorkflowState`, initialized it in `create_initial_state`, and populated it from `load_input` (`_load_brief`, `_load_issue`, `_mock_load_issue`).
   - Updated `requirements/graph.py` `emit(...)` calls to pass `state.get("repo_root") or state.get("target_repo", "")`.
   - Updated `narration.py::_record_entry` to read `repo_root`, `target_repo`, or `worktree_path` and to alert and raise `ValueError` when a node entry names none rather than writing nothing.

6. **#4269 (`assemblyzero/workflows/telemetry/hallucination_log.py`):**
   - Deferred importing `assemblyzero.workflows.requirements.audit` (`next_file_number`, `save_audit_file`) until `record_hallucination_event` runs while preserving module attributes for monkeypatching, so cold `import assemblyzero.workflows.telemetry` succeeds in a fresh interpreter.
