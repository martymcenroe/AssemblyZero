# Test report: #5099, fleet_models reads the installed model switch at the Projects root first

Logs are in `data/scratch-2026-12-07-fleet-models-installed-root/` of the primary checkout: `full-suite-5099.txt` for the first full run and `full-suite-5099-run2.txt` for the passing one.

## New tests

Fourteen tests in `tests/unit/test_fleet_models_installed_root.py`. Each builds a fake Projects root under `tmp_path`; none reads or writes the real installed file.

- `test_the_installed_path_is_the_switch_beside_this_checkout`: `INSTALLED` is three levels above the module file and beside the checkout that holds `FILE`. It compares paths only and reads no file.
- `test_r1_the_installed_switch_is_read_ahead_of_the_checkout_copy` (R1): with both files present, `default_file()` is the installed path, and `model_for` and `load` with no `path` give the installed file's id.
- `test_r2_with_nothing_installed_the_checkout_copy_is_read` (R2): with no installed file, `default_file()` is `FILE` and `model_for` gives the checkout file's id.
- `test_r3_a_malformed_installed_switch_stops_the_run` (R3): broken TOML at the installed path raises `ModelSwitchError` starting `STOPPED:`, saying "not valid TOML" and naming the installed path, while a valid checkout copy is present.
- `test_r4_an_unreadable_installed_switch_stops_the_run`, three cases (R4): a mode-000 file (skipped when run as root), a directory, and a dangling symlink at the installed path each raise `ModelSwitchError` saying "cannot be read" and naming the installed path.
- `test_r5_an_explicit_path_overrides_a_valid_installed_switch` and `test_r5_an_explicit_path_is_read_even_when_the_installed_switch_is_broken` (R5): `model_for(role, path)` and `load(path)` read the explicit file whatever stands at the installed path.
- `test_r6_the_role_lookup_prints_the_installed_model` and `test_r6_check_follows_the_installed_switch_not_the_checkout_copy` (R6, in process): `main(["judge"])` prints the installed provider and id; `main(["--check"])` exits 1 on an installed retired model and, once the installed file is removed, exits 0 on the checkout copy.
- `test_r6_r7_the_module_run_by_path_reads_the_installed_switch_first`, `test_r6_r7_the_module_run_by_path_falls_back_and_checks_the_installed_switch` and `test_r6_r7_the_module_run_by_path_stops_on_a_broken_installed_switch` (R6, R7): the module file, copied alone into a fake Projects tree and run by its path with `python -I` (no package on the path), prints the installed model for a role lookup, falls back to the checkout copy when nothing is installed, exits 1 with a `NO LIVE MODEL` line for an installed retired model, and stops with exit 1 and `STOPPED: ... not valid TOML` on stderr, with no traceback, for a broken installed file.

## Changed tests

In `tests/unit/test_fleet_models.py`, the two `--check` tests now also patch `INSTALLED` to an absent path; without that, the exit-1 test reads the real installed file on a machine that has one and fails. `test_t6_the_real_file_defines_every_model_each_role_names` now loads `FILE` explicitly.

## Targeted run

`poetry run pytest tests/unit/test_fleet_models_installed_root.py tests/unit/test_fleet_models.py tests/unit/test_agy_catalog.py tests/unit/test_fail_open_audit.py tests/unit/test_audit_gate_hygiene_4248.py`: 114 passed, 0 failed.

## Lint

`ruff check` on the three changed Python files: all checks passed. `ruff check .` over the repository: 1737 findings, equal to main's baseline of 1737, so the change adds none.

## Full suite

First run, `poetry run pytest -q -p no:cacheprovider` in the background: 3 failed, 18153 passed, 66 skipped, 107 deselected, 6 xfailed, in 666.32s, exit code 1. The three failures were the fail-open audit gate (`tests/unit/test_fail_open_audit.py`, two tests, and `tests/unit/test_audit_gate_hygiene_4248.py`, one) flagging the first draft's two `except` handlers in `default_file()` as new fail-open sites. The draft was replaced with `os.path.lexists`, which has no handler, and the locked-folder test written for the removed handler was dropped.

Second run, after the last change: 18155 passed, 0 failed, 66 skipped, 107 deselected, 6 xfailed, 39 warnings, in 667.71s (0:11:07), exit code 0. The log holds no firing of the home-state guard or the drive-root guard.
