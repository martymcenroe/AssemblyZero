# Test report: batch D34 (issues 3030, 3031)

Every new test drives the real N6 node, `e2e_validation()`, with an audit
directory and a central audit log that are real files in pytest's `tmp_path`.
Only the pytest child process (`run_command`) and the circuit breaker are
patched, the same two the existing N6 test file patches. No mock is written to
make a test pass. The lost-write test makes the write really fail: the audit
log's parent is a regular file.

Logs are kept in the batch's scratch folder (`data/scratch-2026-12-04-d34/`
in the primary checkout).

## Against the untouched code

`01-new-tests-before-fix.txt`: 7 failed, 5 passed (the two new files).

- 3031: 2 fail. (a) the module still has `DEFAULT_E2E_MAX_ITERATIONS`; (c)
  `patch.object(mod, "DEFAULT_MAX_ITERATIONS", 2)` raises `AttributeError`,
  the name not being there. The two (b) tests pass: they pin the fallback's
  behaviour, which the fix leaves unchanged (both constants were 5).
- 3030: 5 fail. (a) exit 5 and (b) the string fallback write no event (the
  log holds nothing); (c) the not-run return has no `e2e_verdict`
  (`KeyError`); (f) with the log's parent a regular file the node does not
  raise, as no write is attempted; (g) `e2e_verdict` is declared zero times.
  The three guards pass: (d) named E2E files that collect nothing still halt,
  and (e) a passing run logs `e2e_complete` and a failing run `e2e_failed`.

## New test files

- `tests/unit/test_e2e_iteration_constant_3031.py` (4 tests)
- `tests/unit/test_e2e_not_run_trace_3030.py` (8 tests)

## Existing tests

None edited. The order expected `test_e2e_validation_loud_failure.py` to need
an autouse fixture pointing `WORKFLOW_AUDIT_FILE` at `tmp_path`, so that its
two not-run tests would not write the real home log once the node logs there.
That is already done for every test: `tests/conftest.py`
(`home_state_stays_out_of_home`, autouse) redirects `WORKFLOW_AUDIT_FILE` to
the test's own `tmp_path` through `tests/home_state_guard.redirect`, and the
session guard fails the run on any write to the real home. The two not-run
tests in `tests/unit/test_testing_workflow.py` (return code 5, and the
`no tests ran` string) are covered the same way. The new files still patch the
log themselves, so each test holds the path it reads back.

## After each fix

- 3031, `02-3031-after-fix.txt`: 403 passed. The new 3031 file with
  `test_e2e_validation_loud_failure.py`, `test_testing_state_schema_3010.py`,
  `test_testing_graph_loud_failure.py`, `test_green_cap_grace.py`,
  `test_impl_verdict_integrity.py`, `test_impl_invoke_payload_is_declared.py`
  and `test_testing_workflow.py`.
- 3030, `03-3030-after-fix.txt`: 411 passed. Both new files with the same
  seven existing files.
- `04-state-schema-readers.txt`: 162 passed. Ten further files that read
  `TestingWorkflowState`'s keys or `e2e_output`, run after the new key was
  declared.

## Audit tests and lint

- `05-audit-tests.txt`: 108 passed (`test_fail_open_audit.py`,
  `test_gate_registry.py`, `test_audit_gate_hygiene_4248.py`). No baseline
  and no gate-registry row changed.
- `ruff check` on the two touched source files and the two new test files
  (`06-ruff-branch.txt`): 1 finding, `I001` at `e2e_validation.py:15`. The
  same files on origin/main (`07-ruff-origin-main.txt`): the same `I001` at
  the same line. The change adds no finding.

## Full unit suite

17441 passed, 66 skipped, 7 deselected, 6 xfailed, 37 warnings in 567.81s (0:09:27)
