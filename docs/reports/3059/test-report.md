# Test report: batch D51 (issue 3059)

Every new test drives the real N4 node `implement_code`, or the real helper
with a matcher from the real `build_test_matcher`, over a real `git init`
repository in pytest's `tmp_path`, issue 7. Model calls are stood in for as
the two existing files the tests copy from do (`generate_file_with_retry`,
`try_edit_script_fix`, `select_seat_for_file`, `record_iteration_cost`,
`get_cumulative_cost`, `validate_files_to_modify`). Nothing patches
`build_test_matcher`, `is_test_file`, `is_test_path`, `scaffold_path_for` or
the new helper. No live GitHub, no other repository. Logs are kept in the
batch's scratch folder (`data/scratch-2026-12-04-d51/` in the primary
checkout).

Full unit suite (after the rebase onto origin/main `be76b903`, run once by
the lander in the worktree, rootdir the worktree, `full-suite.txt`):
17779 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed, 39 warnings,
in 751.80s. No existing test relied on a source `test_*.py` under a folder
named `tests` being counted as a test: none failed.

## New test file, run against the untouched code

`tests/unit/test_n4_one_test_file_rule_3059.py`, 7 tests.
`tests-before.txt`: 4 failed, 3 passed. The three that pass before the
change are the ones designed to: (b) with the checkout under a plain folder,
and both (d) guards.

- (a) A `test/` layout (`testpaths = ["test"]`, an existing
  `test/test_engine.py`, plan `src/engine.py` and `test/test_replay.py`, both
  Add): `error_message` is empty and `test_files` is
  `[<root>/test/test_replay.py]`. It first asserts that `/tests/` is not in
  `tmp_path`. Before: the stub list `[<root>/tests/test_issue_7.py]` came
  back.
- (b) The same `tests/` target, plan `src/engine.py`, `src/test_data.py` and
  `tests/test_replay.py`, built at `tmp_path/plain/target` and at
  `tmp_path/tests/target`: each run's `test_files`, relative to its own root,
  is `["tests/test_replay.py"]`. Before: under the `tests` parent,
  `src/test_data.py` was registered too.
- (c) The helper directly, root `tmp_path/tests/repo`, pytest with
  `testpaths = ["tests"]`: `tests/unit/test_x.py` relative and absolute are
  True; `src/test_data.py` absolute is False; `web/tests/a.test.ts` is True
  (the suffix rule, so the issue-4245 halt keeps its input); `src/engine.py`
  is False. Before: `AttributeError`, no `_is_test_file`.
- (d) The issue's headline, as a guard, on a pytest `test/` layout
  (`testpaths = ["test"]`, pytest at `.`, `test_files` empty so the
  protection comes from `testpaths` alone): `freeze_tests=True` leaves
  `test/test_y.py` byte-identical and unregenerated while `src/engine.py` is
  regenerated; and in a revision (iteration 1, a failure corpus naming the
  file) a failed edit-script patch leaves `test/test_y.py` byte-identical,
  unregenerated, and prints `patch failed on a test file; left unchanged`
  once. Passes before and after; it fails fast if the freeze or the guard
  drifts back to a directory-name rule.
- (e) The source of `orchestrator.implement_code` contains
  `scaffold_path_for(` and does not contain `/ "tests" /`. Before: it held
  the literal join.

## After the change

`tests-after.txt`: 228 passed, 0 failed. It holds the new file (7), the
existing files the order names, run unchanged:
`tests/unit/test_n4_registers_every_framework.py`,
`tests/unit/test_vitest_empty_and_test_protection_4696_4697.py` class
`TestFrameworkAwareTestProtection4697`,
`tests/unit/test_n4_routes_test_only_failures.py`,
`tests/unit/test_green_loop_contract.py`,
`tests/unit/test_n4_keeps_passing_tests.py`,
`tests/unit/test_n4_keep_identity_3041.py`,
`tests/unit/test_n4_keep_guarded_tests_3042.py`,
`tests/unit/test_keep_passing_tests_loud_failure.py`; and the three audit
tests, `tests/unit/test_fail_open_audit.py`, `tests/unit/test_gate_registry.py`
and `tests/unit/test_audit_gate_hygiene_4248.py`. No new `except` and no new
`error_message` site; no baseline was edited.

## Lint

`ruff check` on `orchestrator.py` gives the same 4 findings as origin/main's
copy (import order at line 6, and three at lines 730, 1683 and 1762 that
were at 730, 1684 and 1757), none new; the new test file has none
(`ruff-origin-main.txt`, `ruff-branch.txt`).
