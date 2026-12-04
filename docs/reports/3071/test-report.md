# Test report: batch D47 (issues 3071, 3074, 5015)

Every new test calls the real generators (`generate_runbook`,
`generate_cli_doc`, `generate_prompt_doc`) or the real N8 node `document` on
real files in pytest's `tmp_path`. No mock, no stand-in for the code under
test, no model, no live GitHub. Logs are kept in the batch's scratch folder
(`data/scratch-2026-12-04-d47/` in the primary checkout).

Full unit suite: 17734 passed, 66 skipped, 7 deselected, 6 xfailed, 0 failed, exit 0, in 1260.07s (`full-suite.txt`, rootdir the worktree).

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

## Issue 3074

`tests/unit/test_cp_pair_shares_one_number_3074.py`, 6 tests. Tests (a) to
(c) run N8's `document` node with no stand-in, on the state of
`test_n8_cli_detection_3023.py` (`implementation_files` under `tools/`,
`doc_scope` minimal), and take the written names from `doc_cp_paths`:

- (a) the c and p documents share their number, `907c-` and `907p-`
  (before: `907c-` and `908p-`).
- (b) the c document links to the p file written, once, and the p document
  links to the c file written, twice; both files are in `docs/skills/`
  (before: each linked to a file never written).
- (c) after an existing `907c-old-cli.md` and `907p-old-prompt.md`, the new
  pair is `908c-` and `908p-` (before: `908c-` and `909p-`).
- (d) the generators called directly with `doc_num=912`, in a directory
  holding `950c-x-cli.md`, write `912c-test-tool-cli.md` and
  `912p-test-tool-prompt.md` (before: `TypeError`, no such keyword).
- (e) each generator called without `doc_num` raises `TypeError` naming it
  and writes nothing (before: no error).

Existing call sites changed, each gaining `doc_num=907` (what
`get_next_doc_number` gives an empty directory), assertions unchanged:
`tests/unit/test_testing_workflow.py` at the `generate_cli_doc` call of
`test_generate_cli_doc`, the `generate_prompt_doc` call of
`test_generate_prompt_doc` and the `generate_cli_doc` call of
`test_cp_docs_cli_extracts_commands`; `tests/unit/test_cp_docs_template_loud_failure.py`
in the `_generate` helper.

After the change (`step-3074-after.txt`): 494 passed. The run took
the new file and every test file that imports N8's `document` node or its
templates, `tests/unit/test_testing_workflow.py` whole among them:
`test_circular_imports.py`, `test_cp_docs_template_loud_failure.py`,
`test_doc_step_handling.py`, `test_document_loud_failure.py`,
`test_e2e_verdict_carried_3034.py`,
`test_lessons_number_from_audit_sequence_3073.py`,
`test_n8_cli_detection_3023.py`, `test_n8_feature_name_3025.py`,
`test_n8_readme_entry_3026.py`,
`test_n8_wiki_lld_link_filename_sidebar_3068_3069_3070.py`, the 5015 and
3071 files, `test_runbook_template_loud_failure.py`,
`test_testing_fixes_batch1_4301_4307.py`, `test_testing_workflow.py` and
`test_wiki_page_template_loud_failure.py`, all under `tests/unit/`.

## Audit tests and ruff

The three audit tests (`audit-tests.txt`): `tests/unit/test_fail_open_audit.py`,
`tests/unit/test_gate_registry.py`, `tests/unit/test_audit_gate_hygiene_4248.py`,
108 passed. The change adds no `except`, no `raise` and no halting
`return`; no baseline or registry file changed.

`ruff check` on the ten touched files (`ruff-after.txt`) and on origin/main's
copies of the seven that exist there (`ruff-base.txt`): 95 findings each, the
same codes in the same files (`runbook.py` two DTZ005, `templates/__init__.py`
one RUF022, `test_testing_workflow.py` 92), at shifted line numbers. The
three new test files, `cp_docs.py` and `nodes/document.py` have none.
