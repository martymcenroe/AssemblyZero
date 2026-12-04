# Implementation report: batch D43 (issues 3068, 3069, 3070)

N8's wiki page and runbook. Three source files changed:
`assemblyzero/workflows/testing/templates/wiki_page.py`,
`assemblyzero/workflows/testing/templates/runbook.py` and
`assemblyzero/workflows/testing/nodes/document.py`. One new test file,
`tests/unit/test_n8_wiki_lld_link_filename_sidebar_3068_3069_3070.py`. No
existing test edited. Base: origin/main `4d0e9b19`.

Full unit suite: 17641 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed (in 658.12s), run once on the branch rebased onto origin/main `6c88d9d5`; log `data/scratch-2026-12-04-d43/full-suite.txt` in the primary checkout.

## Issue 3069: the wiki filename cannot be empty

`generate_wiki_page` built `wiki/{filename}.md` from whatever survived
`re.sub(r"[^a-zA-Z0-9-]", "", ...)`, with no check. A non-Latin title wrote
`wiki/.md`, and the sidebar then linked `.md` (the stem Python 3.12+ gives
for `wiki/.md`).

Change (`wiki_page.py`, after the existing `re.sub`): runs of hyphens are
collapsed to one and stripped from both ends; a name with nothing left
becomes `Feature-{issue_number}`. The page title (`# {feature_name}`) still
carries the original name. The directory is still made before the name is
computed, as before.

Default chosen: the fallback is `Feature-{issue_number}`, not the issue's
`Issue-{issue_number}`. The issue says its fallback is "the same fallback
`extract_feature_name` already uses", and that function's fallback is
`Feature-{issue_number}` (`nodes/document.py` line 182), so the two agree
only with `Feature-`.

Measured, not as the issue said: `"— (draft) —"` does not sanitize to
nothing (the letters survive: today it gives `-draft-.md`, after the change
`draft.md`), and `"— draft —"` gives `-draft-.md` today, not `--draft--.md`.
A punctuation-only title such as `"— (!) —"` gives `--.md` today and
`Feature-<N>.md` after. Whether a real run ever wrote `wiki/.md` was not
measured (the issue says so too).

## Issue 3070: the sidebar dedup matches a link

`update_wiki_sidebar` called a page already listed when its name appeared
anywhere in `_Sidebar.md` (`if page_name in sidebar_content`), so a page
`Gauge` beside `BoostGauge`, or named in a line of prose, was never linked.

Change (`wiki_page.py`, the dedup test only): the page is listed only when
the sidebar holds a markdown link whose target is the page name,
`re.search(rf"\]\(\s*{re.escape(page_name)}\s*\)", sidebar_content)`: the
issue's own pattern, matching the `- [{display_name}]({page_name})` link the
function writes. The file already imported and used `re`. The return stays
`False` on a match; nothing else in the function changes.

Already met at the tip, not rebuilt: the two outcomes the issue said
`False` conflated are separate. `update_wiki_sidebar` returns `None` when
there is no `_Sidebar.md` (`wiki_page.py` lines 196-197) and `False` only
for an already-listed page, and N8 prints one line for each of the three
outcomes (`nodes/document.py` lines 374-382). Pinned by
`tests/unit/test_wiki_page_template_loud_failure.py` lines 57-84 and
`tests/unit/test_document_loud_failure.py` lines 127-136.

Default chosen, not built: the issue's four string literals
(`"updated"`, `"already-listed"`, `"no-sidebar"`, `"section-appended"`).
`True`/`False`/`None` is pinned by the existing tests and by N8's
`if sidebar_updated: ... elif sidebar_updated is None: ... else:`, and the
fourth value (the section is missing and one is appended) is a refinement
nobody asked to act on.

## Issue 3068: the wiki page and the runbook link the LLD from state

Both generators wrote the LLD link from the issue number:
`- [LLD](../docs/lld/active/LLD-{issue_number:03d}.md)` in the wiki page and
`- [LLD-{issue_number:03d}](../lld/active/LLD-{issue_number:03d}.md)` in the
runbook (the second site, from the issue's comment). Neither function took
a path, and N8 passed none.

Change:

- `wiki_page.py`: a new function `lld_link_target(lld_path, repo_root,
  from_dir)` returns the path from the written file's directory to the LLD,
  in posix form (`os.path.relpath`, then `\` to `/`). An absolute path under
  `repo_root` is made relative to it first; a relative path is taken as
  repository-relative; an empty path, or an absolute path outside
  `repo_root`, returns "" (tested with `Path.is_relative_to`; the project
  requires Python 3.12, so it exists; no `try`/`except`).
- `generate_wiki_page(..., lld_path: str = "")` and
  `generate_runbook(..., implementation_files=None, lld_path: str = "")`: a
  new keyword parameter at the end, defaulting to empty, so every existing
  call and test is unchanged. Each writes its LLD line only when
  `lld_link_target` returns a target, and nothing in its place otherwise.
  The wiki line is `- [LLD](<target>)`; the runbook keeps its label,
  `- [LLD-NNN](<target>)`. For `docs/lld/active/LLD-007.md` the wiki target
  is `../docs/lld/active/LLD-007.md` and the runbook's is
  `../lld/active/LLD-007.md`: the same rule, from `wiki/` and from
  `docs/runbooks/`. `runbook.py` imports the function from `wiki_page.py`
  so the two cannot drift.
- `nodes/document.py`: both calls pass `lld_path=state.get("original_lld_path", "")`.
  Nothing else in `document()` changes.

Premise corrected: the issue's "N7 has already archived that file out of
`active/`" holds for `state["lld_path"]`, which in this workflow is the
SPEC (`nodes/load_lld.py` lines 1776-1783 and their comment; the issue
itself flagged this as not established). N7 archives `lld_path` and the two
reports (`nodes/finalize.py` lines 157-164), never `original_lld_path`,
which holds the canonical LLD (`state.py` line 162;
`nodes/completeness_gate.py` line 97 already reads it first). So the link is
built from `original_lld_path`, a file N7 does not move.

Defaults chosen:

- The path is `state["original_lld_path"]` only. `lld_path` (the spec) is
  not a fallback: a link labelled LLD to a spec that N7 archives would be
  the defect the issue describes. An empty `original_lld_path` (as in an
  issue-only run, where `lld_path` is `issue-only:#N`) writes no LLD line.
- An absolute path outside `repo_root` (the `original_repo_root` copy at
  `nodes/load_lld.py` lines 1579-1582 can be outside the checkout) writes
  no LLD line rather than a link that leaves the repository.

Not built, the operator's: whether the generated link should name `done/`
or N8 should run before N7 (the issue's own last question). It needs a
ruling and a graph change; with `original_lld_path` the LLD is not archived
by N7, so the link written now stays valid either way.

## Gate registry and baselines

No `return` that halts, no `raise` and no `except` was added to or removed
from `wiki_page.py`, `runbook.py` or `document()`. `assemblyzero/core/gate_registry.py`,
`tests/fixtures/fail_open_baseline.json` and
`tests/fixtures/loud_failure_baseline.json` are unchanged; the three audit
tests pass (test report).

## Outside the three issues

`templates/runbook.py`'s own filename sanitizer (lower-case,
`re.sub(r"[^a-z0-9-]", "", ...)`, written as `{runbook_num:04d}-{filename}.md`)
has the same empty-name shape as issue 3069: a name that sanitizes to
nothing writes `0003-.md`. Not in these three issues and not changed here;
see #5015. The runbook's `verify` table cells (#3071) are not changed
either.

## Version

No version change: the package stays at 0.1.0, as in earlier batches.
