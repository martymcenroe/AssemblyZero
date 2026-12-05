# Test report: batch D48 (issue 3075)

Every new test calls the real generators (`generate_cli_doc`,
`generate_prompt_doc`) on real files in pytest's `tmp_path`, with
`doc_num=907`. No mock, no patch of the code under test, no model, no live
GitHub. Logs are kept in the batch's scratch folder
(`data/scratch-2026-12-04-d48/` in the primary checkout).

Full unit suite: 17772 passed, 66 skipped, 7 deselected, 6 xfailed, 0 failed (exit 0), on the branch rebased onto origin/main `2ebc57b0`; log `data/scratch-2026-12-04-d48/full-suite.txt` in the primary checkout.

## New test file, run against the untouched code

`tests/unit/test_cp_docs_read_implementation_3075.py`. `test-before.txt`:
13 failed, 1 passed. The one that passes before the change is the guard
designed to (test g, the auto-mode lines kept for a tool defining `--auto`).
Two tests were added after the first run, for departures 3 and 4 of the
implementation report: `test-help-cell-before.txt` (1 failed, before its fix)
and `test-order-without-sort.txt` (1 failed with the sort removed from the
code, then restored).

The fixture tool `tools/widget_tool.py` holds
`parser.add_argument("--issue", type=int, help="Issue number")`,
`parser.add_argument("-v", "--verbose", action="store_true", help="Say more")`
and `parser.add_argument("target")`.

- (a) a relative path read under `repo_root`: rows
  ``| `--issue` | Issue number |``, ``| `-v`, `--verbose` | Say more |``,
  ``| `target` |  |``, none of the three invented rows, no ERROR line
  (before: the invented table).
- (b) the same file by absolute path, with `repo_root` elsewhere (before:
  the invented table).
- (a) a help string with a `|` and a line break gives one row,
  ``| `--mode` | fast \| slow (default fast) |``.
- (a) rows keep source order when one `add_argument` is nested in an `if`.
- (c) five cases each give the absence line, no `| Option | Description |`
  header, no `` `--auto` `` and no invented row: a `.py` with no
  `add_argument`, an empty list, `None`, a `tools/run.sh` holding a line that
  would give a `--auto` row if it were read, and a listed `.py` with no file
  (before: the invented table).
- (d) a `.py` that does not parse, for each generator: `ValueError` naming
  the file, caused by the `SyntaxError`, `ERROR [CP DOCS]` on stderr, no file
  under `docs/skills/` (before: no error).
- (e) no `Command from LLD`, the row
  ``| `poetry run python tools/widget_tool.py --issue 42` |  |`` and the line
  `*The LLD gives these commands without descriptions.*` (before: the
  placeholder).
- (f) the p document has no `Claude will:`, no
  `Load the relevant configuration`, no `Execute the workflow` (before:
  present).
- (g) without a derived `--auto` neither the `"Run in auto mode"` query nor
  the `Use auto mode for unattended operation` tip appears (before: both);
  with a tool defining `--auto` both appear (passes before and after); the c
  document lists ``| `--auto` | Run unattended |`` (before: the invented row).

## After the change

`test-after-final.txt`: 169 passed. That is the new file (16), the existing
tests the order names, unchanged (`test_cp_docs_template_loud_failure.py`,
`test_cp_pair_shares_one_number_3074.py`, `test_doc_step_handling.py`,
`test_n8_cli_detection_3023.py`, `test_document_loud_failure.py`, and the
four `test_testing_workflow.py` node ids `test_generate_cli_doc`,
`test_generate_prompt_doc`, `test_cp_docs_cli_extracts_commands`,
`test_document_generates_cp_docs`), 61 in all, and the three audit tests
(`test_fail_open_audit.py`, `test_gate_registry.py`,
`test_audit_gate_hygiene_4248.py`), 108 passed with no baseline row changed:
the one new `except SyntaxError` raises.

## Lint

`ruff check` on `cp_docs.py` and the new test file: all checks passed;
origin/main's `cp_docs.py` (written to the scratch folder): all checks
passed. No finding added.
