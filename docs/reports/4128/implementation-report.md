# Implementation Report: Issues #4128, #4122, #4121, #4110, #4107, #4093, #4048, #4032, and #4036

## Summary

Fixed all 34 Standard 0034 (ADR 0236) loud-failure sweep sites across nine reporting and utility tools in `tools/`, added one regression test per site asserting raises/non-zero exits and `operator_alerts` delivery, updated `tests/unit/test_factory_report.py` for Standard 0034 missing-repo exit code, and updated `docs/audits/0908-loud-failure-sweep-ledger.md`.

## Changes

- **`tools/validate_skill.py` (`#4121`, 3 sites):** `:122` / `:124` `validate()` raises `OSError` / `UnicodeDecodeError` and `main()` logs `ERROR` to stderr, alerts, and exits `2`; `:146` missing/non-file target alerts and exits `2`.
- **`tools/view_audit.py` (`#4128`, 5 sites):** Updated stale `ReviewAuditLog` / `ReviewLogEntry` imports; `:40` `format_verdict()` displays missing/unknown verdicts distinctly as `UNKNOWN` rather than `BLOCKED`; `:86` missing log file logs `ERROR`, alerts, and exits `1`; `:133` / `:171` unparseable JSONL lines in watchdog and polling paths log `ERROR` naming file and line and raise instead of `pass`; `:240` `main()` returns an exit code and wraps execution in an alerting handler.
- **`tools/factory_report.py` (`#4048`, 4 sites):** `:88` missing `--repo` logs `ERROR` to stderr, alerts, and exits `1`; `:97` unparseable `--since` alerts before `parser.error`; `:100` `build_report`/`render_report` failures caught at `main()`, alerted, and exit `1`; `:115` `--save`/`--save-path` `OSError` logs `ERROR` to stderr, alerts, and exits `1`.
- **`tools/verdict-analyzer.py` (`#4122`, 3 sites):** `:67` refuses with `ERROR`, alert, and exit `1` when neither a registry nor `--repos` is found; `:88` verdict parse/store failure logs `ERROR`, alerts, and aborts with exit `1`; `:119` missing template logs `ERROR` to stderr and alerts before returning `1`.
- **`tools/clean_transcript.py` (`#4032`, 3 sites):** `:235` `fix_merged_spaces()` raises `RuntimeError` when `wordninja` is absent; `:347` missing input logs `ERROR` to stderr, alerts, and exits `1`; `:364` `main()` entry-point handler catches read/write failures, logs `ERROR`, alerts, and exits `1`.
- **`tools/consolidate_logs.py` (`#4036`, 5 sites):** `:42` `read_jsonl()` raises `ValueError` naming file and line on malformed JSONL so shards are preserved; `:148` / `:153` temp fd close and temp unlink cleanup failures log `ERROR` and alert while letting the original error propagate; `:160` shard deletion failures log `ERROR`, alert, and raise; `:174` `main()` logs `ERROR`, alerts, and exits `1`.
- **`tools/speedrun_overlay.py` (`#4107`, 4 sites):** `:66` / `:69` `render()` raises `FileNotFoundError` / `OSError` / `ValueError` in non-watch mode; `:122` no attempts found logs `ERROR` to stderr, alerts, and exits `1`; `:141` `main()` entry-point handler catches unhandled exceptions, alerts, and exits `1`.
- **`tools/speedrun_summarize.py` (`#4110`, 3 sites):** `:109` missing repo logs `ERROR` to stderr, alerts, and exits `1`; `:113` missing `run-log.jsonl` logs `ERROR`, alerts, and exits `1`; `:131` `main()` entry-point handler catches unhandled exceptions, alerts, and exits `1`.
- **`tools/replay_run.py` (`#4093`, 4 sites):** `:162` missing final LLD logs `ERROR` and alerts; `:232` graph crash logs `ERROR` with traceback and alerts; `:368` no matched runs logs `ERROR` to stderr, alerts, and exits `1`; `:398` exits `1` (including `--markdown`) when any run crashed/lacked an LLD or all runs were skipped.
- **`tests/unit/test_reporting_tools_loud_failure_4128.py` (new):** 34 regression tests (one per site).
- **`tests/unit/test_factory_report.py`:** Updated `TestCli.test_missing_repo_is_an_error` for exit `1` and stderr output.
- **`tests/fixtures/loud_failure_baseline.json` & `tests/unit/test_loud_failure_check.py`:** Regenerated baseline removing 4 fixed sites (`113 -> 109`) and lowered `BASELINE_CEILING` to `109`.
- **`docs/audits/0908-loud-failure-sweep-ledger.md`:** Marked all 34 rows `FIXED` naming each issue and test.
