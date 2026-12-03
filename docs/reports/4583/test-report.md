# Test Report: Loud Failure for Janitor Workflow (`assemblyzero/workflows/janitor/*`)

Issues: `#4583`, `#4584`, `#4585`, `#4588`, `#4589`, `#4591`, `#4595`, `#4596`, `#4597`

## Commands & Results

1. **Ruff lint (all touched modules and tests):**
   `poetry run ruff check assemblyzero/workflows/janitor/{state,graph,fixers,reporter}.py assemblyzero/workflows/janitor/probes/{__init__,drift,harvest,links,todo,worktrees}.py tools/run_janitor_workflow.py tests/unit/test_janitor tests/unit/test_janitor_loud_failure_4583.py tests/unit/test_loud_failure_check.py`
   - Result: `All checks passed!`
2. **Audit gates (`test_loud_failure_check.py`, `test_fail_open_audit.py`, `test_gate_registry.py`):**
   - Result: `118 passed in 5.31s`
   - `tests/fixtures/loud_failure_baseline.json`: `29 -> 25` (`BASELINE_CEILING = 25`)
   - `tests/fixtures/fail_open_baseline.json`: `129 -> 117`
3. **Targeted janitor suite:**
   `poetry run pytest tests/unit/test_janitor tests/unit/test_janitor_loud_failure_4583.py tests/unit/test_gate_registry.py -q`
   - Result: `295 passed in 9.56s`
4. **Full unit test suite:**
   `poetry run pytest tests/unit -q`
   - Result: `16366 passed, 67 skipped, 7 deselected, 7 xfailed, 35 warnings in 478.23s (0:07:58)`
