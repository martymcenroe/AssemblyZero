# Implementation report: test-tier integrity (issues 3281, 3282, 3286, 3287)

All four changes are to test code. No file under `assemblyzero/` or `tools/` changed.

## 3281: tests/conftest.py

`no_live_model_calls` decided whether to install the guard by testing `path.parent.name != "unit"`, so a file in a subfolder of `tests/unit/` ran without it. On origin/main that was 40 files in five subfolders (`test_death`, `test_gate`, `test_janitor`, `test_spelunking`, `tools`); the issue counted 26 before `tools/` grew.

- `UNIT_TIER` is the resolved `tests/unit` directory, and `in_unit_tier(path)` asks whether a resolved path is under it with `is_relative_to`. A folder named `unit` elsewhere in a path does not count.
- The fixture installs the guard for every file in that subtree. The docstring now says so.
- The fixture stays in `tests/conftest.py`. Moving it to `tests/unit/conftest.py` would also work, but the new tests import the scope function from where it is defined.

All 1028 tests in the five subfolders pass with the guard installed; none of them tried to start a model CLI.

## 3282: tests/e2e/conftest.py and the two mock-mode tests

`run_workflow_to_completion` returned `"api_calls_made": 0` from both paths, and the `api_call_tracker` fixture had no writer and no reader.

- `count_model_cli_calls(tracker)` is a context manager that wraps `subprocess.Popen.__init__` and `subprocess.run` and appends one record (`cli`, `via`, `command`) for each spawn whose command `tests.model_call_guard.model_cli_name` names. It counts and does not refuse: the call goes ahead. A spawn made through `run` is recorded once, because a thread-local flag stops its inner `Popen` from counting again. The wrappers are removed when the block ends.
- `run_workflow_to_completion` takes an optional `api_call_tracker`, runs the graph (now `_run_requirements_graph`, unchanged apart from dropping the two literal zeros) inside that block, and sets `api_calls_made` to the length of the tracker. A caller that passes no tracker still gets a measured count.
- `test_lld_workflow_mock_no_api_credentials_required` and `test_issue_workflow_mock_no_api_credentials_required` pass their `api_call_tracker` in, assert the reported count equals the tracker's length, and print the tracker's records when the count is not 0.

## 3286: tests/integration/test_audit_sharding.py

- `test_raises_on_unwritable_directory` carries `pytest.mark.skipif(os.name == "nt", ...)` instead of wrapping its body in `if os.name != "nt":`, so on Windows it reports skipped instead of passed. Its permissions are restored in a `finally`, so a failure no longer leaves a read-only folder behind.
- `test_raises_when_the_shard_cannot_be_opened` runs on every platform. It puts a directory where the shard file goes, so opening it to append fails with an `OSError` on POSIX and Windows alike, and asserts that `ReviewAuditLog.log` lets the error through and writes nothing.
- The entry both tests log comes from a shared `_any_entry()` helper.

## 3287: tests/integration/test_github_metrics_integration.py

`test_fetch_public_repo_issues` now asserts `issues` is not empty, with a message, and then asserts the three keys without a condition, as its sibling `test_fetch_public_repo_contents` does. The class still skips when no GitHub token is set.
