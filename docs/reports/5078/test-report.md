# Test report: #5078

## New test

`tests/unit/test_consolidate_logs_live_shard_5078.py`: four tests, real files in `tmp_path`, the real `consolidate` and the real `ReviewAuditLog` writer. The one seam wraps `read_shard` so the live session's append lands right after the real read returns; the read and everything after it run unchanged.

* `test_a_clean_shard_that_grew_after_the_read_is_left_with_the_new_line` (requirement 1): the shard survives holding the appended line, and the history holds the two lines read before it.
* `test_the_next_run_merges_the_appended_line_once_and_the_earlier_lines_not_again` (requirement 2): after a second real run the history holds each of the three lines once, and `logs/active/` is empty. A fix that only skipped the delete would merge the first two lines twice.
* `test_a_bad_shard_that_grew_after_the_read_keeps_no_new_line_only_in_bad` (requirement 3): the first run leaves the bad shard in place; the second merges the appended good line once, moves the whole shard aside to `<name>.bad` and alerts once.
* `test_a_line_cut_by_a_live_write_is_merged_whole_once_the_write_ends`: a read that catches half a line, finished after the read, merges that line whole on the next run, with no alert.

## Proof it fails on the unfixed code

Run against origin/main's `tools/consolidate_logs.py` before the change: 4 failed. The first failed with "the shard a live session appended to was deleted unread"; the second with the history missing the third line; the third and fourth raised `_MalformedLinesKept` on the first run, having moved the grown shard aside.

After the change: the new file and the other consolidation tests (`test_consolidate_logs_keeps_bad_lines_3144.py`, `test_consolidate_logs_large_file.py`, `tests/integration/test_audit_sharding.py`, `test_reporting_tools_loud_failure_4128.py`, `test_cov_target_resolution.py`): 96 passed, 6 xfailed.

## Full suite and ruff

`poetry run pytest`: 18502 passed, 66 skipped, 107 deselected, 6 xfailed, 39 warnings in 654.48s (0:10:54), exit code 0.

`poetry run ruff check tools/consolidate_logs.py tests/unit/test_consolidate_logs_live_shard_5078.py`: all checks passed; origin/main's copy of `tools/consolidate_logs.py` also passes, so there is no new finding.
