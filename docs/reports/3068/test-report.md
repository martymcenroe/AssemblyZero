# Test report: batch D43 (issues 3068, 3069, 3070)

Every new test calls the real generators `generate_wiki_page`,
`generate_runbook` and `update_wiki_sidebar` on real files in pytest's
`tmp_path`. No mock, no model, no live GitHub. Logs are kept in the batch's
scratch folder (`data/scratch-2026-12-04-d43/` in the primary checkout).

Full unit suite: 17641 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed (in 658.12s), run once on the branch rebased onto origin/main `6c88d9d5`; log `data/scratch-2026-12-04-d43/full-suite.txt` in the primary checkout.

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

Issue 3068, the LLD link (11 tests; `step3-3068-after.txt`: the whole new
file, 24 passed):

- (m) `generate_wiki_page(..., lld_path=...)` for
  `docs/lld/active/LLD-007.md`, absolute under `tmp_path` and relative,
  writes `- [LLD](../docs/lld/active/LLD-007.md)`; a relative
  `docs/lld/active/LLD-007-widget.md` writes
  `- [LLD](../docs/lld/active/LLD-007-widget.md)` and no `LLD-007.md`
  (before: no such parameter).
- (n) no `lld_path` (the default): no `docs/lld/` and no `[LLD]`, and the
  page ends `## Related\n\n- [Issue #7](../issues/7)\n`, with no empty
  bullet (before: the guessed line).
- (o) an absolute `lld_path` in a second `tmp_path_factory` directory,
  outside the repository: no LLD line, nothing raised, and the same ending
  (before: no such parameter).
- (p) `generate_runbook(..., lld_path=...)` for
  `docs/lld/active/LLD-007-widget.md`, absolute and relative, writes
  `- [LLD-007](../lld/active/LLD-007-widget.md)` and no `LLD-007.md`; with
  no path, no `lld/active` and no `[LLD-007]`, and Related Documents holds
  only the issue line; with a path outside the repository, no LLD line
  (before: no such parameter, or the guessed line).
- (q) the real node `document.document(state)` on a `tmp_path` repository
  (doc scope full, a README with a Features section, `lld_path` set to a
  spec file `099-widget-implementation-spec.md`): with `original_lld_path`
  set to `docs/lld/active/widget-design.md`, the wiki page holds
  `- [LLD](../docs/lld/active/widget-design.md)` and the runbook
  `- [LLD-099](../lld/active/widget-design.md)`, and neither holds
  `LLD-099.md` or the spec's name; with `original_lld_path` unset, neither
  has an LLD line nor the spec's name (before: both carried the guessed
  `LLD-099.md`). Nothing in the node is replaced: the lessons template
  calls no model, and the execution log writes to `tmp_path`.
- (r) the existing tests named by the order pass unchanged
  (`step3-3068-existing.txt`): `tests/unit/test_wiki_page_template_loud_failure.py`,
  `tests/unit/test_testing_workflow.py`, `tests/unit/test_document_loud_failure.py`,
  `tests/unit/test_runbook_template_loud_failure.py` and
  `tests/unit/test_testing_fixes_batch1_4301_4307.py`, 343 passed. These
  five and the new file are every test file that calls either generator.

## Audit tests and ruff

- `tests/unit/test_fail_open_audit.py`, `tests/unit/test_gate_registry.py`,
  `tests/unit/test_audit_gate_hygiene_4248.py` (`audit-tests.txt`): 108
  passed, with no baseline or registry change.
- `ruff check` on the three source files and the new test
  (`ruff-branch.txt`): 2 findings, both DTZ005 (`datetime.now()` without
  `tz`) in `templates/runbook.py`. The same three files from origin/main
  (`ruff-main.txt`): the same 2 DTZ005 findings, six lines earlier. The
  change adds no finding; the new test file has none.
