# Test report: test-tier integrity (issues 3281, 3282, 3286, 3287)

## New tests

None of these reach GitHub, another repository or a model. Where a test needs a model CLI to be started, it uses a harmless script named `claude` in pytest's tmp_path, which does nothing and exits 0.

- `tests/unit/guard_wiring/test_guard_reaches_subfolders_3281.py`: 6 tests, in a new subfolder of `tests/unit/` so that the file is one of the ones the old check skipped. They cover `subprocess.run` and `Popen` of the harmless `claude` being refused from a subfolder, the file itself counting as the unit tier, a file directly in `tests/unit/` still counting, the integration and e2e tiers not counting, and a folder named `unit` elsewhere not counting.
- `tests/e2e/test_api_call_count_3282.py`: 6 tests, marked `e2e`. They live outside `tests/unit/` because the unit guard refuses the harmless `claude` too. They cover a `run` spawn counted once, a `Popen` spawn counted, other commands (the Python interpreter) not counted, spawns after the block not counted, and the harness reporting 1 call, with and without a tracker passed in, for a real one-node LangGraph graph whose node starts the harmless `claude`.
- `tests/integration/test_audit_sharding.py::TestFailClosed::test_raises_when_the_shard_cannot_be_opened`: 1 test, described in the implementation report.
- `tests/unit/test_github_issues_assertion_3287.py`: 3 tests. They call `test_fetch_public_repo_issues` itself with a stand-in client that returns a fixed list, so no request is made. An empty list must fail it, an issue without a `number` must fail it, and a well-formed list passes with the expected repository, `since` and `state` arguments.

## Fails without the change

Each changed file was stashed by name, which restored its origin/main version, and the new tests were run against it. The stash was then applied, compared with the working tree, and dropped.

- `tests/conftest.py`: 6 of 6 failed. The two spawn tests failed with "DID NOT RAISE `LiveModelCallInUnitTest`", which means the harmless `claude` ran unguarded from a subfolder.
- `tests/e2e/conftest.py`: 6 of 6 failed. The harness test without a tracker failed with `assert 0 == 1`.
- `tests/integration/test_github_metrics_integration.py`: the empty-fetch test failed with "DID NOT RAISE `AssertionError`". The other 2 passed, as expected: they check behaviour the old test already had.
- 3286: the new fail-closed test covers behaviour that `ReviewAuditLog.log` already has, so it passes against the old test file too. What changed is that it now runs on every platform, and the POSIX-only test reports skipped on Windows instead of passed.

## Targeted runs on the branch

- Every unit test in the five subfolders now under the guard, plus `tests/unit/guard_wiring/`: 1028 passed, 0 failed, and none tried to start a model CLI.
- Each touched e2e file by itself with `-m e2e`: `test_lld_workflow_mock.py` 8 passed, `test_issue_workflow_mock.py` 9 passed, `test_api_call_count_3282.py` 6 passed.
- `tests/integration/test_audit_sharding.py` with `-m integration`: 23 passed.
- `tests/integration/test_github_metrics_integration.py` with `-m integration`, with `GITHUB_TOKEN` and `GH_TOKEN` unset so that nothing reached GitHub: 4 skipped, as designed. Its stricter assertion is covered by the unit test above.

## Lint

`ruff check` on the 10 touched files gives 10 findings, the same 10 that the same files give on origin/main (I001, PERF402, S110, BLE001 and F841, all on lines that already existed), so the change adds none.

## Audit tests

Not run: no file under `assemblyzero/` or `tools/` changed.

## Full unit suite

`PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q`, run once on the branch over the staged change (base c5aee9f3): 16868 passed, 0 failed, 66 skipped, 7 deselected, 15 xfailed, in 624.58s.
