# Test report: batch D40 (issues 3082, 3083)

Every new test calls the real scaffolder functions with real plan lists and
real Section 6 code strings; nothing is mocked. Logs are kept in the batch's
scratch folder (`data/scratch-2026-12-04-d40/` in the primary checkout).

Full unit suite: 17561 passed, 66 skipped, 7 deselected, 6 xfailed, 37 warnings in 624.71s (0:10:24), exit code 0.

## New test file

`tests/unit/test_scaffold_impl_module_test_paths_3082_3083.py` (38 tests).

- 3082 (a) `latest.py`, `contest.py`, `attestation.py` Add return their module.
- 3082 (b) `src/fastest/render.py` Add returns `fastest.render`.
- 3082 (c) a plan of `tests/unit/test_x.py` then `src/pkg/attestation.py`
  returns `pkg.attestation`.
- 3082 (d) a Modify-only plan under `assemblyzero/workflows/testing/nodes/`
  returns that module (the second pass).
- 3082 (e) guards: `tests/test_parser.py`, `tests/unit/test_foo.py`,
  `src/pkg/foo_test.py` and a backslash path are skipped in either change
  type; `__init__.py` is skipped; an Add file still wins over a Modify file.
- 3082 (f) `_is_test_path` directly, 17 paths of both kinds: the four the
  issue names, `protest.py`, `testable.py`, a path under this repo's
  `testing/` tree, a `test` and a `__tests__` directory (all not tests);
  `tests/conftest.py`, a backslash path, an upper-case `TESTS` directory and
  an upper-case `Test_` name (tests).
- 3082 (g) `generate_test_file_content` for a plan whose only implementation
  file is `src/pkg/attestation.py` emits
  `from pkg.attestation import *  # noqa: F401, F403`, the red-phase line.
- 3082 (h) `resolve_red_phase_imports` imports `latest_reading` from
  `pkg.latest` and copies only the real test helper `make_values`.
- 3083 (i) `scaffold_tests.py` defines none of the five deleted functions or
  the two TypedDicts: the test that fails fast if one is added back.
- 3083 (ii) `scaffold_tests.py` holds no `assert True` string.
- 3083 (iii) the live generators: covered already by the integration class in
  `tests/unit/test_scaffold_tests.py` and by
  `tests/unit/test_scaffold_imports_by_module.py`; nothing was added that
  duplicates them.

## Against the untouched code

`new-tests-before-fix.txt`: 26 failed, 12 passed.

- 3082: 18 fail: (a) 3, (b), (c), (d), the Add-over-Modify case in (e) (the
  Add file was `latest.py`), (f) the 9 non-test paths, (g) and (h). The 12
  that pass are the guards: the 4 skipped test paths in (e) and the 8 test
  paths in (f).
- 3083: 8 fail: (i) 7, one per definition, and (ii), which the order expected
  to pass before the change; it failed on the docstring of
  `_generate_assertion_from_expected`, which named the old `assert True`.

`pinned-tests-before-fix.txt`: 473 passed for the existing files the order
names (`TestExtractImplModule` in `test_testing_workflow.py` and twelve whole
files) and the three audit tests.

## After 3082

`after-3082.txt`: 8 failed, 503 passed: the 8 failures are the 3083 tests,
before the deletion; every 3082 test and every existing test passes. The
3082 commit carries the new file without its 3083 section, so it is green
on its own (`commit1-new-tests.txt`: 30 passed); the 3083 commit adds that
section back with the deletion.

## After 3083

`after-3083.txt`: 497 passed, for the same files with the 14 deleted tests
gone (511 less 14): 8 in `test_scaffold_tests.py` (3 parse, 2 module-path,
3 generator), 1 in `test_lld_parsing_chain.py`, 5 in
`test_scaffold_tests_loud_failure.py`. Every 3083 test in the new file passes.

A fixed-string search of `assemblyzero`, `tools` and `tests` for the five
function names and the two TypedDicts finds only the new test file.

## Audit tests and ruff

`audit-tests.txt`: 108 passed (`test_fail_open_audit.py`,
`test_gate_registry.py`, `test_audit_gate_hygiene_4248.py`, after the last
code edit). No gate-registry row or baseline changed.

`ruff check`, findings per file, branch against origin/main:

| File | Branch | origin/main |
|---|---|---|
| `assemblyzero/workflows/testing/nodes/scaffold_tests.py` | 5 | 8 |
| `assemblyzero/workflows/testing/state.py` | 0 | 0 |
| `tests/unit/test_scaffold_tests.py` | 2 | 2 |
| `tests/unit/test_lld_parsing_chain.py` | 0 | 0 |
| `tests/unit/test_scaffold_tests_loud_failure.py` | 0 | 0 |
| `tests/unit/test_scaffold_impl_module_test_paths_3082_3083.py` | 0 | new |

No finding is added. The three that left `scaffold_tests.py` (two FURB188 and
one F841) were in the deleted `infer_module_path` and `generate_test_code`.
The rest were there before and are untouched.
