# Implementation report: batch D62 (#3142, #3144, #3161)

Worktree `../AssemblyZero-3142`, branch `3142-d62-ledger-consolidate-factory-exit`, cut from origin/main `3fd60f07`. All three issues were open at the tip. Full unit suite, run by the lander after the rebase onto `3d27434f`: 18054 passed, 66 skipped, 7 deselected, 6 xfailed, 0 failed.

## #3142: the usage ledger drops its TODO field

`tools/claude_usage_compute.py`:
- `build_payload` no longer writes `"divergence_placeholder"` (the TODO sentence at 369-373). Nothing else in the payload changes.
- The module docstring keeps its purpose paragraph and adds one saying divergence detection is not built: nothing here reads `~/.claude-usage-quota.jsonl` and the payload carries no divergence field, because the scraper's rows report `session`, `weekly_all` and `weekly_sonnet` percentages, not one per model family, so which derived percentage pairs with which reported one is still open. It also says ledger rows written before this change keep their old field.

Readers searched: no file in `tools/`, `assemblyzero/` or `.claude/` reads `divergence_placeholder` or runs this tool with `--output`; the only reader was its own test. Other repositories were not searched. The issue's side note (`iter_records` swallows `OSError`) was already met at the tip: 249-258 print `ERROR:`, alert and re-raise.

## #3144: a malformed shard line is counted, the good lines merge, the bad shard is kept aside

