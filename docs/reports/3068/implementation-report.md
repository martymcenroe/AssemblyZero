# Implementation report: batch D43 (issues 3068, 3069, 3070)

N8's wiki page and runbook. Three source files changed:
`assemblyzero/workflows/testing/templates/wiki_page.py`,
`assemblyzero/workflows/testing/templates/runbook.py` and
`assemblyzero/workflows/testing/nodes/document.py`. One new test file,
`tests/unit/test_n8_wiki_lld_link_filename_sidebar_3068_3069_3070.py`. No
existing test edited. Base: origin/main `4d0e9b19`.

Full unit suite: SUITE_PENDING.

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
