# Test Report: Loud Failure for `assemblyzero/spelunking/*` & `assemblyzero/visual_gate/*` (#4627, #4628, #4629, #4630, #4635, #4636)

## Automated Checks

- **Loud-failure baseline check:** `poetry run python tools/audit_loud_failure.py --check` -> `PASS -- 55 site(s), all in the baseline (#3581)` (lowered `63 -> 55`, `BASELINE_CEILING = 55`).
- **Fail-open baseline check:** `poetry run python tools/audit_fail_open.py --write-baseline` + `tests/unit/test_fail_open_audit.py` -> `198 undeclared site(s) frozen` (lowered `202 -> 198`, 4 stale `spelunking` entries removed, 0 new entries added).
- **Linter (Ruff):** `All checks passed!` across all modified and newly added Python files.
- **Targeted regression & gate tests:** `117 passed in 6.18s` (`test_fail_open_audit.py`, `test_loud_failure_check.py`, `test_visual_gate_loud_failure_4635.py`, `test_visual_gate_live_resume.py`, `test_gate_escalation.py`) and `291 passed` across `test_spelunking/*` + `test_spelunking_loud_failure_4627.py`.
- **Full unit test suite:** `poetry run pytest tests/unit -q` -> **`16256 passed, 67 skipped, 7 deselected, 7 xfailed in 511.90s`**.
