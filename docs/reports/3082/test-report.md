# Test report: batch D40 (issues 3082, 3083)

Every new test calls the real scaffolder functions with real plan lists and
real Section 6 code strings; nothing is mocked. Logs are kept in the batch's
scratch folder (`data/scratch-2026-12-04-d40/` in the primary checkout).

Full unit suite: SUITE_PENDING.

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
before the deletion; every 3082 test and every existing test passes.

## After 3083

AFTER_3083

## Audit tests and ruff

AUDIT_RUFF
