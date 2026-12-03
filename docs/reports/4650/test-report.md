# Test Report — Remaining Audit Tools Loud-Failure Batch (#4650, #4652, #4653, #4654, #4655, #4659)

## Targeted Tests

- Command: `poetry run pytest tests/unit/test_remaining_audits_loud_failure_4650.py tests/unit/test_fleet_readiness.py tests/unit/test_audit_deferred_scope.py tests/unit/test_audit_fleet_branch_protection.py tests/unit/test_audit_fleet_rulesets.py tests/unit/test_audit_schedule_check.py tests/unit/test_loud_failure_check.py -q`
- Result: All tests passed, including all 49 per-site regression tests in `tests/unit/test_remaining_audits_loud_failure_4650.py`, full `#4719`/`#4724` contract preservation in `tests/unit/test_fleet_readiness.py`, updated schedule check assertion in `tests/unit/test_audit_schedule_check.py`, and lowered `BASELINE_CEILING = 107` in `tests/unit/test_loud_failure_check.py`.

## Full Unit Suite

- Command: `poetry run pytest tests/unit -q`
- Result: **`15667 passed, 67 skipped, 7 deselected, 7 xfailed`** (`exit 0`, 482.87s).

## Linting

- Command: `poetry run ruff check` on all touched tool and test files.
- Result: `All checks passed!` (`exit 0`).
