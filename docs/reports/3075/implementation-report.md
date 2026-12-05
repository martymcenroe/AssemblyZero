# Implementation report: batch D48 (issue 3075)

Branch `3075-d48-n8-cp-docs-read-implementation-files`, cut from origin/main
`3af69954` (the merge of batch D47, PR #5026). One source file changed,
`assemblyzero/workflows/testing/templates/cp_docs.py`, and one test file
added, `tests/unit/test_cp_docs_read_implementation_3075.py`. No existing test
was edited. No version bump (0.1.0).

Full unit suite: 17772 passed, 66 skipped, 7 deselected, 6 xfailed, 0 failed (exit 0), on the branch rebased onto origin/main `2ebc57b0`; log `data/scratch-2026-12-04-d48/full-suite.txt` in the primary checkout.

## What issue 3075 found, re-checked at the base

Already met before this batch (issue 3585): the invented Quick Reference row
for `poetry run python tools/tool.py` and the `tools/run_workflow.py --help`
usage block are gone; an LLD with no command makes `generate_cli_doc` raise
(`tests/unit/test_cp_docs_template_loud_failure.py` pins it).

Unmet at the base, built here:

1. Neither generator read `implementation_files`.
2. The c document's Common Options table listed `--help`, `--issue N` and
   `--auto` for every tool.
3. Every Quick Reference row's description was the placeholder
   `Command from LLD`.
4. The p document said `Claude will:` load the relevant configuration,
   execute the workflow and report results, and advised auto mode (a
   `"Run in auto mode"` query and a `Use auto mode for unattended operation`
   tip) for a flag nobody derived.

## The change

- New helper `_argparse_options(implementation_files, repo_root)`, the walk
  `_addoption_flags` (`nodes/implementation/parsers.py`) makes for pytest
  options, here for argparse ones. For each listed path ending `.py`, read as
  `repo_root / path` (an absolute path as given), every `ast.Call` whose
  `func` is an attribute named `add_argument` with at least one
  string-constant positional name is a row: all those names, each in
  backticks, joined `", "`, and its `help=` string when that is a string
  constant, else an empty description.
- A `.py` file that does not parse: one `ERROR [CP DOCS]` line naming the
  file, the line and the parser's message, then `ValueError` raised from the
  `SyntaxError`, before either generator writes anything (ADR 0236, the
  `_addoption_flags` rule). N8 (`nodes/document.py`) already turns a
  generator's exception into its named documentation failure. An `OSError` on
  read propagates; there is no other `except`.
- `generate_cli_doc`: the Common Options table is the derived rows under the
  existing header; with no row it is replaced by
  `*Options could not be derived from the implementation; run `--help`.*`.
  `## Options Reference` is unchanged.
- `extract_commands_from_lld` returns `(line, "")`, so each Quick Reference
  row is ``| `cmd` |  |``, under the line
  `*The LLD gives these commands without descriptions.*` and a blank line
  (the layout of the runbook notes from issue 3071).
- `generate_prompt_doc`: the `Claude will:` line and its three numbered lines
  are removed. The `"Run in auto mode"` query and the
  `Use auto mode for unattended operation` tip are written only when `--auto`
  is one of the names derived from the same files, so both generators read
  `implementation_files`.

## Departures from the order

1. All names, not the first: a row's Option cell holds every string-constant
   positional argument of the `add_argument` call, so `-v, --verbose` shows
   both (`` `-v`, `--verbose` ``); the issue's sketch took the first only.
2. A listed `.py` path with no file behind it is skipped and contributes no
   row (the document then says the options could not be derived); the
   issue's sketch also skipped a file that does not parse, which here is an
   ERROR line and a `ValueError` instead. The existing N8 tests list
   `tools/new_tool.py` with no file and pass unchanged.
3. Rows keep each file's source order: `ast.walk` is breadth-first, so a call
   nested in an `if` came out after a later top-level one; the rows are sorted
   by line and column. The order did not name an order.
4. A `help=` string is put on one line (each run of whitespace, line breaks
   included, becomes one space) and a `|` in it is escaped as `\|`, so a help
   text cannot break the table row. The order did not name this.
5. An `add_argument` call with no string-constant positional name (for
   example `add_argument(*flags)`) gives no row, as in the issue's sketch.

## Not built

- Deriving the invocation from `[tool.poetry.scripts]` or a description from
  a module docstring: the issue names them as sources; its requirement is the
  options table and the stated absence.
- The c document's Prerequisites bullets and the p document's When to Use
  bullets: not named by the issue.
- The existing c/p pairs in `docs/skills/` were not enumerated (the issue
  says how many exist is not established).
