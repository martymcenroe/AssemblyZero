# Implementation report: batch D52 (issues 3189, 3190, 3192)

Branch `3189-d52-mine-verdict-patterns-label-dry-run-one-heading`, cut from
origin/main `be76b903` (the merge of batch D48, PR #5031, which did not touch
this batch's files). One source file, `tools/mine_verdict_patterns.py`; one
new test file, `tests/unit/test_mine_verdict_patterns_3189_3190_3192.py`; no
existing test edited. Built in the order's sequence: the tests first, then one
commit per issue: 3189, 3190, 3192.

Full unit suite: 17813 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed in 822.59s, exit 0 (`full-suite.txt`, rootdir the worktree, run by the lander after rebasing onto origin/main `65688c31`)

## Issue 3189: the uncategorized bucket is described by a constant label

A module constant beside `DEFAULT_COVERAGE_THRESHOLD`, with a `#:` comment
naming the issue:

```python
UNCATEGORIZED_DESCRIPTION = "Blocking issues no classifier matched"
```

`classify_issue`'s fallback now reads:

```python
        matches.append(("uncategorized", UNCATEGORIZED_DESCRIPTION))
```

where it held `text[:80]`. Each member's own text stays in the pattern's
examples (`f"{v.issue_id}: {issue_text[:120]}"`, unchanged). `mine_patterns`
is not edited: its `category_descriptions[category] = description` still
overwrites per verdict, but every description is now a fixed string, so it
writes the same value each time. The classifiers (`PATTERN_CLASSIFIERS` and
`classify_issue`'s matching loop) are not touched; they are issue 3188's
ground, left open for the operator's ruling. Whether any consumer reads the
description field was not traced beyond a fixed-string search of `tests/`,
`tools/`, `assemblyzero/`, `docs/standards/` and `docs/runbooks/`, which finds
`mine_verdict_patterns` only in the tool and its three test files.

## Issue 3190: --dry-run is honoured

`main` writes the report only when `--output` is given without `--dry-run`:

```python
    if args.output and not args.dry_run:
```

With `--dry-run --output PATH`, the report prints to stdout followed by one
line, `Dry run: report not written to PATH`, and no file is written. With
`--dry-run` alone the report prints as before. Exit 0 either way. The module
docstring's `--dry-run` line and the argparse help both now read `Print the
report to stdout and write no file, even with --output`; before, the docstring
said "without writing files" and the help said "(default behavior)". The one
known caller that passes `--dry-run`, `tests/unit/test_mine_verdict_patterns.py`
`test_runs_on_real_lineage`, passes it without `--output` and is unaffected.

## Issue 3192: each recommendation under one heading

A helper just before `format_report`:

```python
def _recommendation_section(suggested_rule: str) -> str:
```

returns `"already"` when the rule starts `Already`, `"not_fixable"` when it
starts `Not auto-fixable`, else `"candidate"`. The three list comprehensions
are replaced by one pass that files each pattern with a suggested rule under
exactly one of the three lists, and a pattern with no rule under none. The
headings, their order and the line formats are unchanged word for word.

The defect was live, not latent as the issue said when filed: since PR #4909
(issue 3193) `low_coverage` is counted from each verdict's coverage figure and
carries `_suggest_ponder_rule("low_coverage")`, which is `Not auto-fixable —
requires new test scenarios`, so two verdicts below 95% printed it under both
"Candidates for new Ponder rules" and "Requires human judgment (not
auto-fixable)" without any classifier repair. Test (g) observed this on the
untouched code. So it was fixed apart from issue 3188.

## Departures from the order

1. No `--apply` flag was added (the order's default 3, a reading of law rule
   16): without `--output` the tool writes nothing, so `--output PATH` is
   already the opt-in to its one write, a report to the path the caller
   names. The issue's own preferred fix, honouring `--dry-run`, is kept.
2. The recommendation kind is decided by the rule's opening words in one place
   (`_recommendation_section`), not by an enum on `Pattern` (the order's
   defaults 4 and 5): the prefix partition is the issue's own stated fix and
   the smaller change; the enum, the issue's remedy for the class of bug, was
   not built.
3. The new tests use neutral blocking-issue texts that no classifier matches
   (`Zebra quokka marmot placeholder text`, `Walrus okapi tapir sample
   wording`), never the real-corpus strings quoted in issues 3188 and 3189, so
   no test pins what the classifiers do or do not catch.
4. Tests (a) and (b) read the new constant as an attribute of the imported
   module, so before the change they failed with `AttributeError` rather than
   the `ImportError` the order predicted; a top-level import of the missing
   name would have stopped the whole file from collecting, guard (d)
   included.

## Not built

Issue 3188 (the classifiers). Issue 3191 (met by PR #4856; see the hand-back).
An enum on `Pattern`. A failure counter or a second "scanned" figure in the
report. Any change to how `mine_patterns` stores descriptions. No version bump
(stays 0.1.0).

## Found and filed

Issue 5033: the `req_references` classifier can never match, because its three
patterns hold the upper-case literal `REQ-` and `classify_issue` searches
lower-cased text with no case flag. It sits on issue 3188's ground, so it was
filed, not fixed.
