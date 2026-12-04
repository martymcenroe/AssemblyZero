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
