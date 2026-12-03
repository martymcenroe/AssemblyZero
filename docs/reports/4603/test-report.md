# Test Report: Loud Failure for `assemblyzero/workflows/parallel/*` & `assemblyzero/workflows/scout/*`

Issues: `#4603`, `#4604`, `#4605`, `#4606`, `#4607`, `#4608`, `#4609`

## Automated Verification

1. **Ruff Lint Check** (all modified and added Python files):
   - `poetry run ruff check` on all 16 modified/added Python files: **0 errors**.
2. **Targeted & Audit Gate Suite**:
   - `poetry run pytest tests/unit/test_parallel_scout_loud_failure_4603.py tests/unit/test_parallel_module.py tests/unit/test_scout_budget.py tests/unit/test_scout_nodes.py tests/unit/test_scout_templates.py tests/unit/test_fail_open_audit.py tests/unit/test_loud_failure_check.py tests/unit/test_gate_registry.py tests/unit/test_halt_site_renumbering.py tests/unit/test_non_pytest_red_is_deterministic.py tests/unit/test_routing_policy.py tests/unit/test_section_ten_carries_tests.py -q`
   - Result: **257 passed in 13.70s**.
3. **Full Unit Test Suite**:
   - `poetry run pytest tests/unit -q`
   - Result: **16295 passed, 67 skipped, 7 deselected, 7 xfailed, 35 warnings in 626.48s (0:10:26)**.
4. **Baseline Ratchets**:
   - `tests/fixtures/loud_failure_baseline.json`: lowered from `46` to `40` (`BASELINE_CEILING = 40` in `tests/unit/test_loud_failure_check.py`).
   - `tests/fixtures/fail_open_baseline.json`: lowered from `181` to `174` (strictly shrinking, zero new entries).
   - `docs/audits/0908-loud-failure-sweep-ledger.md`: all 22 sites across `parallel/*` and `scout/*` marked `Fixed`.
