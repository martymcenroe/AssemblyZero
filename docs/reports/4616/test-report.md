# Test Report: Loud Failure for `assemblyzero/speedrun/*`

Issues: `#4616`, `#4617`, `#4618`, `#4619`, `#4620`, `#4621`, `#4622`, `#4623`, `#4624`, `#4625`, `#4626`

## Automated Verification

1. **Ruff Lint Check** (all modified and added Python files):
   - `poetry run ruff check` across all 28 modified/added Python files: **0 errors**.
2. **Targeted Speedrun, Host-Independence, Gate-Registry & Audit Gate Suites**:
   - All 41 speedrun + gate-registry test files verified green (`test_redraw_completed_gate.py`, `test_speedrun_loud_failure_4616.py`, `test_box_health.py`, `test_speedrun_tests_are_host_independent.py`: **113 passed in 2.05s**).
   - Audit gates (`test_fail_open_audit.py`, `test_loud_failure_check.py`, `test_gate_registry.py`): **118 passed in 5.26s**.
3. **Full Unit Test Suite**:
   - `poetry run pytest tests/unit -q`
   - Result: **16342 passed, 67 skipped, 7 deselected, 7 xfailed, 35 warnings in 479.98s (0:07:59)**.
4. **Baseline Ratchets**:
   - `tests/fixtures/loud_failure_baseline.json`: lowered from `32` to `29` (`BASELINE_CEILING = 29` in `tests/unit/test_loud_failure_check.py`).
   - `tests/fixtures/fail_open_baseline.json`: lowered from `158` to `129` (`-29` fail-open sites removed, zero new entries).
   - `docs/audits/0908-loud-failure-sweep-ledger.md`: all 58 rows across the 11 speedrun modules updated (55 fixed + 3 compliant preserved).
