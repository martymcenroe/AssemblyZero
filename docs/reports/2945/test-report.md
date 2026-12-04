# Test report: batch D28 (issues 2945, 2946, 2989, 2992)

All new tests use real files in pytest's `tmp_path`. The 2992 tests build their state with the real `create_initial_state` and `load_input` (brief mode, offline). The one spy, on `_probe_target_env` for 2946, records each call and then calls the real probe through. Run logs are in `data/scratch-2026-12-04-d28/` in the primary checkout.

## New tests

`tests/unit/test_validate_completeness_stdlib_lists_2945_2946.py`

| Issue | Test | Before the fix | After |
|---|---|---|---|
| 2946 | `test_the_hand_typed_list_is_gone` | failed: the attribute exists | pass |
| 2946 | `test_every_old_hand_typed_name_is_in_the_interpreters_list` (the 66 names, as a literal) | pass (guard) | pass |
| 2946 | `test_ctypes_skips_the_target_env_probe` | failed: the probe was called and raised `CompletenessCannotCheck` (no target environment) | pass |
| 2946 | `test_tkinter_skips_the_target_env_probe` | failed, as above | pass |
| 2946 | `test_a_repo_package_named_like_a_stdlib_module_is_judged` (repo owns `queue/`) | failed: `passed` was True; the import was skipped as stdlib | pass |
| 2945 | `test_is_alive_is_allowed_with_no_hand_typed_entry` (`ast`, exact constant match) | failed: typed at line 4985 | pass |
| 2945 | `test_every_name_of_the_old_literal_is_still_allowed` (186 names, as a literal) | pass | pass |
| 2945 | `test_stdlib_methods_the_old_literal_missed_are_allowed` (`is_symlink`, `setLevel`, `timestamp`) | failed: `is_symlink` | pass |
| 2945 | `test_a_missed_stdlib_method_on_a_parameter_passes_the_check` | failed: all three flagged | pass |
| 2945 | `test_is_alive_passes_the_check_end_to_end` | pass (hand entry) | pass (derived) |
| 2945 | `test_a_hallucinated_method_is_still_flagged` (`win.model_dump()`) | pass (guard) | pass |

`tests/unit/test_requirements_lineage_dir_2989_2992.py`

| Issue | Test | Before the fix | After |
|---|---|---|---|
| 2992 R1 | validator: `test_a_blocked_draft_writes_its_errors_into_audit_dir` | failed: no file | pass |
| 2992 R1 | validator: `test_lineage_path_alone_still_writes` | pass (old path) | pass |
| 2992 R2 | `test_the_file_is_named_for_the_live_draft_count` | failed: `draft001` | pass |
| 2992 R2 | `test_no_draft_keys_names_draft_one` | pass | pass |
| 2992 R3 | validator: `test_no_directory_key_is_one_warning_and_no_file` | failed: no warning | pass |
| 2992 R1 | Ponder: `test_a_fixed_draft_writes_its_record_into_audit_dir` | failed: no file | pass |
| 2992 R1 | Ponder: `test_lineage_path_alone_still_writes` | pass (old path) | pass |
| 2992 R2 | Ponder: `test_the_record_names_the_live_draft_count` | failed: `Draft number: 1` | pass |
| 2992 R3 | Ponder: `test_no_directory_key_is_one_warning_and_no_file` | failed: no warning | pass |
| 2989 | `test_an_explicit_reference_found_in_the_function_list_is_not_warned` (`Retry with `go()``, `["go_home"]`) | failed: one warning | pass |
| 2989 | `test_an_explicit_reference_missing_from_the_list_still_warns` | pass | pass |
| 2989 | `test_should_warn_computes_no_discarded_is_approach` (`ast`) | failed: `[510]` | pass |

Before the fix: 15 failed, 8 passed (`tests-before-fix.txt`).

## Counts for 2945

Counted on Python 3.14.4 on Linux by a script that reads the old literal from origin/main `4f8ca334` with `git show` and `ast`, and the new sets from the built module.

| Set | Names |
|---|---|
| Old hand-typed `_API_SYMBOL_ALLOWLIST` (186 entries, no repeats) | 186 |
| Of those, builtin-type methods | 79 |
| Of those, outside the builtin-type methods | 107 |
| `_BUILTIN_TYPE_METHODS` (unchanged) | 233 |
| `_STDLIB_API_METHODS` (new, derived) | 1131 |
| Names in both derived sets | 67 |
| New `_API_SYMBOL_ALLOWLIST` (233 + 1131 - 67) | 1297 |
| Old names not in the new allowlist | 0 |
| Typed remainder | 0 |

`is_alive`, `join` and `value` (in the old literal) and `is_symlink`, `setLevel` and `timestamp` (not in it) are all allowed. For 2946, the old `_KNOWN_STDLIB_TOPS` held 66 names, all 66 in `sys.stdlib_module_names` (297 names on this interpreter).

## Audit tests and ruff

The three audit tests (`test_fail_open_audit.py`, `test_gate_registry.py`, `test_audit_gate_hygiene_4248.py`): 108 passed (`audit-tests.txt`). No frozen baseline changed.

`ruff check` on the four source files, compared with the same files on origin/main:

| File | origin/main | This branch |
|---|---|---|
| `implementation_spec/nodes/validate_completeness.py` | 5 (I001, UP035, SIM114, 2 PLW1510) | 5, the same rules |
| `requirements/nodes/validate_mechanical.py` | 12 | 11: RUF059 (the unused `is_approach`) is gone, the rest unchanged |
| `requirements/state.py` | 2 (I001, SIM102) | 2, the same rules |
| `requirements/nodes/ponder.py` | 0 | 0 |

The two new test files: 0 findings. The change adds no finding.

## Full unit suite

`PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q` in the worktree, run after the last code edit (`full-suite.txt`): exit 0; 17287 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed, in 632.45 s.
