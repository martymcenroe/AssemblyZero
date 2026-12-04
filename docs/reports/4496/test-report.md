# Test Report — Issues #4496 and #4691

## Targeted Verification

1. **Issue #4496 (`tests/unit/test_n0_checks_target_pytest_env.py` — 8 passed):**
   - T1 (R1/AC1): Verified via the compiled `StateGraph` (`build_testing_workflow().compile()`) and a real virtualenv interpreter containing `pytest` without `pytest-cov` that an LLD planning `src/widget.py` halts at N0 before N1/N4 with zero model calls, naming `pytest-cov`, the environment path, and `poetry add --group dev pytest-cov` (both spec and `--issue-only` paths).
   - T2 (R2/AC2): Verified on the same two-framework target without `pytest-cov` that an LLD planning only `web/` files, a pure `web/` repo, and a test-only Python change all pass N0.
   - T3 (R3/AC3): Verified that a tool-only `pyproject.toml` and a virtualenv without `pytest` both halt at N0 before the red phase.

2. **Issue #4691 (`tests/unit/test_spec_fixture_schemas.py` — 12 passed):**
   - T1 (R1/R2/AC1): Verified that a spec fixture omitting required `metrics` and adding disallowed `target_cost_usd` is refused via both a target validator (with a top-level crash sentinel proving target code is never imported) and direct `jsonschema.validate`, naming the fixture, schema file, and every error, and passing `addresses_draft` pinning addressability and full `validate_completeness` node rejection.
   - T2 (R1/AC2): Verified that the corrected fixture passes, `@pytest.fixture` generators (`yield`) work, schemas are read from `base_branch` rather than a weakened working tree, relative `$ref` schemas resolve on the base tree, and `pytest.raises` negative tests are not falsely rejected.
   - T3 (R3/AC3): Verified that fixtures calling `open(...)`, `Path(...).read_text()`, or importing target code are reported explicitly as unchecked (never passed silently as not applicable), and broken target schemas raise `CompletenessCannotCheck`.

3. **Gate, Classification, Fail-Open Audit & Lint Verification:**
   - `tests/unit/test_gate_registry.py`, `test_check_classification.py`, `test_completeness_message_addressability.py`, `test_fail_open_audit.py`, `test_audit_gate_hygiene_4248.py`: all passed (`195 passed` in targeted re-run).
   - Strict `ruff check` on all three new files (`fixture_schemas.py`, `test_n0_checks_target_pytest_env.py`, `test_spec_fixture_schemas.py`): `All checks passed!`.

## Full Unit Suite Verification

- `poetry run pytest tests/unit -q`: `16512 passed, 67 skipped, 7 deselected, 7 xfailed` (exit 0).
