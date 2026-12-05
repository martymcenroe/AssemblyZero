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

DRAFT_3127

### Issue 3128: a record with no timestamp stops the run

DRAFT_3128

## Departures and decisions

DRAFT_DEPARTURES

## Verification

Full unit suite: SUITE_PENDING.

DRAFT_VERIFICATION
