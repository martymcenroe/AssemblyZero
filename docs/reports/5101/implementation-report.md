# Implementation Report: #5101

Tests that assert this repository's `config/fleet-models.toml` now load it by `fleet_models.FILE`.

- R1: `test_5098_t1` loads `fleet_models.load(fleet_models.FILE)` and passes `FILE` to `forbidden`.
- R2: `test_5098_t2` calls `model_for("claude-session", fleet_models.FILE)`.
- R3: `test_5098_t3` calls `problems(fleet_models.FILE)`. Its two subprocess runs go through `run_cli`, which points the module at `FILE` and at an installed path that holds nothing, then runs `main()`. `assemblyzero/fleet_models.py` is unchanged.
- R4: `test_5098_t4` reads roles from `load(fleet_models.FILE)`.
- R5: `test_5101_the_5098_tests_pass_with_an_installed_copy_lacking_their_entries` points `INSTALLED` at a valid file with none of the #5098 entries and runs the four tests.
- R6: search of `tests/` for default-path loads (see PR body): `test_t5_the_reviewer_constant_and_the_default_profile_read_the_switch` in `tests/unit/test_fleet_models.py` and `test_every_allowed_id_is_in_the_catalog` in `tests/unit/test_agy_catalog.py` mean the active switch and are left alone; `tests/unit/test_fleet_models_installed_root.py` builds fake roots and reads no real file.

Files: `tests/unit/test_fleet_models.py`. `config/fleet-models.toml` and `assemblyzero/fleet_models.py` are not changed.
