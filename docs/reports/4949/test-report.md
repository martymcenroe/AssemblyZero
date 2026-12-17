# Test report: #4949, the nightly Dependabot review merges through the external merge driver

Every test stubs the driver process at the subprocess boundary; none starts the external merge driver, none calls GitHub, and `tools/dependabot_review.py` was never run against real repositories.

## New tests

`tests/unit/test_merge_driver.py`, class `TestDependabotMode`:

- `test_the_argv_is_the_modes_own_shape`: the runner is called once with exactly `["/usr/bin/python3", "-I", <driver>, "--merge-dependabot-pr", "91", "--repo-slug", "owner/name"]` and the 900 s timeout; no `gh` in it.
- `test_a_zero_exit_with_the_landed_line_is_merged`, `test_a_zero_exit_without_the_landed_line_is_an_error`.
- `test_a_gate_refusal_is_refused`, once per gate-refusal stage (9).
- `test_a_failure_after_the_gates_is_an_error`: `dependabot_merge_failed`, `dependabot_merged_unverified` and an unknown stage.
- `test_a_bad_start_is_an_error`, `test_an_argument_error_with_no_verdict_is_an_error`, `test_a_hold_is_held`, `test_an_unknown_exit_is_an_error`.
- `test_an_unconfigured_driver_never_runs_anything`, `test_a_driver_without_the_mode_never_runs`, `test_a_driver_that_cannot_start_is_an_error`, `test_a_driver_that_runs_too_long_is_an_error_that_may_have_merged`, `test_a_pr_number_below_one_is_refused_before_any_run`.
- `test_reading_a_driver_that_cannot_be_read_raises`: `has_dependabot_mode` on a directory raises `OSError`, never answers False.
- `test_a_driver_that_cannot_be_read_is_an_error_and_never_runs`: a read that raises `PermissionError` is outcome `error` at stage `driver_unreadable`, says nothing was merged, and never reaches the runner.
- `test_a_failure_before_the_verdict_is_always_the_errored_outcome`: `dependabot_failure` builds outcome `error`, not merged, with the stage, detail and argv it was given.

`tests/unit/test_dependabot_review_loud_failure_4038.py`, class `TestMergeThroughTheExternalDriver4949`, with `_start_merge_driver` stubbed and every `run` command recorded:

- `test_the_driver_is_started_with_the_modes_own_argv`: one PR through `_process_pr_inside_worktree` starts the driver once with exactly `["/usr/bin/python3", "-I", <driver>, "--merge-dependabot-pr", "91", "--repo-slug", "o/r"]`; a zero exit with the landed line records `merged`; no command starts with `gh pr merge`.
- `test_each_driver_outcome_is_stated_with_no_per_pr_alert`, five cases: held (exit 3) and two gate refusals (exit 1) record `deferred`; `dependabot_merged_unverified` (exit 1) and a bad start (exit 2) record `errored`. Each reason is the stated outcome, stage, exit and detail; no alert is sent; exactly one record is held for the summary; no `gh pr merge`.
- `test_a_driver_that_cannot_merge_is_errored_and_never_started`: `AZ_MERGE_DRIVER` unset, and a driver without the mode, record `errored` and never start a process.
- `test_r1_a_refused_night_has_no_wrapper_block_and_no_merge_alert` (R1): a refusal at `dependabot_checks_pending` reaches `deferred`, the output holds zero `BLOCKED by the gh wrapper` lines and no `squash merge PR` alert is sent; the driver's verdict line is in the run log.
- `test_the_summary_names_each_unmerged_pr_once`: four PRs (merged, held, refused, error) give `merged, deferred, deferred, errored`; the summary text names each unmerged PR exactly once and the merged one not at all.
- `test_no_code_path_in_the_tool_builds_gh_pr_merge`: no list literal in `tools/dependabot_review.py` starts with `"gh", "pr", "merge"`, read by `ast`. Run against origin/main's file, the same walk finds 1; against this branch's, 0.

## Changed tests

- `test_site_1752_squash_merge_failure_stderr_and_alerts` became `test_site_1752_merge_driver_failure_is_loud_with_no_per_pr_alert`: a driver failure is `errored`, loud on stderr, and sends no alert (it was one alert per PR).
- The `squash_merge` stubs in `test_dependabot_outcomes.py`, `test_dependabot_review_loud_failure_4038.py`, `test_dependabot_fake_root_guard.py`, `test_dependabot_public_only.py` and `tests/unit/tools/test_dependabot_review.py` return an `Outcome` instead of a bool, since `squash_merge` now returns the stated outcome.

## Runs

- Targeted: `poetry run pytest tests/unit/test_dependabot_outcomes.py tests/unit/test_dependabot_review_loud_failure_4038.py tests/unit/test_dependabot_nightly_cleanup.py tests/unit/test_dependabot_fake_root_guard.py tests/unit/test_dependabot_public_only.py tests/unit/tools/test_dependabot_review.py tests/unit/test_merge_driver.py tests/unit/test_merge_driver_loud_failure.py`: 306 passed.
- `poetry run ruff check` on the eight changed Python files: 6 findings, the same 6 (5 DTZ005, 1 UP035) the files have on main.
- First full suite, at b6f22526: 3 failed, 18252 passed. All three were the fail-open audit finding the three new `except` handlers in `assemblyzero/core/merge_driver.py` (`has_dependabot_mode`, and two in `land_dependabot`) as new fail-open sites: `test_audit_gate_hygiene_4248.py::TestFilesUnparseableRemoved4251::test_t2_both_audit_tools_pass_check_and_strict`, `test_fail_open_audit.py::TestTheRepoGate::test_no_fail_open_site_is_new`, `test_fail_open_audit.py::TestTheRepoGate::test_a_new_fail_open_actually_trips_the_gate`.
- After the fix (64158673), those three plus `tests/unit/test_merge_driver.py`, `tests/unit/test_dependabot_review_loud_failure_4038.py` and `tests/unit/test_dependabot_outcomes.py`: 119 passed.
- `poetry run ruff check .` on the whole tree: 1739 findings, the same 1739 main has (compared by file, code and message); none new.
- Fresh full suite, `poetry run pytest` at 64158673, exit 0: 18258 passed, 0 failed, 66 skipped, 107 deselected, 6 xfailed, in 616.82 s.
