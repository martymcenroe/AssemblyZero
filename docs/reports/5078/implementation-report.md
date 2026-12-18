# Implementation report: #5078

## Cause

`tools/consolidate_logs.py` read every shard, wrote the merged history, then deleted each clean shard (`shard.unlink()`) or moved each bad shard aside (`shard.rename` to `<name>.bad`) without looking at the shard again. `ReviewAuditLog.log` opens the shard on every call, so a live session's line appended after the read was deleted with the shard, or ended up only in `<name>.bad`.

## Change

All in `tools/consolidate_logs.py`.

* `read_shard(path, merged=0)` reads the shard's bytes once and returns `(entries, malformed line numbers, size read, bytes merged)`. A good line starting inside the first `merged` bytes is not returned again; malformed lines are still numbered over the whole shard, so a bad shard left in place still goes aside whole later. The bytes-merged value is the size read, except when the last line has no newline and does not parse (a write still in progress); then it stops at that line's start, so the finished line is merged on the next run.
* `_left_because_grown(shard, size, through)` runs right before each delete or move aside. If the shard's size is unchanged since the read, any earlier record is removed and the delete or move goes ahead. If it grew, the shard stays in `logs/active/`, the count of its leading bytes now in the history is written beside it to `<name>.merged` (temp file and `os.replace`), and a `NOTE:` line goes to stderr.
* `_merged_bytes(shard)` reads that record at the start of the next run (0 when there is none) and raises `ValueError` if it is not a byte count; `read_shard` raises `ValueError` if the record is past the shard's end.
* `_keep_bad_shards_aside` applies the same rule to each bad shard and returns without raising when every bad shard was left in place; a left bad shard is reported on the run that moves it aside.
* The record is removed before the shard is deleted or moved, so a crash between the two repeats lines on the next run instead of losing them, as a crash after the history write already did.

The `.merged` record does not match the `*.jsonl` glob, so neither this tool nor `assemblyzero/core/audit.py` reads it as a shard, and `logs/active/` is gitignored.

## Requirements

1. A clean shard is deleted only if its size is unchanged; a shard that grew is left with the new line, and the history holds the lines read before the append.
2. The next run merges the appended line once and skips the left shard's earlier lines, by the `.merged` record.
3. A bad shard that grew is left in place too, so the appended good line reaches the history on the next run, which then moves the whole shard aside.

## Left as is

`ReviewAuditLog.tail` in `assemblyzero/core/audit.py` reads every `*.jsonl` shard whole, so while a grown shard waits for the next run its already merged lines show twice in `tail` and `count`. That file is outside this issue; follow-up: #5132.
