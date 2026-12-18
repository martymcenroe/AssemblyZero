# Test Report: #5137

## New tests

`tests/unit/test_cascade_config_path_5137.py`: real files under `tmp_path`, no mocks. Each temporary checkout holds a copy of `cascade_patterns.py`, imported from there, so its default path resolves inside the temporary checkout and the suite's redirect of the imported module's default (#4249) does not reach it.

- T1 (R1) `test_t1_default_patterns_load_from_config_in_a_temporary_checkout`: with a config at `config/cascade_block_patterns.json`, `load_user_patterns()` with no path returns its pattern, the default path is that file, and no `data/` folder appears.
- T1 (R1) `test_t1_this_checkouts_default_config_is_under_config_and_loads`: this checkout's default path is `config/cascade_block_patterns.json`, the file exists, and it loads without error.
- T2 (R2) `test_t2_a_file_only_at_the_old_path_is_not_read_and_is_left_alone`: with a file only at `data/unleashed/cascade_block_patterns.json`, the load returns `[]`; the file keeps its bytes, inode, size and mtime, and its folder's listing is unchanged.
- T2 (R2) `test_t2_with_the_new_file_present_the_old_file_changes_nothing`: adding a file at the old path does not change what loads.
- T3 (R3) `test_t3_git_ls_files_data_unleashed_prints_nothing`: `git ls-files data/unleashed` prints nothing.
- T3 (R3) `test_t3_git_tracks_the_config_at_its_new_path`: `git ls-files --error-unmatch config/cascade_block_patterns.json` names the file.

## Results

- Against the unchanged code: 6 failed, each on its assertion (the default path was `data/unleashed/...`, the old file loaded, `git ls-files data/unleashed` named the file, `config/` was untracked).
- With the change, the new file with `test_cascade_detector.py`, `test_cascade_detector_loud_failure.py`, `test_cascade_hook_integration.py`, `test_cascade_hygiene_4275.py`, `test_cascade_patterns_loud_failure.py`, `test_checkout_telemetry_isolation.py`, `test_every_test_file_runs_in_a_tier.py` and `tests/benchmark/test_cascade_detector_latency.py`: 124 passed.
- `ruff check` on the four changed Python files: no findings, as on origin/main for the three that existed.
- Full suite (`poetry run pytest`): 18510 passed, 66 skipped, 107 deselected, 6 xfailed, 39 warnings in 747.77s (0:12:27).
