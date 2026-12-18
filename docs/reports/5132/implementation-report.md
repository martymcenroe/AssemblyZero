# Implementation Report: #5132

ReviewAuditLog.tail read a left shard's merged lines a second time.

## Change

- `assemblyzero/core/audit.py`: `merged_path` and `merged_bytes` (moved from `tools/consolidate_logs.py`, one copy) and `_shard_entries`, which `tail` now uses for each active shard. It reads the shard's bytes, skips the leading bytes its `<name>.merged` record counts, and numbers lines from the true line in the file. A record that is not a byte count, or is past the shard's end, raises `ValueError` naming the record. `__iter__` and `count` go through `tail`, so they follow.
- `tools/consolidate_logs.py`: imports the two helpers as `_merged_bytes` and `_merged_path`; its own copies are removed.

## tools/backfill_telemetry.py

`parse_workflow_logs` reads only `logs/active/*.jsonl` and never the history, so no line is read twice there; its event keys are stable per file, line and content. #5132's requirements do not cover it. No follow-up filed.
