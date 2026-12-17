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
