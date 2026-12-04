# Test report: batch D47 (issues 3071, 3074, 5015)

Every new test calls the real generators (`generate_runbook`,
`generate_cli_doc`, `generate_prompt_doc`) or the real N8 node `document` on
real files in pytest's `tmp_path`. No mock, no stand-in for the code under
test, no model, no live GitHub. Logs are kept in the batch's scratch folder
(`data/scratch-2026-12-04-d47/` in the primary checkout).

Full unit suite: SUITE_PENDING.

## New test files, run against the untouched code

`new-tests-before.txt`: 16 failed, 3 passed. The three that pass before the
change are the ones designed to: the two ordinary runbook names (issue 5015,
test e) and the Procedure titles (issue 3071, test f).

## Issue 5015

`tests/unit/test_runbook_filename_never_empty_5015.py`, 7 tests:

- (a) `"性能ゲージ"` writes `docs/runbooks/0907-feature-7.md`, no file ending
  in `-.md`, and the title keeps the name (before: `0907-.md`).
- (b) `"— (!) —"` writes `0907-feature-7.md` and nothing else (before:
  `0907---.md`).
- (c) `"— draft —"` writes `0907-draft.md` (before: `0907--draft-.md`).
- (d) `"a   b  c"` writes `0907-a-b-c.md` (before: `0907-a---b--c.md`).
- (e) `"Gauge Skin Loader"` and `"Dir/Sub Name"` write
  `0907-gauge-skin-loader.md` and `0907-dir-sub-name.md` (pass before and
  after: requirement 2).
- (f) a runbook after a fallback is `0908-gauge-skin-loader.md` (before: the
  first file was `0907-.md`).

After the change (`step-5015-after.txt`): 70 passed, with the existing
runbook tests run unchanged: `tests/unit/test_runbook_template_loud_failure.py`,
`tests/unit/test_n8_wiki_lld_link_filename_sidebar_3068_3069_3070.py`,
`tests/unit/test_testing_fixes_batch1_4301_4307.py`, and the classes
`TestDocumentTemplates`, `TestTemplatesFullCoverage`, `TestRunbookEdgeCases`,
`TestRunbookAdditional` and `TestRunbookCoverageGaps` of
`tests/unit/test_testing_workflow.py`.

## Issue 3071

`tests/unit/test_runbook_tables_no_invented_commands_3071.py`, 6 tests, on an
LLD with Prerequisites, Procedure and Verification sections as in
`test_runbook_template_loud_failure.py`:

- (a) no `` `verify` `` and no `| Pass |` anywhere in the runbook (before:
  both written).
- (b) the prerequisite rows are `| Python 3.11+ |  |` and
  `| Poetry installed |  |`, with the Prerequisites note and a blank line
  above the header (before: `` `verify` `` in each Check cell, no note).
- (c) the twelve-character check `check gauges` is written
  `| check gauges |  |  |`, with no `...` (before: `check gauges...`).
- (d) a 61-character check is written as its first 60 characters plus
  `...`; a check of exactly 60 is written whole (before: both cut at 30).
- (e) the Verification note is written once, with a blank line, above the
  header (before: absent).
- (f) a 51-character step still gives `### Step 1:` cut at 50 with `...`
  (passes before and after: the Procedure section is unchanged).

Existing pins changed with the output, each as strict as before:

- `tests/unit/test_runbook_template_loud_failure.py` line 74:
  `"| Python 3.11+ | \`verify\` |"` became `"| Python 3.11+ |  |"`.
- `tests/unit/test_testing_workflow.py` line 4292:
  `"| Docker running | \`verify\` |"` became `"| Docker running |  |"`.

After the change (`step-3071-after.txt`): 76 passed, with the 5015
tests and the same existing runbook tests as above.
