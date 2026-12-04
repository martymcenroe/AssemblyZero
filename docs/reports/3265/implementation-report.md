# Implementation report: issues 3265, 3266, 3268 and 3269

Batch D11, branch `3265-transcript-and-docrefs`, cut from `origin/main` at `1b814f19`. Each issue was checked against that commit before editing; all four defects were still present.

## 3265: the spinner patterns deleted one-word operator answers

`tools/transcript_filters.py`, the three patterns of group 1:

- The prompt glyph `❯` is gone from the leading character class of all three. It marks an operator turn, so it is evidence that a line is content.
- The verb-alone pattern now requires its `…` (`…?` became `…`). A spinner line carries the ellipsis; `Proceed` and `Approved` do not.

The cost is that a spinner verb printed without its ellipsis and without a timing tail is no longer removed by this pattern. The issue proposed that trade, and an operator word is worth more than a chrome line.

## 3266: unanchored patterns deleted whole operator sentences

`is_garbage` still matches with `search`; the patterns whose text is ordinary English are now anchored:

- 54, "Running in the background": anchored at both ends, after any chrome glyphs, with an optional trailing parenthetical hint such as "(↓ to manage)".
- 69, "Waiting for task": anchored to the line start after chrome glyphs, as the issue proposed.
- 6, "Do you want to proceed?": not in the issue's list, but ordinary English in the same shape, so anchored to the line start after whitespace or a box rule. The issue said its list might be incomplete; every unanchored pattern was read, and the rest carry a glyph, a `·` separator, a merged token or a key name that ordinary prose does not contain.

The module docstring now states both rules: a whole-line pattern is anchored, and `❯` is never in a chrome class. A test pins the reviewed set of unanchored patterns, so a new one fails until it has been read against the rule.

## 3268 and 3269: one matcher for the scan and --apply

`tools/update-doc-refs.py`:

- `rewrite_references` is the one matcher. It makes a single `re.sub` pass over the whole text with one alternation over every key, longest first, and resolves each match with a lookup. `re.sub` never rescans its own output, so a replacement cannot cascade, and map order no longer matters.
- A key directly after a destination prefix (`AssemblyZero:audits/` and the rest, taken from the map's values) is already migrated and is never matched. That makes a second run a no-op and keeps the three self-referential keys (`0800-audit-index`, `0899-meta-audit`, `0900-runbook-index`). They are not no-ops: they migrate the `docs/` path form of a file whose number did not change.
- A key must also end the file name (`(?![\w-])`), which enforces the map's own rule that keys are full file names.
- `find_references` returns the matcher's record of what it rewrote, so the scan is exactly the work list and the preview: one entry per reference, with its line. `apply_fixes` writes the matcher's output and returns the same count. `main` still drives `--apply` from the scan's file list, which is now accurate.
- The bare `KEY.md` form, reported but never fixed before, now has a fixer. A bare `KEY` with neither `docs/` nor `.md` is not reported and not rewritten.
- Markdown links and inline code spans are consumed whole, one line at a time, so a code span pairs its own backticks and the text between two spans is never read as a span.

Behaviour that changed beyond the two issues, all from the single matcher: a `docs/KEY` inside parentheses is now fixed (the old apply refused it while the old scan reported it); a code span with the key after other text is now reported (the old scan missed it while the old apply rewrote it); a key that is only the head of a longer file name is no longer matched.

## Follow-up

The fixes protect a line that carries `❯`. A continuation line of an operator turn carries no glyph, and some of them (`Wait`, `Proceed`, `Merged 3 PRs today`) are still deleted by patterns that exist for real chrome. A line-local pattern cannot tell them apart, so the fix belongs in `tools/clean_transcript.py`. Filed as #4921.

## Files

- `tools/transcript_filters.py`
- `tools/update-doc-refs.py`
- `tests/unit/test_transcript_filters_3265_3266.py` (new)
- `tests/unit/test_update_doc_refs_3268_3269.py` (new)
