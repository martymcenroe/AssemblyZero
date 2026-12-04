# Implementation report: honest audit runner and live viewer (issues 3227, 3229, 3230, 3280)

Two tools changed, `tools/run_audit.py` and `tools/view_audit.py`. Nothing under `assemblyzero/` changed. Issue 3228, on the 0844 file name in the same tool, waits on an operator ruling and is not part of this change.

## 3227: audit 0836 reads only the repository's own .gitignore

`check_0836_gitignore_consistency` appended `repo_root.parent / ".gitignore"` to the repository's own file before testing the five mandatory patterns, so a pattern held only outside the repository, which does not travel with a clone, counted toward the repository's compliance.

- The parent read is gone, with its unreadable-file branch. The verdict comes from the repository's own `.gitignore` alone.
- A missing pattern's finding now says to add it to the repository's own `.gitignore`, because a pattern in a `.gitignore` outside the repository does not travel with a clone.
- The optional INFO finding the issue offered was not added: `format_markdown_report` prints no INFO finding anywhere, so it would not have been seen.

## 3229: the terminal summary counts every status, and a skip is never a pass

- The terminal summary prints all five counts on every run, for example `2 audit(s): 0 passed, 0 failed, 1 warned, 1 skipped, 0 errored.` `AUDIT_STATUSES` names the five.
- `All audits passed.` is printed only when nothing failed, warned or was skipped.
- A run with a skipped audit and no failure exits 3, prints `NOT VERIFIED: N audit(s) skipped (ids)` to stdout and a `WARNING:` line to stderr. A skip is not a failure, so it does not alert the operator.
- A run whose only problem is a warning still exits 0, and says `No audit failed; N audit(s) warned (ids).`
- In the report's summary table a skipped audit's cell reads `Not run: <reason>` instead of `Clean`.
- The module docstring lists the exit codes: 0, 1, 2 (a critical finding) and the new 3. No code in the repository reads the tool's exit code, so 3 breaks no caller.

## 3230: telemetry names the audited repository

- The `__main__` block opens `track_tool` with `_target_repo_name(sys.argv[1:])`, which resolves `--repo` exactly as `main` does. The argument parser moved to `_build_parser()` so that both use the same one.
- Telemetry stays at the entry point rather than inside `main`, so that unit tests calling `main()` record no telemetry and do not run `gh auth status` to label events.
- Found while writing the test: `sys.exit` inside the `with track_tool(...)` block raised `SystemExit`, which is not an `Exception`, so `track_tool` never emitted `tool.complete` or the duration. The block now stores the exit code and exits after it closes.
- The issue also records that a `--repo` pointing at an ordinary directory got a report on five audits. `main` now runs `git rev-parse --is-inside-work-tree` in the target and, unless it answers `true`, prints an ERROR naming the path and git's answer, alerts the operator and exits 1.

## 3280: the live viewer retries a partly written line

PR 4848 had already made an unparseable line loud. Two defects remained in `_read_new_lines`.

- A partly written last line, the ordinary case while the writer is mid-append, raised an error and stopped the viewer. The file is now read in binary from a byte offset. A line with no newline yet is left unread and its start offset is returned, so the next poll retries it from there. A complete line that does not parse still raises, as PR 4848 made it.
- The `line N` in the error counted from the seek offset. `_parse_live_entry` now takes the line's byte offset and, only when it raises, counts the newlines before that offset, so the number is counted from the start of the file.
- The watchdog and polling paths already shared `_read_new_lines`, so both get the retry.
