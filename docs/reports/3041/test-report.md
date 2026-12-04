# Test report: batch D31 (issues 3041, 3042, 3043)

Logs are in the primary checkout, `data/scratch-2026-12-04-d31/`.

| Step | Run | Result | Log |
|---|---|---|---|
| 3042 before the fix | `test_n4_keep_guarded_tests_3042.py` | 8 failed, 3 passed (the 3 that passed are guards) | `3042-before.txt` |
| 3042 after the fix | new file, `test_n4_keeps_passing_tests.py`, `test_keep_passing_tests_loud_failure.py`, `test_node_modules_supply_nodes.py` | 65 passed | `3042-after.txt` |
| 3041 before the fix | `test_n4_keep_identity_3041.py` | 13 failed, 1 passed (`path=filepath` was already met) | `3041-before.txt` |
| 3041 after the fix | the above, plus `test_orchestrator_loud_failure.py` and `test_verify_phases_loud_failure.py` | 178 passed | `3041-after.txt` |
| 3043 before the fix | `test_n4_align_imports_3043.py` | 8 failed, 8 passed (the 8 that passed are guards) | `3043-before.txt` |
| 3043 after the fix | all eight files | 194 passed | `3043-after.txt` |
| Audits | `test_fail_open_audit.py`, `test_gate_registry.py`, `test_audit_gate_hygiene_4248.py` | 108 passed | `audits.txt` |
| Ruff | the 6 touched files and the 3 new ones | 17 findings on the branch and 17 at the base, all already in `orchestrator.py` and `verify_phases.py`; 0 in the new files | `ruff-branch.txt`, `ruff-main.txt` |
| Full unit suite | `tests/unit/` | 17396 passed, 66 skipped, 7 deselected, 6 xfailed, 0 failed | |

## Existing tests rewritten to the identity form

Each rewrite is stricter: it names the file and the class, not only the function.

- `tests/unit/test_n4_keeps_passing_tests.py`: `PASSING` is now node ids under `PATH` (the bare names are kept as `NAMES` for reading function text). `test_the_names_come_from_the_green_output` became `test_the_ids_come_from_the_green_output`, which asserts the full ids, including `tests/unit/test_other.py::TestGroup::test_inside_a_class`. Every keep call passes `path=PATH`, the inline sets in `TestADeletedPassingTestComesBack` are ids with their class, and the three `release_spec_twins` cases pass `plan_path=PATH` and assert ids. The `_hill_climb` cases carry ids.
- `tests/unit/test_keep_passing_tests_loud_failure.py`: `test_134_...` passes `tests/test_x.py::TestA::test_kept`, and `test_a_deleted_module_level_test_still_comes_back` passes an id and a path. The order expected this file to run unchanged, but the identity change requires these two edits.
- `tests/unit/test_orchestrator_loud_failure.py:472` sets `contract_tests=["test_value"]`, but that test stops at the unreadable spec suite before any matching happens, so it was left unchanged and passes.

## New tests

- `test_n4_keep_guarded_tests_3042.py`: the order's cases (a) to (f); case (g) is the existing file, run unchanged in its unguarded cases. It also covers every block kind, including `try*` and a guard two levels deep, and a class under a guard as the home of a deleted method. Not tested: `async with` and `async for` at module level, which do not parse there.
- `test_n4_keep_identity_3041.py`: the order's cases (a) to (g), with a Windows-spelled path, a `./` path and the loud no-path stops. Case (h) is structural: driving `implement_code` end to end needs a stand-in for the model, so the call sites are read with `ast`. The keep must get `path=filepath`, the release must get `plan_path=filepath`, `verify_phases.py` must have three `passing_test_ids` calls and `orchestrator.py` one, and `passing_test_names` must be gone.
- `test_n4_align_imports_3043.py`: the order's cases (a) to (g), a guarded plan import and a second drift after a multi-line import was added. The existing `test_an_aligned_file_is_a_fixed_point` was not extended: the multi-line repeat is pinned in the new file.
