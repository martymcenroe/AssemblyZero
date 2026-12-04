# Implementation Report — Issues #4496 and #4691

## Summary

Landed two pre-implementation fail-fast workflow gates in `AssemblyZero`:

1. **Issue #4496 — N0 checks target Python environments before the first model call:**
   - Added `_plans_python_coverage`, `_require_target_python_environments`, and `_target_environment_failed` in `assemblyzero/workflows/testing/nodes/load_lld.py`, invoked on both `load_lld` and `_load_from_issue`.
   - Checks every `pytest` leg in `fw_configs + gate_only` through `target_env.require_pytest`, passing `coverage=True` only when the run's planned non-deleted files include Python source under coverage (`is_code_under_test` and `judges_source`, matching N5's exact rule).
   - A target with a tool-only `pyproject.toml`, missing `pyproject.toml`, missing `pytest`, or missing `pytest-cov` on a Python coverage run halts at N0 before N1/N4 with zero model calls, naming the missing package, environment path, and install command.
   - Runs planning only non-Python files (such as `web/` TypeScript) or test-only changes are never refused for lacking `pytest-cov`.
   - Registered the N0 halt site under `impl.framework_cannot_run` in `assemblyzero/core/gate_registry.py`.
   - Updated `tests/unit/conftest.py::target_can_run_pytest` and synthetic `tmp_path` `load_lld` unit test modules.

2. **Issue #4691 — Spec completeness check validates Python test fixtures against target JSON Schemas:**
   - Added `jsonschema` (`^4.26.0`) to `pyproject.toml` and `poetry.lock`.
   - Created `assemblyzero/workflows/implementation_spec/fixture_schemas.py` with:
     - Static base-branch resolution of target validator functions and direct `jsonschema.validate` / validator calls to target `.json` schema files (zero target code imported).
     - Bounded AST evaluation (`_FixtureEvaluator`, zero `exec`/`eval`) of module-level Python fixture functions in Section 10, blocking filesystem/OS calls and target/external imports and reporting uncallable fixtures as unchecked rather than passing silently.
     - Full `jsonschema` validation (`validator_for(schema)` + `referencing.Registry` over base-branch relative `$ref`s) reporting every validation error at once.
     - Fail-closed handling (`FixtureSchemaCheckError` -> `CompletenessCannotCheck`, `SpecFixtureSyntaxError` -> failed check) with zero new fail-open audit sites.
   - Added Check 10g (`check_spec_test_fixtures_match_target_schema`) to `assemblyzero/workflows/implementation_spec/nodes/validate_completeness.py` and classified `spec_test_fixtures_match_target_schema` as `FACT` in `assemblyzero/workflows/implementation_spec/check_classification.py`.
