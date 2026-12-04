# Test report: batch D35 (issues 3078, 3079, 3080)

Every new test drives the real N2.5 functions and node. The halt tests build
real vitest and mixed pytest-plus-vitest trees in pytest's `tmp_path` and
patch only `shutil.which` in the Jest runner, so the real runner construction
fails as it does on a machine without Node. One test patches `get_runner` to
raise `ValueError`, the seam the node calls, as `test_framework_integration.py`
already does for this branch. No mock is written to make a test pass.

Logs are kept in the batch's scratch folder (`data/scratch-2026-12-04-d35/`
in the primary checkout).

## New test files

- `tests/unit/test_n2_5_async_test_functions_3078.py` (6 tests)
- `tests/unit/test_n2_5_cannot_validate_spends_budget_3079.py` (6 tests)
- `tests/unit/test_dead_stub_detector_is_gone_3080.py` (4 tests)

## Against the untouched code

`tests-before.txt`: 9 failed, 7 passed (the three new files).

- 3078: 4 fail. An async test's scenario reported `Missing test function`
  alone, beside a sync test, and through the whole node; the helper did not
  exist. The 2 guards pass: an async function without the `test_` prefix is
  still not a test, and `validate_test_structure` still reads an async test
  and refuses an empty one by name.
- 3079: 3 fail, each on the missing `scaffold_validation_errors` key: the
  single-framework, mixed-framework and `ValueError` halts. The 3 guards pass:
  the attempt spent (1 to 2), the named halt (`is_valid` False, `escalate`,
  `end`, `DETERMINISTIC FAILURE`, `npx`, `route_after_validate` HALT), and a
  validation that runs and passes clearing the key.
- 3080: 2 fail: the module had both names, and its source named
  `STUB_PATTERNS` and imported `re`. The 2 guards pass: `count_stub_tests`
  returns `(2, 1, ["test_placeholder"])` and `(0, 0, [])` for unparseable
  text, and a test asserting on `"not implemented"` is not a stub.

`existing-before.txt`: 285 passed for the eleven existing files the order
names plus the three audit tests.

## After the fixes

- `tests-3078-after.txt`: 156 passed (the 3078 file with the files pinning
  the two functions it touches).
- `tests-3079-after.txt`: 79 passed (the 3079 file with the halt's files).
- `tests-after.txt`: 188 passed: the three new files (16) and the eleven
  existing files (172, which is 177 before less the five deleted tests).
- `audits-after.txt`: 108 passed (`test_fail_open_audit.py`,
  `test_gate_registry.py`, `test_audit_gate_hygiene_4248.py`).

## Deleted tests

Five tests of the deleted `detect_stub_patterns` (3080):
`tests/unit/test_validate_tests_mechanical.py::TestValidationFlow` (2) and
`tests/unit/test_scaffold_tests.py::TestDetectStubPatterns` (3). No other
assertion was changed or loosened.

## Ruff

`ruff-after.txt` (the four touched files and the three new ones) and
`ruff-base.txt` (origin/main's copies of the four touched files): 4 findings
each, the same four (two I001 in `test_scaffold_tests.py`, at its top import
block and a local one; SIM103 in `_is_failure_call` and SIM102 in
`_is_raises_block` in `validate_tests_mechanical.py`), all in code this batch
did not change. The new files have none. The change adds no finding.

## Full unit suite

17452 passed, 66 skipped, 7 deselected, 6 xfailed, 37 warnings in 597.29s (0:09:57), exit code 0
