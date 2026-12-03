# Test Report: Loud Failure for Spelunking Audit Probes (`assemblyzero/workflows/janitor/probes/*`)

Issues: `#4586`, `#4587`, `#4590`, `#4592`, `#4593`, `#4594`

## Commands & Results

1. **Ruff lint (all touched probe modules and tests):**
   `poetry run ruff check assemblyzero/workflows/janitor/probes/{adr_collision,dead_references,inventory_drift,persona_status,readme_claims,stale_timestamps}.py tests/unit/test_spelunking/{test_probes,test_engine}.py tests/unit/test_spelunking_probes_loud_failure_4586.py`
   - Result: `All checks passed!`
2. **Audit gates (`test_loud_failure_check.py`, `test_fail_open_audit.py`, `test_gate_registry.py`):**
   - Result: `118 passed in 5.24s`
3. **Targeted spelunking suite:**
   `poetry run pytest tests/unit/test_spelunking tests/unit/test_spelunking_probes_loud_failure_4586.py tests/unit/test_spelunking_loud_failure_4627.py tests/unit/test_gate_registry.py -q`
   - Result: `258 passed in 4.21s`
4. **Full unit test suite:**
   `poetry run pytest tests/unit -q`
   - Result: `16381 passed, 67 skipped, 7 deselected, 7 xfailed, 35 warnings in 463.47s (0:07:43)`
