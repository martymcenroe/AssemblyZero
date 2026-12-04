# Implementation report: N9 cleanup helpers (batch D27)

Issues: #3018, #3019, #3020, #3022. One file changed in code:
`assemblyzero/workflows/testing/nodes/cleanup_helpers.py`. Built on origin/main
`b582b27b`; every line number in the work order (written at `d98db6a3`) was
re-read on that tip and still matched, because neither commit since touched
this file.

## #3020: the learning summary is written as UTF-8

`write_learning_summary` called `summary_path.write_text(content)`, so the file
took the locale's codepage while the same module reads its inputs as UTF-8.
It now passes `encoding="utf-8"`.

The sweep the issue asked for is a guard test, not a grep: it walks every `.py`
under `assemblyzero/workflows` with `ast`, finds each call whose function is an
attribute named `write_text`, and fails on any that names no encoding. On the
live tip it found exactly one, `cleanup_helpers.py:611`, the line this batch
fixes. The nine lines a text search shows are the first lines of multi-line
calls whose `encoding="utf-8"` sits on a later line, plus one comment. An
encoding counts when it is the `encoding=` keyword or the second positional
argument (`Path.write_text`'s own order). A call that passes `**kwargs` hides
its encoding, so the guard reports it; none exists today.

Seen and left alone, outside the issue's words:
`assemblyzero/workflows/testing/framework_detector.py:341` opens a file for
READING with no encoding. A follow-up issue records it.

## #3022: whether the branch exists is an exit code, not git's prose

`delete_local_branch` ran `git branch -d` first and, when it failed, decided
"already deleted" by looking for git's English message in stderr. git
translates that message, so the decision depended on the locale.

It now asks first, outside any exception handler:
`git -C <repo> rev-parse --verify --quiet refs/heads/<branch>`.

- Exit 1: the branch does not exist. It logs and returns `False`; no delete
  runs.
- Exit 0: `git branch -d` runs with `check=True`. Its handler only reports the
  failure loudly and re-raises, so an unmerged branch is never read as gone.
- Any other exit: reported loudly and raised as `CalledProcessError`. Outside a
  repository `rev-parse` exits 128, not 1; the issue's `!= 0` would have read a
  missing repository as a deleted branch.

The `-d` (never `-D`) rule stands, as do the signature and the
`True`/`False`/raise contract the two callers (`cleanup.py:159`,
`orchestrator/stages.py:2647`) rely on. The issue's third requirement had
already been met by PR #4428 (#3585), which narrowed the prose match to this
branch's own "not found" line; that line is now gone with the rest of the
prose test.

## #3018: an artifact with no coverage figure is "not measured"

What PR #4428 left was the no-match case: an artifact whose text matched
neither coverage pattern was recorded as `0.0`, so two such artifacts in a row
read as a stall at 0%.

- `IterationSnapshot.coverage_pct` is `float | None`; `None` means no figure
  was found. A figure that is found keeps its number, and one that is found
  but does not parse still raises `LineageReadError`.
- `detect_stall` compares adjacent snapshots only, and skips a pair when either
  side is `None`. Two equal measurements are still a stall.
- `render_learning_summary` prints the em dash it already uses for an empty
  cell, instead of `0.0%` or `None%`.

The issue's "stronger form", routing these files through `read_coverage` in
`coverage_report.py`, overlaps #3011, which is not in this batch, and is left
out.

## #3019: iterations in numeric order; LLM exchanges are not iterations

The issue's first requirement, "group the matching files by the audit
filename's number", cannot be built as written: `next_file_number`
(`testing/audit.py`) gives every artifact its own number, so each group would
hold one file. N5 writes exactly one `green-phase.txt` per run
(`verify_phases.py`), and nothing in `testing/` writes an artifact with
`coverage` in its name, so one round never wrote two matching files.

The over-count that does happen is elsewhere: the name test also matched the
per-file prompt and response artifacts of any source file whose name contains
`coverage`, such as the `check_coverage.py` exchanges in real lineage. Three of
them reach the `>= 3` "high iteration count" recommendation on their own.

Decision (the reversible default the work order gave):

1. `iteration` stays an ordinal in sorted order. It is not taken from the file
   number: an existing test pins `iteration == 1` for `052-green-phase.txt`.
2. Files sort by the numeric value of the digits before the first `-`;
   unprefixed files come after every prefixed one, then by name. One helper,
   `_lineage_order`, serves both `extract_iteration_data` and the Key
   Artifacts listing, so `10-` follows `2-` in both.
3. A file whose name after its `NNN-` prefix starts `prompt-` or `response-` is
   an LLM exchange, not a round, and is skipped.

The narrowing was checked against every lineage directory under
`docs/lineage/`: every file there with `coverage` in its name is a prompt or
response artifact, and every `green-phase` file not named `NNN-green-phase.txt`
is one too. So the change drops only LLM exchanges. No existing test names a
coverage file or a prompt/response artifact. The field is not renamed:
"Total Iterations" is Format Version 1.0 output.

## Left as it was

Lines 469-472 (the "Coverage target not met" entry) belong to #4971 and are
unchanged.
