# Implementation report: batch D59 (issues 3125, 3126, 3127, 3128)

Built from origin/main `eabaa004` (PR #5055, D57) in worktree `AssemblyZero-3125`,
branch `3125-d59-sweep-rows-and-telemetry-backfill`, to work order D59.

## What changed

### Issue 3125: the sweep has a pattern for every row the issue listed

`tools/banned_command_sweep.py`, `BANNED_PATTERNS`:

- The comment above the dict says the entries are one per row of the
  banned-commands table as #3125 listed it, that the law's full table now
  lives outside this repository, and that nothing here checks the two
  against each other yet.
- `git clean -fd` (name kept): the pattern now matches a force flag in any
  order, joined or separate (`-fd`, `-fdx`, `-xdf`, `-dfx`, `-d -f`), or
  `--force`, and never the dry run `-n` or `-nd`.
- Twelve entries added, each an `re.compile` like its neighbours:
  `rm -rf / rm -f`, `rmdir /s`, `git checkout -- <path> / .`, `git restore`,
  `dd if=/of=`, `mkfs`, `shred`, `format <drive>:`, `git clone over SSH`,
  `gh pr review --approve`, `gh pr merge --auto`. The order's suggested
  pattern was used for each, except `git restore` (departure 6 below).

### Issue 3126: three weak words no longer suppress an instruction

`GUARD_MARKERS` loses `instead of`, `without` and `avoid`, and nothing else.
`classify_line` and its previous-line lookback are unchanged.

### Issue 3127: the telemetry backfill previews by default and is idempotent

`tools/backfill_telemetry.py`:

- The usage block shows the bare command as the preview (the default) and
  `--apply` as the write.
- `main` gains `--apply` (`store_true`, help `Write the events to DynamoDB
  (default: preview only)`) in a mutually exclusive group with `--dry-run`,
  which is kept and now means the default. `_run_backfill` previews unless
  `args.apply` is set, and the preview ends with a line saying nothing was
  written and to re-run with `--apply` to write.
- New helper `_stable_sk(timestamp, source, file_name, lineno, line)` returns
  `EVENT#<timestamp>#<digest>`, the digest the first 12 hex characters of the
  SHA-256 of the source tag, file name, line number and stripped line joined
  by newlines. The three parsers call it where each built the key from
  `uuid4`, passing the source tag from the event's own `metadata.source`
  (set a few lines earlier by the same parser), the file's name, the line
  number and the line. `import uuid` is gone (those were its only three
  uses); `import hashlib` is added.
- `tests/unit/test_backfill_tools_loud_failure_4662.py`: the two tests that
  exercise the write path (505 and 525) call `main(["--apply"])`.

### Issue 3128: a record with no timestamp stops the run

`parse_friction_logs` and `parse_workflow_logs` each gain an `else:` on the
existing `if ts_str:` that raises `ValueError("missing timestamp in friction
log <file>:<line>")` (workflow: `in workflow log`). The fourteen-line blocks
under each `if` are unchanged. `main` already turns the error into exit 1, an
`ERROR:` line and one alert, and the run writes nothing.

## Departures and decisions

1. Default 1 (#3125): the issue's interactive-prompt row (`read -s`,
   `stty`) is left out. The current law prescribes a no-echo `read -rs`
   script that the operator runs to enter a secret, so a pattern would flag
   the prescribed recipe.
2. Default 2 (#3125): rows the law gained after the issue was written (every
   `git checkout`, every `git clean`, `--auto` outside `gh pr merge`,
   `--watch`, `--fill`, `echo`, `printf`) are not added. Follow-up A.
3. Default 3 (#3125 requirement 3): no check of the token list against the
   law's table. The law's full table lives outside this repository and tests
   here read no other repository; the comment above `BANNED_PATTERNS` says so.
   Follow-up A.
4. Default 4 (#3125): `git clean` matches only with a force flag, in any
   order, joined or separate, or `--force`. `git clean -n` and `git clean -nd`
   are dry runs that delete nothing and stay unmatched. The name
   `git clean -fd` is kept, so the existing JSON test is unchanged.
5. Default 5 (#3125): `git restore --staged <path>` (unstage only),
   `git checkout <branch>` and `git checkout -b` are not matched; they
   discard no working-tree edit.
6. Builder's departure (#3125): the `git restore` pattern has a second
   alternative beyond the order's suggestion, so
   `git restore --staged --worktree <path>`, which does discard working-tree
   edits, is a finding; one must-match line was added for it. Every
   must-match and must-not-match line in the order is tested as given.
7. Default 6 (#3125): the new entries are `re.compile` patterns like the nine
   beside them; the dict's declared type and `scan_file`'s `pattern.search`
   require it. No other `re` is added.
8. Default 7 (#3126): exactly `without`, `avoid` and `instead of` are
   removed. `rather than` stays, with the same weakness; follow-up B. The
   previous-line lookback stays.
9. Default 8 (#3125, #3126): neither the widened sweep nor the two marker
   sets were run over the fleet; other repositories are out of bounds for
   this batch. The #3126 measurement stands as its comment of 2026-09-07
   recorded it. Follow-up C.
10. Default 9 (#3127): `--apply` is the opt-in; `--dry-run` stays accepted
    and means the default, so an old command line still previews; both
    together are an argparse usage error (exit 2). No typed-confirmation
    gate: the tool holds no banned command, so it is law rule 16's `--apply`
    tier.
11. Default 10 (#3127): `sk` keeps its `EVENT#<timestamp>#<12 hex>` shape;
    the 12 hex characters come from the source tag, file name, line number
    and line text, so a re-run overwrites each item. A log file renamed
    between runs gives new keys.
12. Default 11 (#3127 requirement 3): a non-zero exit when a write fails was
    met before this batch by #4665 (the first failed `put_item` prints
    `ERROR:`, alerts and raises; `main` returns 1). Not rebuilt.
13. #3128's unparseable-timestamp case was met before this batch by #4665:
    all three parsers raise on an invalid timestamp. Not rebuilt.
14. Default 12 (#3128): a missing or empty timestamp raises `ValueError`
    naming the file and line; the run stops with exit 1 and one alert, and
    nothing is relocated or dropped. This departs from the issue's `continue`
    and dropped count, following the later loud-failure ruling the code
    already carries.
15. The backfill tests replace the emitter's `detect_github_user` with a
    function returning a fixed name: it runs `gh auth status`, which reaches
    GitHub. Nothing else in the emitter is patched.
16. Tests (l) and (o) write the two-line usage log at the path the backfill
    itself passes to `parse_usage_log` under the test's `HOME`, through a
    pass-through wrapper that then runs the real parser on that file. The
    test asserts the path's folder is the test's `HOME`.
17. Test (j)'s `--apply --dry-run` case passed against the untouched code,
    because argparse also refuses an unknown `--apply` with exit 2. It now
    also asserts argparse's mutual-exclusion message, and fails without the
    change.
18. Follow-ups for the lander to file (default 13), naming no other
    repository: (A) the sweep's token list is checked against nothing, and
    the rows the law gained after #3125 have no pattern; (B) `rather than`
    in `GUARD_MARKERS` suppresses instructions as #3126's three did; (C) run
    the widened sweep, with the old and new marker sets, over the fleet and
    act on any finding or difference; (D) count whether the live telemetry
    table already holds duplicate backfill events.
19. No version bump (0.1.0).

## Verification

Full unit suite: 17999 passed, 66 skipped, 7 deselected, 6 xfailed, 0 failed, on head `f8e7174c` rebased onto origin/main `f5f381fd`, rootdir the worktree (`full-suite.txt`).

Targeted tests (the four new files and every existing test the order names,
whole files): 220 passed (`targeted.txt`); the two backfill test files rerun
after the ruff fix, 12 passed (`after-ruff-fix.txt`). The three audit tests:
108 passed (`audits.txt`). `ruff check` on the seven touched files: clean
(`ruff-branch-2.txt`); origin/main's copies of the three existing touched
files: clean (`ruff-main.txt`). The first ruff run found three findings in
this batch's new tests (two unused `noqa`, one string join), fixed in their
own commit. Logs are in `data/scratch-2026-12-04-d59/`.