`tools/consolidate_logs.py`:
- New `read_shard(path)` reads a shard in binary and returns its entries and the line numbers of malformed lines; a line that is not valid UTF-8, not valid JSON or not a JSON object is malformed, and nothing is raised for it. `read_jsonl` is unchanged and still reads the history file, so a malformed history line still refuses the whole run (#4036).
- New `_aside_path(shard)` gives `<name>.bad`, else `.bad2`, `.bad3` and up, the first that does not exist.
- `consolidate` reads every shard with `read_shard` and keeps clean shards apart from bad ones. After the history's `os.replace`, the clean shards are deleted as before (same alert and `_ShardDeleteError`); then each bad shard is moved to its aside path with `Path.rename`. A failed move prints `ERROR:`, alerts and raises `_ShardDeleteError`. Then one stderr line per bad shard, `ERROR: shard_001.jsonl: 1 malformed line(s) (line 3) not merged; 2 good line(s) merged; the whole shard is kept as shard_001.jsonl.bad`, one alert for the run, and `_MalformedLinesKept` is raised. When no shard held a good line, the clean (empty) shards are deleted as before and the bad ones are moved aside and reported the same way, with no history written.
- New `_MalformedLinesKept(Exception)` carries `shards`, `merged` and `skipped`. `_ShardDeleteError`'s docstring now says "deleted or moved aside".
- `main` prints `Consolidated N audit shard(s): M entries merged, K malformed line(s) skipped`; it returns 1 with no second alert when lines were skipped, and 0 with `0 malformed line(s) skipped` on a clean run.
- The module docstring gains a paragraph saying all of the above.

## #3161: factory_report exits 2 on a missing repository

`tools/factory_report.py`:
- A `--repo` that is not a directory returns 2, not 1; the `ERROR:` line and the alert's cause name the given and the resolved path, and the alert's consequence says exit 2.
- The docstring's `Exit codes: 0 always` becomes 0 for a successful read including an empty store, 2 for a command line the tool cannot act on (a `--repo` that is not a directory, an unparseable `--since`), and 1 when the report could not be built or saved.

The issue's other instances were already met at the tip: `tools/heal_report.py` 156-165 returns 2 on a missing `--repo`, `tools/model_scorecard.py` 111-112 raises for a missing `--logs-dir`, and `--audit-path` is tracked separately (see #3197).

## Departures from the order and the issues

1. #3142: the field is removed, the issue's second accepted fix, rather than the join built. The join needs facts this repository does not hold: what writes `~/.claude-usage-quota.jsonl` and in what row shape, and which reported percentage (`weekly_all`, `weekly_sonnet`; the scraper has no opus or haiku figure) pairs with which derived one. An agent does not read the operator's home-directory file. Rows already in a ledger keep their old field. Follow-up A carries the join.
2. #3144: the history file keeps `read_jsonl`'s refusal (#4036): a history rewritten without its bad line would destroy that line.
3. #3144: `consolidate()` keeps its `int` return for a clean run (three integration tests and the large-file tests rely on it); a run with malformed lines raises `_MalformedLinesKept` after the merge, the move, the `ERROR:` lines and the alert, as `_ShardDeleteError` already does.
4. #3144: `_ShardDeleteError` keeps its name; only its docstring widens.
5. #3144: a line that is not valid UTF-8, not valid JSON, or not a JSON object is malformed.
6. #3144: the bad shard is moved aside whole, not rewritten and not left in place. Left in place, its good lines would merge again on every run (duplicates) and `ReviewAuditLog.tail` would keep raising on it; the issue names a `.bad` copy as acceptable. The name is `<shard>.bad`, then `.bad2` and up, never overwriting.
7. #3144: exit 1 when any line was skipped; one alert per run, not per shard; the post-commit hook ignores the exit either way.
8. #3144: the move happens after the history's `os.replace`, as the deletes do, so a failed write leaves every shard where it was.
9. #3161: exit 2, as the issue asks, matching `parser.error`'s 2 on an unparseable `--since` and `tools/heal_report.py`; the cause also names the resolved path, as the issue's third comment asks.
10. #3144, beyond the order: `main` needs the entry count on a clean run, which an `int` return cannot carry, so the work moved into a private `_consolidate(repo_root)` returning (shards, entries merged); `consolidate()` returns its first item, and `_MalformedLinesKept` carries `shards` as well as `merged` and `skipped`.
11. #3144, beyond the order: the move, the `ERROR:` lines, the alert and the raise sit in one helper, `_keep_bad_shards_aside`, called from both the merge path and the nothing-parsed path, rather than written inline twice.
12. #3142, beyond the order: the docstring also says rows written before this change keep the old field.
13. Test (h) is two tests (a bad shard and a clean shard), so the new file holds 10 tests for the order's nine cases.
14. Follow-ups for the lander to file, naming no other repository: (A) `tools/claude_usage_compute.py` computes divergence against the scraped quota rows once their writer and shape are found: a `--quota-file` parameter, the newest row read, a `divergence` field per family with three states (a number, no cap supplied, no scraped row), the pairing of `weekly_all` and `weekly_sonnet` with derived figures stated in the docstring, and a fake quota file in `tmp_path` for each state. (B) `.claude/hooks/post-commit` 34 discards the tool's stderr (`2>/dev/null`), so its `ERROR:` lines reach the operator only through the alert: stderr should pass through while the hook still never blocks a commit, tested by a hook run in a `tmp_path` repository whose shard holds a bad line. (C) `tools/consolidate_logs.py` reads every shard before it deletes them, so a line a live session appends in between is deleted unread (found by reading, not reproduced): a shard should be deleted only if its size is unchanged since it was read, tested by a shard appended to between read and delete.

## Changed assertions in existing tests

1. `tests/unit/test_reporting_tools_loud_failure_4128.py`, `test_42_malformed_shard_raises_and_keeps_shard` became `test_42_malformed_shard_is_kept_aside_and_alerts`: old, `pytest.raises(ValueError, match="shard_001.jsonl")` and the shard still exists; new, `pytest.raises(_MalformedLinesKept, match="shard_001.jsonl")`, the shard no longer exists, `shard_001.jsonl.bad` holds `{malformed json\n`, one alert (#3144).
2. The same file, `test_88_missing_repo_errors_alerts_and_exits_1` became `test_88_missing_repo_errors_alerts_and_exits_2`: old `rc == 1`, new `rc == 2` (#3161).
3. `tests/unit/test_factory_report.py`, `TestCli.test_missing_repo_is_an_error`: old `== 1`, new `== 2`, plus `"resolved:"` in the same stderr (#3161).
4. `tests/unit/test_claude_usage_compute.py`, `test_divergence_placeholder_present` became `test_payload_carries_no_divergence_placeholder`: old, the key is present; new, the key is absent and no string anywhere in the payload holds `TODO` (#3142).

## Already met at the tip

- #3142's side note (`iter_records` swallows `OSError`): met, per PR #4855.
- #3144's requirements one (count the malformed lines) and two (refuse to delete the shard that produced them): met by PR #4848 (see #4036) by refusing the whole run, which this batch replaces for shards and keeps for the history file.
- #3161's stderr and alert: met by PR #4848; its comments' instances in `tools/heal_report.py` and `tools/model_scorecard.py` were already fixed.

No change outside the three source files, the new test file and the named assertions in three existing test files. No version bump (0.1.0).
