# Test report: issue 2935, batch D25

All tests use real files in pytest's `tmp_path`; nothing is mocked. Run logs are in the batch's scratch folder, `data/scratch-2026-12-04-d25/`, in the primary checkout.

## New tests: `tests/unit/test_codebase_reader_outcome_2935.py`

| Requirement | Test | Before the fix | After |
|---|---|---|---|
| R1 | `test_outcome_is_a_required_key` | failed: `outcome` not in `__required_keys__` | pass |
| R1 | `test_each_path_returns_its_own_outcome` (normal, `.env`, `.png`, absent path, directory; content and token values unchanged) | failed: `KeyError: 'outcome'` | pass |
| R1 | `test_a_truncated_read_is_still_read` | failed: `KeyError: 'outcome'` | pass |
| R1 | `test_an_empty_file_is_read_with_no_content` | failed: `KeyError: 'outcome'` | pass |
| R2 | `test_dropped_missing_and_not_a_file_paths_are_named_at_warning` (good file, absent path, directory, `.env`, `.png`) | failed: `assert 0 == 1` (no WARNING) | pass |
| R2 | `test_policy_skips_stay_below_warning` | pass (guards that policy skips stay at debug) | pass |
| R3 | `test_no_handler_catches_exception_or_is_bare` (`ast`) | failed: `[359, 390]` | pass |
| R3 | `test_a_malformed_pyproject_shape_raises_naming_the_file` (4 cases) | pass (`Exception` caught them) | pass |
| R3 | `test_a_pyproject_not_in_utf8_raises_naming_the_file` | pass | pass |
| R3 | `test_a_pyproject_that_is_a_directory_raises_naming_the_file` | pass | pass |
| R3 | `test_a_package_json_that_is_not_an_object_raises_naming_the_file` (4 cases) | pass | pass |
| R3 | `test_a_package_json_not_in_utf8_raises_naming_the_file` | pass | pass |
| R3 | `test_a_package_json_that_is_a_directory_raises_naming_the_file` | pass | pass |
| R3 | `test_a_package_json_with_non_object_dependencies_is_already_guarded` | pass | pass |

Before the fix: 6 failed, 14 passed (`new-tests-before-fix-2.log`). The R3 behaviour tests pass on the old code because `except Exception` caught everything; they guard the narrowing. With the handlers narrowed to the parse errors alone, 8 of them failed with a bare `AttributeError` or `TypeError` (`new-tests-narrow-parse-errors-only.log`), which is the proof each added type is reached by a real file.

## Existing tests, unchanged

`tests/unit/test_codebase_reader.py`, `tests/unit/test_codebase_reader_loud_failure.py`, `tests/unit/test_analyze_codebase.py`, `tests/unit/test_nodes_metrics_utils_loud_failure_4610.py`, with the new file: 221 passed (`targeted-after-fix.log`).

## Audit tests

`tests/unit/test_fail_open_audit.py`, `tests/unit/test_gate_registry.py`, `tests/unit/test_audit_gate_hygiene_4248.py`: 108 passed (`audit-tests.log`). The fail-open baseline is unchanged.

## Lint

`ruff check assemblyzero/utils/codebase_reader.py tests/unit/test_codebase_reader_outcome_2935.py`: all checks passed.

## Full unit suite

`PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q -p no:cacheprovider` (`full-suite.log`): 17239 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed, in 573.32s. Exit code 0.
