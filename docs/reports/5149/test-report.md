# Test report: issue 5149

## New tests

Ten tests in `tests/unit/test_fleet_models.py`, all named `test_5149_...`. Each reads this repository's `config/fleet-models.toml` by its path, so an installed copy of the switch cannot stand in for it.

| Requirement | Test | What it proves |
|---|---|---|
| 1 | `test_5149_t1_the_real_file_has_each_agy_claude_entry_live_allowed_and_in_agys_catalog` (2 cases) | Each new entry is exactly provider `agy`, its id, status `live`; no forbidden family matches the id; `fault()` finds nothing; the id is in `tests/fixtures/agy_models.txt`. |
| 2 | `test_5149_t2_each_worker_role_is_played_by_its_agy_claude_model` (2 cases) | `model_for("worker-3p")` is `agy` / `claude-opus-5-5-high` and `model_for("worker-3p-fast")` is `agy` / `claude-sonnet-5-5-high`; the command line prints `agy claude-opus-5-5-high` and `agy claude-sonnet-5-5-high`. |
| 2 | `test_5149_t2_the_check_passes_with_the_worker_roles` | `problems()` is empty and `--check` exits 0 with no `NO LIVE MODEL` line. |
| 2 | `test_5149_t2_retiring_a_worker_model_stops_its_role_with_no_fallback` (2 cases) | With either entry retired, its role raises `ModelSwitchError` naming the role, the id and `retired`, and `problems()` lists the role. |
| 3 | `test_5149_t3_no_named_role_changes_and_only_the_worker_roles_name_the_new_models` | `reviewer`, `workflow`, `judge`, `vision`, `listener` and `claude-session` name the models they named before, and no role but the two worker roles names either new model. |
| 4 | `test_5149_t4_the_gemini_id_set_holds_no_claude_id_so_a_claude_reply_is_still_refused` | Built from this repository's file, `AGY_GEMINI_MODELS` is every agy id less the two Claude ids; with that set the adversarial reply check refuses a reply naming either Claude id and accepts the `workflow` model. |
| 4 | `test_5149_t4_the_check_report_keeps_every_column_apart` | Every line of the `--check` report splits into role, model name, provider, id and status. |

## The two requirement 4 tests fail without their fixes

With the two source lines put back as they are on main and the new switch entries kept, `poetry run pytest tests/unit/test_fleet_models.py -q -k 5149` gave 2 failed, 8 passed:

- the Gemini id set test: `AssertionError`, the set held `claude-opus-5-5-high` and `claude-sonnet-5-5-high`;
- the report test: `ValueError: not enough values to unpack (expected 5, got 4)` on the `worker-3p-fast` line.

With the fixes back, all ten pass.

## Runs

- Targeted, `poetry run pytest tests/unit/test_fleet_models.py tests/unit/test_fleet_models_installed_root.py tests/unit/test_agy_catalog.py tests/unit/test_seats.py tests/unit/test_adversarial_gemini.py tests/unit/test_model_scorecard.py -q`: 178 passed.
- Full suite, `poetry run pytest -p no:cacheprovider`, ending 01:56 CST on 2026-12-21: exit 0, 18537 passed, 65 skipped, 107 deselected, 6 xfailed, 39 warnings in 1312.31s.
- `poetry run ruff check assemblyzero/fleet_models.py assemblyzero/core/config.py tests/unit/test_fleet_models.py`: all checks passed. `poetry run ruff check .` reports 1737 errors on this branch and 1737 on main, so the change adds none.
- `poetry run python assemblyzero/fleet_models.py --check`: exit 0. It reads the operator's installed switch at the Projects root before this checkout's copy, so its table does not yet show the worker roles; the tests above read the repository copy.
