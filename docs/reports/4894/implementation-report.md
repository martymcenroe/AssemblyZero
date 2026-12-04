# Implementation report: archive pipe reader, declared smoke entry points, scaffold test_client stub (issues 4894, 4899, 4900)

## Issue 4894: `--evict-venv` and the reader of its own output pipe

`tools/archive_worktree_lineage.py`.

- `_own_output_pipes()` returns the `(st_dev, st_ino)` of each pipe on the tool's fd 1 and fd 2 (`os.fstat`, `S_ISFIFO`). It is empty when neither is a pipe.
- `_pipes_read_by(pid)` lists `/proc/<pid>/fd`, keeps each fd whose target is a FIFO, and reads that fd's `flags:` line in `/proc/<pid>/fdinfo/<fd>`. It returns the pipes the process holds open for reading (`O_RDONLY` or `O_RDWR`). A permission error, a platform with no `/proc` fd table, a missing process or an fdinfo with no single `flags:` line raises `psutil.AccessDenied` or `psutil.NoSuchProcess`. An fd that closes between the listing and the stat is skipped.
- `processes_using` finds candidates as before: `exe` or `cwd` under the worktree or a cached environment, or a `cmdline` argument under a cached environment. It now skips a candidate only when all of these hold: the tool's own output is a pipe; the candidate does not run from the worktree or an environment (its `exe` and `cmdline` name none of them); and it holds the read end of one of the tool's output pipes. That is `tail` in `... --evict-venv 2>&1 | tail`. A process that writes into the same pipe, such as a test run sharing the pipeline, is not a reader and stays busy.
- When `_pipes_read_by` raises `psutil.Error`, the candidate stays on the list. Its name in the refusal reads `<name>; could not check whether it only reads this tool's output pipe: <error>`.
- The refusal, the alert and the exit 1 for a genuinely busy worktree are unchanged. When the tool's output is not a pipe, no fd table is read and the result is the same as before.
- The module docstring and the `processes_using` docstring describe the exclusion.

## Issue 4899: smoke-test entry points declared in `pyproject.toml`

`assemblyzero/nodes/smoke_test_node.py`.

- `DeclaredScript` (frozen dataclass: name, target, table, project root) and `discover_declared_scripts(project_root)` read `[project.scripts]` and `[tool.poetry.scripts]`. If a name appears in both tables, the `[project.scripts]` entry is used. Poetry's table form `{ callable = "module:attr" }` is read as its callable. A `pyproject.toml` that cannot be read or parsed is reported, alerted and re-raised; it is never read as "no scripts".
- `discover_entry_points` returns the sorted `tools/run_*.py` paths and then the declared scripts. When `tools/` is missing and declared scripts exist, it returns the declared scripts. When both are missing it raises `FileNotFoundError` as before, and the message still begins `tools/ directory missing`.
- The invocation is decided and documented in the module docstring and in `integration_smoke_test`'s docstring. `run_smoke_test` calls the declared `module:attr` callable directly, as its console-script wrapper would. It runs `python -c <runner> <name> <module> <attr>` with the project root as `cwd`, with the project root and `src/` (when present) on `PYTHONPATH`, and with `sys.argv = [<name>, "--help"]`, and exits with the callable's return value. The name, module and attribute are passed as arguments, never put into the code. This route was chosen over `poetry run <name> --help` because it needs neither Poetry nor an installed copy of the target project, like the `tools/run_*.py` route.
- A declared value that names no `module:attr` gives a failing result with `error_type` `ConfigurationError`. The node then halts through its existing "integration smoke test failed" branch. No new halt site was added, so `gate_registry.py` is unchanged.
- The empty-discovery message now names both sources. It still begins `No smoke-test entry points`.

## Issue 4900: the scaffolded `test_client` fixture

`assemblyzero/workflows/testing/nodes/scaffold_tests.py`. `CLIENT_STUB_MESSAGE` was added next to `MOCK_STUB_MESSAGE`. The emitted `test_client` fixture now raises `NotImplementedError(CLIENT_STUB_MESSAGE)` and its docstring calls it a scaffold stub. It no longer yields `None`. This is the same shape #3290 gave `mock_external_service`.

## Not changed

No version bump: no distributable package's behaviour changed (batch rule 6).
