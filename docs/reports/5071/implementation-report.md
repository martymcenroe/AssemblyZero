# Implementation Report: #5071

## Cause

`gh issue list --json state` returns `OPEN` or `CLOSED`. `tools/backfill_issue_audit.py` compared the value with lower-case `"open"` in `get_audit_dir` and in the progress line of `backfill_repo`, so every real issue was filed under `docs/audit/done/` and every row printed `[CLOSED]`.

## Fix

Both comparisons now read `issue.state.lower() == "open"`. The stored state keeps the spelling `gh` returned, so the written audit files are unchanged. Lower-case states built by existing tests still work.

## Files

- `tools/backfill_issue_audit.py`
- `tests/unit/test_backfill_issue_audit_state_case_5071.py` (new)
