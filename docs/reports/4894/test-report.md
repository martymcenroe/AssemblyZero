# Test report: archive pipe reader, declared smoke entry points, scaffold test_client stub (issues 4894, 4899, 4900)

## New tests

`tests/unit/test_archive_pipe_reader_4894.py`, 5 tests, Linux only. They skip elsewhere, because the check reads `/proc`. Each of the first three runs the real tool code in a real child process with the fixture worktree as `cwd`. The child's stdout and stderr go to a real pipe read by a real `tail -n 50`, which also has the worktree as `cwd`. The fixture is a real linked git worktree in tmp_path with an isolated Poetry cache. Inside the child, `alert.alert_operator` is replaced by a recorder that writes each call to a file, as `tests/conftest.py` does in-process, so a refusal never sends a real alert. The child prints the `processes_using` result before it runs `main()`.

- T1 and T3 (4894 R1, R2, AC1): a cached environment is created with `poetry env use`, and the tool runs with `--evict-venv`. Tail's PID is not in the `processes_using` result. The tool exits 0, prints the eviction warning and no refusal, records 0 alerts, and the cached environment is gone.
- T2 and T3 (4894 R2, R4, AC2): a real `python -c "time.sleep(120)"` child runs with the worktree as `cwd`. It is listed and tail is not. The tool exits 1 with `Refusing to evict the environment: running from <worktree>` naming the sleeper's PID, and records exactly 1 alert (`poetry venv eviction refused due to running processes`).
- T4 (4894 R3, AC3): the child replaces `_pipes_read_by` with one that raises `psutil.AccessDenied`. Tail stays listed, its entry and the refusal read `PID <tail> (tail; could not check whether it only reads this tool's output pipe: AccessDenied ...`, and the tool exits 1 with 1 alert.
- T5: on a real `os.pipe()`, `_pipes_read_by` names the pipe for a `tail` reading it and does not name it for a child that only writes it.
- T5: `_own_output_pipes` in a real child gives one pipe when fd 1 is a file and fd 2 a pipe, and two when both are pipes.

`tests/unit/test_smoke_test_node.py`, 5 new tests. Each writes a real project in tmp_path and runs the real node, whose child processes are real.

- 4899 R1: a `[tool.poetry.scripts]` entry `demo-cli = "demo_cli:main"` (an argparse `main`), with no `tools/`, is discovered and run. `smoke_test_passed` is True and there are 0 alerts.
- 4899 R1: a `src/` layout with `[project.scripts]` `good` and `broken`. `good` passes. `broken` fails with `ModuleNotFoundError` naming the missing module, which shows the callable is really imported and run. The gate fails with 1 alert.
- 4899: a declared value with no `module:attr` gives a `ConfigurationError` result, a failed gate and 1 alert.
- 4899: a `pyproject.toml` that does not parse raises `TOMLDecodeError` from `discover_entry_points`, with 1 alert.
- 4899 R3: the module docstring and `integration_smoke_test`'s docstring both name `[tool.poetry.scripts]`, `[project.scripts]`, `module:attr`, the `"--help"]` argv and `poetry run`.

4899 R2: `test_integration_smoke_test_no_tools_dir_halts` and `test_integration_smoke_test_no_entry_points_halts` in `tests/integration/test_smoke_test_integration.py` are unchanged and pass. They were run with `-m "integration or not integration"`, because the default marker selection deselects them.

`tests/unit/test_testing_workflow.py`: `TestTestScaffolding::test_generate_test_file_content_test_client_stub_raises` (4900 R1). The generator writes a file for one integration scenario. The file has no `yield None` in `test_client`, and a real `python -m pytest` run on it exits 1 with `1 error`, `NotImplementedError` and `CLIENT_STUB_MESSAGE`.

## Fails without the change

The three source files were stashed by name, which left their origin/main versions in place, and the new tests were run.

- `test_archive_pipe_reader_4894.py`: 5 failed. In T1 the result listed tail (`USING [[<pid>, "tail"]]`). In T2 tail was listed beside the sleeper. In T4 tail's entry had no pipe-case wording. The T5 tests failed with `AttributeError: ... has no attribute '_pipes_read_by'`.
- `test_smoke_test_node.py`: the 5 new tests failed and the 14 existing tests passed. With no `tools/`, the declared-script tests halted on `tools/ directory missing`, and the docstring test found no `[tool.poetry.scripts]`.
- `test_testing_workflow.py`: collection failed on `ImportError: cannot import name 'CLIENT_STUB_MESSAGE'`.

The source files were then written back from the stash commit, and `git diff stash@{0}` was empty before the stash was dropped.

## Targeted runs on the branch

- The new pipe file, `test_smoke_test_node.py`, `tests/integration/test_smoke_test_integration.py`, `test_testing_workflow.py`, `test_archive_keeps_venv.py`, `test_ubuntu_worktree_venv_4498.py`, `test_az_tools_loud_failure_4643.py` and `test_nodes_metrics_utils_loud_failure_4610.py`: 377 passed, 8 deselected.
- The smoke integration file, `test_smoke_test_node.py` and the new pipe file with `-m "integration or not integration"`: 32 passed.
- `test_fail_open_audit.py`, `test_gate_registry.py` and `test_audit_gate_hygiene_4248.py`: 108 passed.

## Full unit suite

`PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q`: 16897 passed, 66 skipped, 7 deselected, 15 xfailed, 0 failed, in 543 seconds.

## Lint

`ruff check` on the 6 touched Python files was compared file by file with the same files on origin/main. The findings already on origin/main are unchanged: 1 in `archive_worktree_lineage.py`, 8 in `scaffold_tests.py` and 92 in `test_testing_workflow.py`. `smoke_test_node.py`, `test_smoke_test_node.py` and the new test file have 0.
