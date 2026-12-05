# Implementation report: #3176 (batch D64)

## What was wrong

`tools/fleet_delete_pr_sentinel.py` and `tools/fleet_set_permission_mode.py` each summarised a fleet run by searching the words of each repository's printed line (`"merged at" in r`, `"skipping" in r`, `"ERROR" in r`, and `"WOULD" in r` in the second tool), and nothing compared the parts with the number of repositories. A line whose words held none of the searched words was printed and then counted nowhere. At the tip the issue's two named shapes (the stalled PR and the failed merge) were already counted, by their `ERROR —` wording; the shape still dropped was the sentinel's dry-run line (`WOULD delete`), so a dry run over N repositories printed `merged: 0  skipped: 0  errored: 0`.

The issue's `:424-429` was 504-508 at the tip, and the comment's `:399-404` was 482-487.

## What changed

DRAFT
