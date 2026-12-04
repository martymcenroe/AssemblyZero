# Implementation report: issues 4439, 4921 and 4924

Batch D15, branch `4439-issue-sweep-transcript-gate`, cut from `origin/main` at `b37e6861`. Each issue was checked against that commit before editing; all three defects were present.

## 4921: the transcript cleaner deleted an operator turn's continuation lines

`tools/clean_transcript.py`:

- The turn boundary `extract_user_input` used inline is now one module constant, `TURN_END_PREFIXES`, and one function, `continues_operator_turn`. A turn opens at a `❯` line and runs until a blank line or a line starting with one of the prefixes: the assistant's `●`, a tool call such as `Bash(`, tool output `⎿`, a box character, `plugin:` or `Error:`. The spinner glyphs `·`, `✶`, `✻`, `✽` and `✢` are added to the list: nobody types them, and without them a spinner repaint printed straight after the operator's line would now be kept as part of the turn.
- Pass 1 of `clean_transcript` tracks the turn with that same function. A `❯` line is still judged by `is_garbage`, and opens a turn only when it is kept, so a permission-menu line such as `❯ 1. Yes` opens none. A continuation line inside a turn is kept without being judged. Every other line is judged as before.

The continuation lines therefore reach both `.clean` and `.user`, which is built from the lines pass 1 keeps. `tools/transcript_filters.py` is unchanged: the issue showed that no pattern change can tell `Wait` the chrome from `Wait` the operator, and only the line's place can.

## 4924: the test gate passed a critical skip whose Status was not a verdict

`tools/test_gate/auditor.py`:

- `STATUSES` (`VERIFIED`, `UNVERIFIED`, `EXPECTED`) and `VERDICTS` (`VERIFIED`, `EXPECTED`) are module constants.
- `validate_audit` counts a critical skip as unverified unless its matched entry's Status is a verdict. A Status outside the three documented values is named on stderr with the entry and the test, so the person sees which word was refused.
- A non-critical skip's Status is still not adjudicated.

`tools/test-gate.py` says "have a Status that is not VERIFIED or EXPECTED" where it said "have UNVERIFIED status"; `tools/test_gate/models.py` updates the matching comment.

The issue said a blank Status is refused by the parser with `ValueError`. It is not: `_TABLE_ROW` lets the Status group take a single space, so the row parses with Status `''`, and on `b37e6861` that passed a critical skip with exit 0. The new test `test_a_blank_status_parses_and_fails_the_gate` was run against main's `auditor.py` and failed that way. The fix above covers it: `''` is not a verdict and is named as `Status ''`.

## 4439: nothing compared open issues with main

New tool `tools/open_issues_vs_main.py`, read-only:

- It lists every open issue with one `gh issue list --repo <repo> --state open --json number,title,body` call. When the count returned reaches `--limit` (default 5000), it stops with exit 1 rather than judge a list that may be cut short.
- It splits each body on backtick fences and backticks as plain strings, with no regular expression (R3). A span with no whitespace and a known file suffix is a file name, with any `:line` or `::test` tail cut. Fence lines, and the other inline spans of at least 8 characters, are the quoted code.
- A named file resolves at the checkout's `HEAD` by exact path, then by a trailing part of an absolute or worktree path, then by a bare name that is unique at `HEAD`. A repository-relative path that is missing at `HEAD` but appears in `git log` is gone.
- Three groups (R2): names a file that is gone; quotes code that has mostly changed (fewer than half of the quoted lines appear in the named files at `HEAD`, compared with whitespace collapsed); quotes code that still stands. An issue that names no file at `HEAD`, or quotes nothing, is counted on a "Not judged" line.
- The first line names the `HEAD` commit and the checkout (R4). The tool closes, comments on and edits nothing; its last line says so.
- A failed `git` or `gh` call is printed as `ERROR`, alerted through `alert_operator`, and exits 1.

R5: the sweep's closing procedure is the header of `docs/audits/0908-loud-failure-sweep-ledger.md`, the loud-failure sweep's ledger, which records how the sweep works. `docs/runbooks/` holds no sweep runbook. A "Closing a batch" paragraph there now runs the tool after each sweep batch merges and says to close only what reading proves fixed.

## Not changed

`tools/transcript_filters.py` (see 4921 above). No package version: the change is to tools, not to a distributable package's behaviour.
