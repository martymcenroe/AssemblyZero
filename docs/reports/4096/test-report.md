# Test Report — Standard 0034 Audit Runner & Shell Scripts Batch (#4096, #4102, #4661, #4667)

## Targeted Regression & Shell Verification

- Command: `poetry run pytest tests/unit/test_audit_and_scripts_loud_failure_4096.py tests/unit/test_loud_failure_check.py -q`
- Result: **47 passed, 0 failed** in 2.54s.
- Shell syntax check: `bash -n tools/auth-preflight.sh tools/batch-workflow.sh tools/secret-inventory.sh` exited 0.

## Full Unit Suite

- Command: `poetry run pytest tests/unit -q`
- Result: **16101 passed, 67 skipped, 7 deselected, 7 xfailed, 0 failed** in 580.00s (9m 40s).

## Linter & Loud-Failure Baseline

- Command: `poetry run ruff check tools/run_audit.py tools/emit_alert.py tests/unit/test_audit_and_scripts_loud_failure_4096.py tests/unit/test_loud_failure_check.py`
- Result: **All checks passed!**
- Loud-failure baseline: regenerated cleanly from **85 -> 84** (`1` broad handler removed in `tools/run_audit.py`); `BASELINE_CEILING = 84` enforced by `tests/unit/test_loud_failure_check.py`.
