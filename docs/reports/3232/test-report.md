# Test report: telemetry names the target repository and records completion (issues 3232, 4913)

## New tests

`tests/unit/test_telemetry_repo_and_exit_3232.py`, 11 tests. They use real files, real git (`git init` in tmp_path), the real telemetry emitter and real child processes. Each child gets its own home directory in tmp_path, so its telemetry is buffered there and read back; gh finds no login there, and no alert sender or AWS credential reaches it, so each workflow entry refuses at its alert-channel check before any node, model call or alert. No workflow runs.

- 4913 requirement 1 and 3232, 5 tests, child process: `github_protection_audit.py` with no mode flag, `run_implement_from_lld.py --issue 1 --repo .../impl-target`, `run_requirements_workflow.py --type lld --issue 1 --repo .../lld-target` and `run_scout_workflow.py --topic x` each exit 1 and buffer exactly `tool.start` then `tool.complete`, with the tool's name and an integer `duration_ms`. The repo is `impl-target` and `lld-target` for the two tools that take `--repo`, and `AssemblyZero` for the two that do not. A fifth run of the requirements tool from inside a repository named `cwd-target`, with no `--repo`, buffers both events under `cwd-target`.
- 4913 requirement 2, 2 tests: an AST walk finds each `sys.exit(...)` call inside a `with` whose items open `track_tool(...)`. On a sample source it reports exactly the two calls inside the blocks and not the one after a block. Over every `.py` file under `tools/` and `assemblyzero/` it finds none.
- 3232 cost events, 4 tests: `emit_run_cost` buffers both `workflow.cost` events under the target's name, the failure one with `status: failed`, the success one with no status. An AST check finds the two `emit_run_cost` calls in `_main` and both pass `original_repo_root`, not the worktree root. `print_result` of the requirements and spec tools, given a final state with node costs and a target path, buffers one `workflow.cost` event under the target's name with the summed cost.

## Fails without the change

The five tool files were stashed by name, which restored their origin/main versions, and the new file was run: 10 failed and 1 passed. The one that passed is the guard's sample-source test, which does not read the tools. The four child runs buffered only `['tool.start']`, and the guard named the four sites `tools/github_protection_audit.py:1656`, `tools/run_implement_from_lld.py:2131`, `tools/run_requirements_workflow.py:1895` and `tools/run_scout_workflow.py:367`. The stash was then applied, compared with the working tree (no difference) and dropped.

## Targeted run on the branch

The new file, `test_fail_open_audit.py`, `test_gate_registry.py`, `test_audit_gate_hygiene_4248.py` and the 46 unit test files that name one of the five tools: 1141 passed.

## Full unit suite

`PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q`: 16919 passed, 66 skipped, 7 deselected, 6 xfailed, 0 failed, in 545 seconds.

## Lint

`ruff check --statistics` on each of the 5 touched tool files gives the same output as the same file on origin/main, so the change adds no finding. The new test file has no findings.
