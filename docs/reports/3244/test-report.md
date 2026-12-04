# Test Report — Issues 3244, 3245, 3247, 3249

## Verification Commands and Results

1. **The new tests against the unchanged tools (red)**
   - The four tool files were stashed by path in the worktree, leaving them at origin/main `4c65d34d`, and the new tests were run:
     `poetry run pytest tests/unit/test_speedrun_clean_check_timeout_3244.py tests/unit/test_speedrun_roll_fresh_not_rebound_3249.py tests/unit/test_speedrun_reset_issue_zero_3247.py::test_a_non_positive_issue_is_refused_before_anything_is_read[False-0] tests/unit/test_speedrun_reset_issue_zero_3247.py::test_a_non_positive_issue_is_refused_before_anything_is_read[True-0] tests/unit/test_speedrun_new_attempt.py::TestOutcome::test_the_verified_headline_does_not_claim_the_checkout_moved -q -p no:cacheprovider`
   - Result: `10 failed, 1 passed`.
     - 3244: `_run() got an unexpected keyword argument 'timeout'`; no `_timeout_for`; the stdin test read `'typed-at-the-wrapper-console\n'` through `_run` where it must read nothing; the two hung-remote tests stopped at the missing `NETWORK_TIMEOUT_SECONDS`.
     - 3245: the headline was `VERIFIED: boostgauge is on 'hardening-run-12'.`
     - 3247: `--issue 0` did not raise `SystemExit`; it read the run-log as the sweep does.
     - 3249: both source checks reported `ensure_base` rebinding `fresh` at line 756.
     - The one pass is the detector self-test in the 3249 file, which checks the checker on a fixed snippet and passes on either side by design.
   - The `-4` cases of the 3247 test were left out of the red run: on main `-4` is truthy, so it takes the single-issue dry run, whose plan asks GitHub about the fixture's repo.
   - The stash was applied back, its paths listed and the working tree compared with it (no difference), and then dropped.

2. **The new tests and every existing test of the touched tools, plus the three audit tests (green)**
   - Command:
     `poetry run pytest tests/unit/test_speedrun_clean_check_timeout_3244.py tests/unit/test_speedrun_roll_fresh_not_rebound_3249.py tests/unit/test_speedrun_reset_issue_zero_3247.py tests/unit/test_speedrun_new_attempt.py tests/unit/test_speedrun_clean_check.py tests/unit/test_speedrun_clean_check_base_ref.py tests/unit/test_clean_check_committed_artifacts.py tests/unit/test_clean_check_declared_base.py tests/unit/test_medium_tools_loud_failure_4029.py tests/unit/test_branch_decoration_parsing.py tests/unit/test_speedrun_reset.py tests/unit/test_speedrun_reset_loud_failure_4108.py tests/unit/test_speedrun_reset_readonly.py tests/unit/test_speedrun_reset_safety.py tests/unit/test_speedrun_reset_verify.py tests/unit/test_stage_finality_launcher.py tests/unit/test_fail_open_audit.py tests/unit/test_gate_registry.py tests/unit/test_audit_gate_hygiene_4248.py -q -p no:cacheprovider`
   - Result: `353 passed, 1 warning`. After the lint fixes below, the new files, `test_speedrun_new_attempt.py`, `test_speedrun_clean_check.py`, `test_medium_tools_loud_failure_4029.py` and the three audit tests were run again: `218 passed, 1 warning`. The audit tests scan `tools/`, so they cover this change.

   What each requirement's tests assert, with real git, real files and real child processes:
   - 3244: a child sleeping 10 s under a 0.5 s bound returns in under 5 s with code 124 and stderr `timed out after 0.5s: <the command>`; `gh`, `git fetch` and `git ls-remote` get the network bound and local git calls the shorter one; a child run through `_run` reads an empty stdin although its caller's stdin holds text; against an origin whose transport hangs, `find_remote_branch_debris` returns exactly `ERROR: git ls-remote failed: timed out after 1s: git ls-remote --heads origin`, and `main` exits 2 in under 7 s with both the `ls-remote` and the `fetch` timeouts named.
   - 3245: after a real `--apply`, the only `VERIFIED:` line is `VERIFIED: 'hardening-run-12' is established for boostgauge.`, the checkout is on `main`, and the checkout line still says so.
   - 3247: `--issue 0` and `--issue -4`, with and without `--execute`, exit 2 with `--issue must be a positive issue number, got <N>` and print neither the run-log line nor a reset plan.
   - 3249: no function in `tools/speedrun_roll.py` that takes `fresh` binds it again, and `ensure_base` in particular does not.

3. **Linter**
   - Command: `poetry run ruff check` on the four tool files and `tests/unit/test_speedrun_new_attempt.py` on origin/main, and on those five plus the three new test files on this branch.
   - Result: origin/main has 2 findings, both `DTZ005` on `datetime.now()` in `tools/speedrun_roll.py` (lines 217 and 1864). The branch has the same 2 (lines 217 and 1866, moved by the two comment lines added in `ensure_base`). The first branch run also showed one `I001` in `speedrun_clean_check.py`, one `SIM114` and two `RUF100` in the new test files; all four were fixed before the green rerun. The change adds no finding.

4. **Full unit suite**
   - Command: `PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q`, run once in the worktree after the last code and report edit.
   - Result: given in the pull request body, which is written after the run.
