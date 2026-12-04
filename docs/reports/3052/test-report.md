# Test report: batch D36 (issues 3052, 3053)

The 3052 tests drive the real `is_attributed` and `failures_for_file` on
real failure-summary text. The 3053 tests build a real repository in pytest's
`tmp_path` (a test whose assertion raises in its own body after constructing
`WindowsCollector({})`, the planned file that defines it, and a second planned
file) and call the real `try_edit_script_fix` and `edit_large_file`. Only the
model call is replaced, at `orchestrator.call_claude_for_file`, as the
existing `TestWiring` tests do; it records the prompt the real
`build_code_edit_script_prompt` built and returns a real edit script, which
the real code applies and validates. A guard fixture makes any real model
transport fail the test. No mock is written to make a test pass.

Logs are kept in the batch's scratch folder (`data/scratch-2026-12-04-d36/`
in the primary checkout).

## New test files

- `tests/unit/test_failure_attribution_word_boundary_3052.py` (13 tests)
- `tests/unit/test_edit_scoping_uses_repo_root_3053.py` (5 tests)

## Against the untouched code

`01-new-tests-before-fix.txt`: 7 failed, 11 passed (the two new files).

- 3052: 4 fail. (a) `gauge.py` is attributed a block naming only
  `src/boostgauge/collector.py:116`; (b) `collector.py` is attributed a block
  naming only `src/boostgauge/collectors/windows.py:12`; (d) in a three-block
  corpus, `gauge.py` is scoped all three blocks, and `collector.py` both the
  collector and the collectors blocks. The guards pass: the five genuine
  mentions (frame, pytest id, prose, Windows spelling, dotted module), the
  three hyphenated-stem cases, and the every-occurrence case.
- 3053: 3 fail. (a) `try_edit_script_fix` with `repo_root` sends the unrelated
  block; (c) `edit_large_file` with `repo_root` sends it; (d) the prompt does
  not carry the scoped text `failures_for_file(..., repo_root)` returns. The
  guards pass: (b) without `repo_root` the whole corpus is still sent, and (e)
  a first draft in `edit_large_file` builds no scope.

Two fixture strings in the 3052 file were reworded after that run, before the
first commit. `01b-3052-renamed-fixture-before-fix.txt` reruns the committed
file with the original containment line put back for that one run: the same
4 fail, 9 pass.

`02-existing-before-fix.txt`: 376 passed. The 21 existing files that name
`failures_for_file`, `is_attributed`, `try_edit_script_fix`,
`edit_large_file`, `_attributed_blocks` or `_file_tokens`, plus every
`tests/unit/test_n4_*.py` file.

## After each fix

- 3052, `03b-3052-after-fix-renamed-fixture.txt`: 389 passed (the new 3052
  file with the 21 existing files). No existing test file was edited and none
  relied on a bare-stem substring hit.
- 3053, `04-3053-after-fix.txt`: 394 passed (both new files with the 21
  existing files, the `try_edit_script_fix` callers' tests among them).

## Audit tests and lint

- `05-audit-tests.txt`: 108 passed (`test_fail_open_audit.py`,
  `test_gate_registry.py`, `test_audit_gate_hygiene_4248.py`). No baseline
  and no gate-registry row changed.
- `ruff check` on the two touched source files and the two new test files,
  first run (`06-ruff-branch.txt`): 8 findings, one of them new, `FLY002` in
  the new 3052 test file (a `"\n\n".join` of a literal list). It was
  rewritten as an f-string with the same text; the rerun
  (`06b-ruff-branch-after-fly002.txt`) has 7 findings and
  `08-new-tests-after-fly002.txt` 18 passed.
- The same two source files on origin/main (`07-ruff-origin-main.txt`): the
  same 7 findings with the same codes (`SIM103`, `SIM102` twice, `ISC004`,
  `I001`, `RUF059`, `BLE001`). Two `edit_script_fix.py` findings moved by the
  30 added lines (382 to 412, 587 to 617). The change adds no finding.

## Full unit suite

17470 passed, 66 skipped, 7 deselected, 6 xfailed, 37 warnings in 647.43s (exit code 0), run in the worktree (rootdir /home/mcwiz/Projects/AssemblyZero-3052) after the rebase onto origin/main eb091942.
