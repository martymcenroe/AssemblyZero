# Test Report: #5132

New file: `tests/unit/test_audit_tail_merged_bytes_5132.py` (real files in `tmp_path`, no mocks).

- Requirement 1: history of two entries, shard of those two plus a third, `.merged` record covering the first two; `tail(n=0)`, `list(log)` and `count()` return three. A shard with no record reads whole (five).
- Requirement 2: a record of `abc`, `-1`, empty, `1.5`, or a non-ASCII digit, and a record past the shard's end, each raise `ValueError` naming the record's path.
- A bad line after the merged bytes names its true line number in the file.
- The consolidator and the log share one `merged_bytes`.

Against the unfixed code: 8 failed, 2 passed. After the fix: all pass, with `test_consolidate_logs_live_shard_5078.py`, `test_consolidate_logs_keeps_bad_lines_3144.py`, `test_consolidate_logs_large_file.py` and `test_audit.py` (39 passed, 6 xfailed).

Ruff on the changed files: 7 findings before, 7 after, none new.
