# Test Report: Loud Failure for `metrics`, `nodes`, `telemetry/sync`, and `utils` (#4610, #4611, #4613, #4614, #4615, #4631, #4632, #4633, #4634)

## Automated Checks

- **Loud-failure baseline check:** `poetry run python tools/audit_loud_failure.py --check` -> `PASS -- 46 site(s), all in the baseline (#3581)` (lowered `55 -> 46`, `BASELINE_CEILING = 46`).
- **Fail-open baseline check:** `poetry run python tools/audit_fail_open.py --write-baseline` + `tests/unit/test_fail_open_audit.py` -> `181 undeclared site(s) frozen` (lowered `198 -> 181`, 17 stale entries removed, 0 new entries added).
- **Linter (Ruff):** `All checks passed!` across all 14 modified and newly added Python files.
- **Targeted regression & gate tests:** `192 passed` across all 11 related metrics/nodes/telemetry/utils test files and `77 passed` across `test_fail_open_audit.py` + `test_loud_failure_check.py`.
- **Full unit test suite:** `poetry run pytest tests/unit -q` -> **`16273 passed, 67 skipped, 7 deselected, 7 xfailed in 534.06s`**.
