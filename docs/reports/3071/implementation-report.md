# Implementation report: batch D47 (issues 3071, 3074, 5015)

Branch `3071-d47-n8-runbook-blank-cells-filename-cp-pair-one-number`, cut
from origin/main `199d6f34` (the merge of batch D44, PR #5023). Built in the
order's sequence, one commit per issue: 5015, then 3071, then 3074.

Full unit suite: 17734 passed, 66 skipped, 7 deselected, 6 xfailed, 0 failed, exit 0, in 1260.07s (`full-suite.txt`, rootdir the worktree).

## Issue 5015: the runbook filename is never empty

`assemblyzero/workflows/testing/templates/runbook.py`, in `generate_runbook`
after the existing sanitizer: runs of hyphens collapse to one, hyphens are
stripped from the ends, and a stem with nothing left becomes
`feature-<issue>`.

Default chosen: a fallback stem, not a named error. It is the wiki page's
rule from issue 3069 (`templates/wiki_page.py`), lower-cased because every
runbook stem is lower-case; `feature-<issue>` is `extract_feature_name`'s own
fallback (`nodes/document.py`). A raise would stop N8 over a title. No shared
helper with `wiki_page.py`: the wiki keeps case and the runbook lower-cases.

An ordinary name gives the filename it gave before: `"Gauge Skin Loader"`
writes `0907-gauge-skin-loader.md`.

## Issue 3071: the runbook tables invent no command, check or result

`assemblyzero/workflows/testing/templates/runbook.py`, the Prerequisites and
Verification tables of `generate_runbook`:

- Each table has one italic line above its header, then a blank line:
  - Prerequisites: `*The LLD gives no check for these prerequisites; fill in each Check cell.*`
  - Verification: `*The LLD gives no command or expected result for these checks; fill in each Command and Expected cell.*`
- A prerequisite row is `| <prerequisite> |  |`: the Check cell is empty,
  where it held `` `verify` ``.
- A verification row is `| <check> |  |  |`: the Command and Expected cells
  are empty, where they held `` `verify` `` and `Pass`.
- A check is cut at 60 characters, with `...` only when it was cut, the
  issue's own code. It was cut at 30 with `...` always.

Defaults chosen: empty cells under a note, not a dropped Command column (the
issue's preferred form); cut width 60, as the issue's code gives it;
prerequisite text is not cut, as before.

Already met at the base, nothing built: requirement 4 (the fallback branches
are gone) and requirement 5 (`generate_runbook` raises `ValueError` after an
ERROR line when the LLD lacks prerequisites, procedure or verification, so no
placeholder runbook is written), both by issue 3585, pinned by
`tests/unit/test_runbook_template_loud_failure.py`.

Left as they are: the Troubleshooting line `*Document common issues and
resolutions here.*` (italic prose that says what it is; no requirement names
it), the Revision History line, and the dead issue URL (issue 3024).

## Issue 3074: a c/p pair takes one number

- `assemblyzero/workflows/testing/templates/cp_docs.py`: `generate_cli_doc`
  and `generate_prompt_doc` each take a required keyword-only `doc_num: int`
  after `implementation_files`, documented as the pair's shared number taken
  once by the caller. Each generator's own `get_next_doc_number(skills_dir)`
  call is removed; the rest of each body already used `doc_num`, so every
  cross-link now names the sibling written.
- `assemblyzero/workflows/testing/nodes/document.py`: inside the existing
  `try` of the c/p step, before `generate_cli_doc`, the number is taken once
  with `get_next_doc_number(repo_root / "docs" / "skills")` and passed as
  `doc_num=doc_num` to both generators. A failure there is the existing
  named failure for the c/p docs.
- `assemblyzero/workflows/testing/templates/__init__.py`: exports
  `get_next_doc_number` beside the two generators.

Defaults chosen: the number is taken in `document.py`, the issue's own
arrangement; `doc_num` is keyword-only with no default, so no caller can
leave the number to the generator; no wrapper function.

Not built: repair or enumeration of the c/p pairs already in `docs/skills/`
(the issue says how many exist is not established).

## Departures from the work order

1. Issue 5015: collapsing runs of hyphens changes the filename of a feature name with a run of hyphens or spaces (`"a   b"` was written as `0907-a---b.md`, now `0907-a-b.md`), as issue 3069 did for the wiki page. No existing test pinned such a runbook name.
2. Issue 3071: two existing pins changed with the output, each as strict as before: `tests/unit/test_runbook_template_loud_failure.py` line 74 now pins `| Python 3.11+ |  |` and `tests/unit/test_testing_workflow.py` line 4292 now pins `| Docker running |  |`, where each pinned `` `verify` `` in the Check cell.
3. Issue 3074: four existing direct callers in tests now pass `doc_num=907` (what `get_next_doc_number` gives an empty directory), with their assertions unchanged: three in `tests/unit/test_testing_workflow.py` (`test_generate_cli_doc`, `test_generate_prompt_doc`, `test_cp_docs_cli_extracts_commands`) and the `_generate` helper of `tests/unit/test_cp_docs_template_loud_failure.py`. The order's Decisions item 4 says "six call sites"; its Files section names these four, and four is what exists and what changed.
## Not built

A shared filename sanitizer for the wiki page and the runbook. Dropping the
Command column. Any change to Troubleshooting, Revision History or the issue
URL (issue 3024). Repair or enumeration of the c/p pairs and runbooks already
written. Everything in issue 3075 (ordered separately).
