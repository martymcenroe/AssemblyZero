# Test Report: #5071

## New tests

`tests/unit/test_backfill_issue_audit_state_case_5071.py`: real `fetch_issues`, `get_audit_dir` and `backfill_repo` under `tmp_path`; only `run_gh_command` is replaced, answering with `OPEN` and `CLOSED` as `gh` does.

- `test_open_and_closed_gh_states_pick_active_and_done`: the `OPEN` issue's directory is under `docs/audit/active/`, the `CLOSED` one's under `docs/audit/done/`.
- `test_progress_line_marks_open_and_closed`: a dry run prints `[OPEN]` once and `[CLOSED]` once.

## Results

- Against the unfixed code: 2 failed.
- With the fix: the new file, `tests/unit/tools/test_backfill_issue_audit.py` and `tests/unit/test_backfill_issue_audit_status_and_ceiling_3131_3133.py` together: 56 passed.
- `ruff check` on the two changed Python files: all checks passed.
- Full suite: see the pull request.
