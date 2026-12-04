# Test Report — Testing Sweep Follow-Up Batch 1 (#4301, #4304, #4305, #4306, #4307)

## Verification Summary

- **Ruff check** on `tests/unit/test_testing_fixes_batch1_4301_4307.py`, `assemblyzero/workflows/testing/templates/runbook.py`, `tests/unit/test_implement_status_file.py`, and `tests/unit/test_checkpoint_carries_no_enums.py`: `All checks passed!`
- **Targeted unit suite** (including `test_fail_open_audit.py` and `test_audit_gate_hygiene_4248.py`): `212 passed in 9.85s`
- **Updated Jest/Vitest stub tests** (`test_changed_lines.py`, `test_vitest_typecheck.py`, `test_testing_fixes_batch1_4301_4307.py`): `126 passed in 1.83s`
- **Full unit test suite** (`PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q`): `16572 passed, 67 skipped, 7 deselected, 7 xfailed in 512.37s (0:08:32)`

## Regression Test Coverage (`tests/unit/test_testing_fixes_batch1_4301_4307.py`)

| Issue | Tests | What Is Verified |
|---|---|---|
| #4301 | `TestLoadLldErrorStream4301` (T1, T2) | `_framework_resolution_failed` prints `[N0] ERROR` to `sys.stderr` (not stdout) and AST scan proves every `ERROR` `print(...)` in `load_lld.py` passes `file=sys.stderr`. |
| #4304 | `TestJestRunnerMissingCounts4304` (T1, T2) | Missing or `None` `numFailedTests`/`numPendingTests` raises `RunnerError` naming the key and writes `ERROR` to stderr; complete report counts are unchanged. |
| #4305 | `TestRunbookHeadingNumbers4305` (T1, T2) | `## 10. Verification`, `## 2.2 Dependencies`, `### 3.1.4 Steps`, and `## Verification` all resolve; parametrized shared-rule check exercises all three lookups against the same heading formats. |
| #4306 | `TestImplementEventTimeline4306` (T1, T2) | Timeline reads events written by `audit.log_workflow_execution` at `WORKFLOW_AUDIT_FILE`; stale relative path removed; missing log prints `ERROR` naming path and omits `"events"`; unreadable log prints `ERROR` naming path and raises `RunFailed`. |
| #4307 | `TestDeadFrameworkWrapperRemoved4307` (T1) | Dead helper absent from `verify_phases` and `git grep` returns zero matches across `assemblyzero`, `tools`, and `tests`. |
