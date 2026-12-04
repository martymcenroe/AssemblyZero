# Test report: batch D30 (issues 3023, 3025, 3026)

Every new test drives the real `document.py` functions with real strings and,
where a file is involved, real files in pytest's `tmp_path`. No mock is
written to make a test pass. The end-to-end tests run the real `document()`
node, with the real lessons-learned template, execution log, runbook and c/p
templates writing under `tmp_path`.

Logs are kept in the batch's scratch folder (`data/scratch-2026-12-04-d30/`
in the primary checkout).

## Against the untouched code

`tests-before-fix.txt`: 26 failed, 13 passed (the three new files).

- 3023: 8 fail (the three client paths, the three together, `tools\run.py`,
  `mytools/x.py`, `src/feature_cli.py`, and the end-to-end test, which wrote
  `docs/skills/907c-tool-cli.md` and its prompt pair).
- 3025: 9 fail. The order predicted case (d), `## LLD: Something Long`, would
  pass before the fix; it failed: the old pattern matched the first `#` and
  captured `# LLD: Something Long`, which the prefix strip does not reach.
  `### LLD Widget workflow` failed the same way.
- 3026: 9 fail, each for the outcome the issue names: a name in the prose or a
  later section's list returned False, an entry under Features said "no update
  needed" without "already listed", and prose with no Features section said
  "no update needed" instead of "no Features section".
- The passing 13 are the guards: `tools/new_tool.py`, `src/tools/x.py`, a
  tools file among others, empty and missing `implementation_files`,
  `tools` and `src/tools.py`, the tools end-to-end pair, `# 93 - Title`, the
  too-short first heading, two prefix-strip forms, no hash at all, and a
  `* widget workflow: ...` entry already under Features (the old whole-file
  test also returned False there).

## New test files

- `tests/unit/test_n8_cli_detection_3023.py`
- `tests/unit/test_n8_feature_name_3025.py`
- `tests/unit/test_n8_readme_entry_3026.py`

## Existing test rewritten (stricter)

`tests/unit/test_testing_workflow.py::TestDocumentNode::test_is_cli_tool_cli_file`
asserted `src/feature_cli.py` is a CLI tool: the substring behaviour issue
3023 removes. It now asserts False on the same input, and its docstring says
why (spelling is not a declaration). It was not deleted.

## After each fix

- 3023 (`tests-after-3023.txt`): 35 passed: the 3023 file, the three
  `is_cli_tool` tests of `test_testing_workflow.py` (one rewritten, below),
  `test_doc_step_handling.py` and `test_document_loud_failure.py`.
- 3025 (`tests-after-3025.txt`): 334 passed: the 3025 file with
  `test_document_loud_failure.py`, `test_doc_step_handling.py` and the whole of
  `test_testing_workflow.py`.
- 3026 (`tests-after-3026.txt`): 359 passed: all three new files with
  `test_document_loud_failure.py`, `test_doc_step_handling.py` and the whole of
  `test_testing_workflow.py`. New tests: 15 for 3023, 14 for 3025, 10 for 3026.

## Audits and lint

- `tests/unit/test_fail_open_audit.py`, `tests/unit/test_gate_registry.py`,
  `tests/unit/test_audit_gate_hygiene_4248.py` (`audit-tests.txt`): 108
  passed. No baseline changed.
- `ruff check` on the touched files: `document.py` and the three new test
  files pass clean on the branch, as `document.py` does on origin/main.
  `tests/unit/test_testing_workflow.py` has 92 findings on origin/main
  (`ruff-origin-main.txt`) and 92 on the branch (`ruff-branch.txt`): the
  change adds none.

## Full unit suite

Run on the branch rebased onto origin/main 7c01f1cf, in the worktree: 17355 passed, 66 skipped, 7 deselected, 6 xfailed, 0 failed, 37 warnings in 740.49s (exit code 0).
