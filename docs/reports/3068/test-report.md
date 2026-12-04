# Test report: batch D43 (issues 3068, 3069, 3070)

Every new test calls the real generators `generate_wiki_page`,
`generate_runbook` and `update_wiki_sidebar` on real files in pytest's
`tmp_path`. No mock, no model, no live GitHub. Logs are kept in the batch's
scratch folder (`data/scratch-2026-12-04-d43/` in the primary checkout).

Full unit suite: SUITE_PENDING.

## New test file

`tests/unit/test_n8_wiki_lld_link_filename_sidebar_3068_3069_3070.py`.

Run against the untouched code (`new-tests-before.txt`): 19 failed, 5
passed. The five that pass before the change are the ones the order expects
to: the two ordinary names, the already-linked page, the link with spaces
inside its parentheses and the missing sidebar.

Issue 3069, the filename (8 tests, `step1-3069-after.txt`: 8 passed):

- (a) `"性能ゲージ"` writes `wiki/Feature-7.md` and no `wiki/.md` (before:
  `wiki/.md`).
- (b) `"— (!) —"` writes `wiki/Feature-7.md` and nothing else in `wiki/`
  (before: `wiki/--.md`).
- (c) `"— draft —"` and `"— (draft) —"` both write `wiki/draft.md`
  (before: `wiki/-draft-.md` for both).
- (d) `"a   b  c"` writes `wiki/a-b-c.md` (before: `wiki/a---b--c.md`).
- (e) `"Test Feature"` and `"Dir/Sub Name"` write `Test-Feature.md` and
  `Dir-Sub-Name.md`, with the page title unchanged (pass before and after).
- (f) a sanitized-empty name, then `update_wiki_sidebar` with a sidebar
  present, adds `- [Feature 7](Feature-7)` and no `](.md)` or `]()` (before:
  `- [.md](.md)`).

Existing files run unchanged after the change
(`step1-3069-existing.txt`): `tests/unit/test_wiki_page_template_loud_failure.py`
and `tests/unit/test_testing_workflow.py`, 308 passed.

Issue 3070, the sidebar dedup (5 tests, `step2-3070-after.txt`: 13 passed
with the 3069 tests). Each uses `wiki/Gauge.md` and a real `_Sidebar.md`:

- (g) a sidebar holding `- [BoostGauge](BoostGauge)` under `### Reference`
  and the prose line `The Gauge renderer is documented elsewhere.` returns
  `True` and gains `- [Gauge](Gauge)`, keeping both (before: `False`,
  nothing linked).
- (h) `- [Gauge](Gauge)` already present: `False`, sidebar unchanged byte
  for byte (passes before and after).
- (i) `- [Gauge]( Gauge )`, spaces inside the parentheses: `False`,
  unchanged (passes before and after).
- (j) only `- [Gauge Renderer](GaugeRenderer)`: `True` and gains
  `- [Gauge](Gauge)` (before: `False`).
- (k) no `_Sidebar.md`: `None`, and no sidebar is made (passes before and
  after: pins the half already met).
- (l) the two existing duplicate tests (`tests/unit/test_testing_workflow.py`
  and `tests/unit/test_wiki_page_template_loud_failure.py`) pass unchanged:
  `step2-3070-existing.txt`, those two files plus
  `tests/unit/test_document_loud_failure.py`, 319 passed.
