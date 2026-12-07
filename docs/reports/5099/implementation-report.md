# Implementation report: #5099, fleet_models reads the installed model switch at the Projects root first

## Change

`assemblyzero/fleet_models.py` read only this checkout's `config/fleet-models.toml` when no `path` was given, so the switch the operator installs at the Projects root never reached a tool. It now has:

- `INSTALLED`, the path `<Projects>/fleet-models.toml`, derived from the module's own location: three levels up from `assemblyzero/fleet_models.py` is the folder that holds the checkout, so the installed switch sits beside it. A worktree beside the primary checkout derives the same path.
- `default_file()`, which returns `INSTALLED` when anything stands at that path (`os.path.lexists`) and `FILE` (`config/fleet-models.toml`) only when the path is empty. A dangling link, a directory, or a file with no read permission counts as present. `lexists` reads any `lstat` error as absence, but here the only error it can meet is absence: the folder that holds `INSTALLED` is an ancestor of the resolved module file, so it was already looked into to load the module. A first draft used `try: lstat()` with an `except` that returned `FILE`; the fail-open audit (`tools/audit_fail_open.py --check`) flagged both of its handlers as new fail-open sites, and ADR 0236 clears a site only by making it fail closed, so the draft was replaced with no exception handler at all.
- `load(path)` now reads `path or default_file()`. Its existing handlers turn an unreadable file into `ModelSwitchError` ("cannot be read") and invalid TOML into `ModelSwitchError` ("not valid TOML"), each naming the path, so a broken installed switch stops the run and nothing falls back to the checkout's copy.

An explicit `path=` is read as given, whatever stands at the Projects root. Every reader that takes no `path` (`model_for`, `models_for`, `forbidden`, `of_provider`, `problems`, `report` and the command line) goes through `load`, so all of them read the installed switch first. The module still imports only the standard library and nothing else from the package. The module docstring now says which file is read.

## Existing tests changed

Two lines added and one argument changed in `tests/unit/test_fleet_models.py`:

- `test_t4_check_exits_1_and_prints_the_role` and `test_t4_check_exits_0_when_every_role_has_a_live_model` patch `FILE` and run `main()`. On a machine with an installed switch the new default read that file instead, so the exit-1 test failed. Each now also patches `INSTALLED` to an absent path under `tmp_path`.
- `test_t6_the_real_file_defines_every_model_each_role_names` called `load()`. On a machine with an installed switch it would have checked that copy and stopped guarding this repository's file, which is the file its name refers to. It now calls `load(fleet_models.FILE)`.

## Readers that load the default path

`tests/unit/test_fleet_models.py::test_t5_the_reviewer_constant_and_the_default_profile_read_the_switch` and `tests/unit/test_agy_catalog.py` load the default path, so on a machine with an installed switch they read it. Both sides of t5's comparison read the same default. On the day of this change the installed switch and `config/fleet-models.toml` were byte-identical (`diff` printed nothing).

## Version

`pyproject.toml` has said 0.1.0 through every functional change. The repository runs its tools from a checkout and publishes no distributable package, so Version Hygiene does not apply and the version stays 0.1.0.
