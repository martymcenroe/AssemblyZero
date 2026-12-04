# Test report: issues 3234, 3237 and 3238

Batch D10, branch `3234-silent-exit-codes-resume-graph`.

## New and changed tests

| Requirement | Test | Fails on `origin/main` code |
|---|---|---|
| 3234: not a git repository has its own code, message on stderr under `--silent` | `tests/unit/test_janitor/test_exit_codes_3234.py::test_not_a_git_repository_has_its_own_exit_code_and_message_under_silent` (real `git rev-parse` child process in `tmp_path`, `GIT_CEILING_DIRECTORIES` set) | yes |
| 3234: a crash keeps the fatal code and names the exception under `--silent` | `...::test_a_crash_keeps_the_fatal_code_and_names_the_exception_under_silent` (real `git init` repository) | yes |
| 3234: the two failure classes never share a code | `...::test_the_two_failure_classes_never_share_a_code` | yes |
| 3234: both docstrings list every exit code | `...::test_the_docstrings_list_every_exit_code` | yes |
| 3234: existing tests that pinned code 2 for "not a git repository" | `tests/unit/test_janitor/test_cli.py::TestMainEntryPoint::test_exit_code_3_not_git_repo`, `tests/unit/test_utility_tools_loud_failure_4085.py::TestRunJanitorWorkflow4099::test_site2_not_a_git_repo_writes_error_and_alerts_even_under_silent` | yes |
| 3237 points 1-3: the resumed review runs the real graph entered at N3, with Ponder -> N1.5, N1b -> N2/N3 (never Ponder), N5 -> N1, and every route from every node it reaches equal to the full graph's | `tests/unit/test_run_requirements_workflow_loud_failure.py::TestResumeReview::test_3237_the_resumed_review_runs_the_one_graph_entered_at_review` (drives `main()` with a real lineage in `tmp_path`; only `invoke_with_budget` is a stand-in, so no node runs and no model is called) | yes |
| 3237: an entry point the graph lacks is refused | `...::TestResumeReview::test_3237_an_entry_point_the_graph_lacks_is_refused` | yes |
| 3238: a brief that halted earlier is skipped, named, and fails the batch after the rest run | `...::TestBatchAndResume::test_3238_a_brief_that_halted_earlier_fails_the_batch_after_the_rest_run` | yes |
| 3238: a brief a run finished is skipped as complete | `...::TestBatchAndResume::test_3238_a_brief_a_run_finished_is_skipped_as_complete` | yes |
| 3238: a brief whose run stopped before drafting runs again | `...::TestBatchAndResume::test_3238_a_brief_whose_run_stopped_before_drafting_runs_again` | yes |
| 3238: a lineage from before per-run subdirectories is read too | `...::TestBatchAndResume::test_3238_a_lineage_from_before_run_subdirectories_is_read_too` | yes |

"Fails on `origin/main` code": the three code files were stashed by name and the four test files run. The result was `12 failed, 104 passed`, and the 12 failures were exactly the 12 tests above. With the code restored, every test passed.

## Targeted runs

- The janitor tests, the requirements-workflow tests, and the requirements graph, halt, finalize-routing, step-budget, alert-channel and telemetry tests: 374 tests. The first run had one failure in the new 3237 test: `get_graph()` leaves out nodes the entry cannot reach, so the comparison now covers every node the resumed graph reaches. The rerun of the two changed files: 63 passed.
- The three audit tests (`tests/unit/test_fail_open_audit.py`, `tests/unit/test_gate_registry.py`, `tests/unit/test_audit_gate_hygiene_4248.py`): 108 passed.

## ruff

`ruff check` on the touched files: 12 findings in the worktree against 15 on `origin/main` for the same files (I001 5 against 7, RUF100 4 against 4, PLW1510 3 against 3, F841 0 against 1). All 12 were already present. The three that are gone sat in the removed resume-graph block: F841 (an unused `compiled` local) and two I001 import blocks. The new test file passes clean.

## Full unit suite

`PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q`: exit 0. 16929 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed, 37 warnings, in 589.47s.
