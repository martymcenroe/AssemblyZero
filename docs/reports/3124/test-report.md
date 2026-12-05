# Test report: batch D61 (#3124, #3141)

Logs are in `data/scratch-2026-12-04-d61/` of the primary checkout. Every test runs the tool's real `main` in process on real files under pytest's `tmp_path`. For the three audits only the GitHub boundary is replaced, as `tests/unit/test_remaining_audits_loud_failure_4650.py` replaces it (`list_repos` or `list_user_repos`, `classic_pat_session`, and the per-repository audit function); the review's tests are the existing ones, through their own `_main_harness`. Nothing reaches GitHub and no fleet tool runs as a child process. The autouse `operator_alerts` fixture records alerts. Repository files are read relative to the test file.

New files:
- `tests/unit/test_fleet_outcome_3124.py`, 22 tests: (a) `case01` to `case06`, the exit code for (checked, failed, not determined, deferred) = (3,0,0,0) 0, (3,1,0,0) 1, (3,0,1,0) 2, (3,1,1,0) 2, (3,0,0,2) 0, (0,0,0,0) 0, and the three constants are 0, 1, 2; (b) the closing line with every count, and without the `deferred` clause and with the noun `items`; (c) five impossible tallies (each count negative, and more outcomes than items checked) raise `ValueError` naming each count; (d) for each of the four tools, an `ast` check that it imports `FleetOutcome` from `tools._fleet_outcome` and that its `main` builds one and calls `exit_code()`, and that every `tools/*.py` importing it is one of the four; (e) a branch-protection run with two STRICT repositories exits 0 and its stdout ends with the closing line; a STRICT and a WEAK repository exit 1, the closing line ends stderr and the alert says `audit exited 1`; a rulesets run with one errored repository of two exits 2 and stderr holds `1 not determined`; a readiness run with one NOT_READY and no UNKNOWN repository exits 1 and keeps its #3119 closing line.
- `tests/unit/test_clean_transcript_refuses_own_output_3141.py`, 5 tests: (f) a first run on `session.raw` exits 0, writes `session.clean` and `session.user` and leaves the raw unchanged (control); (g) a rerun on `session.clean` exits 1, stderr holds `ERROR` and `session.clean`, one alert, and both outputs and the raw are byte-for-byte as before; (h) the same for `session.user`; (i) with `session.clean` a symlink to `session.raw`, a run on the raw exits 1 and the raw is unchanged; (j) `session.clean.raw` is not refused and writes `session.clean.clean` (control: the refusal is by path, not by name).

Changed assertions (the exit-code scheme changes them; nothing else in those files changed):
- `tests/unit/test_remaining_audits_loud_failure_4650.py` 407, `test_301_policy_failures_emit_error_stderr_and_alert`: `rc == 2` to `rc == 1` (its one repository is WEAK, none UNKNOWN).
- the same file 486, `test_272_listing_rulesets_error_logs_stderr_alerts_and_exits_1` renamed `..._exits_2`: `rc == 1` to `rc == 2` (the listing error makes the repository errored, reaching the end-of-run tally).
- the same file 513, `test_356_any_repo_error_returns_1_and_alerts` renamed `test_356_any_repo_error_returns_2_and_alerts`: `rc == 1` to `rc == 2`.
- `tests/unit/test_dependabot_outcomes.py` 325 (`test_main_summary_names_every_processed_pr`) and 437 (`test_main_counts_the_reviews_posted_whatever_the_outcome`): `exc.value.code == 1` to `== 2`.
- `tests/unit/test_dependabot_review_loud_failure_4038.py` 547: `exc.value.code == 1` to `== 2`.

## Before the fix (untouched code), `tests-before-fix.txt`

The two new files and the three changed files: 31 failed, 115 passed. The 22 #3124 tests fail for the reason the change addresses (no `tools._fleet_outcome` module; no tool imports it; the branch-protection closing sentence; WEAK-only and NOT_READY-only exit 2, errored rulesets exit 1); (g), (h) and (i) fail because `main` returns 0 and rewrites its input; (f) and (j) pass (controls); the six changed assertions fail on the old codes.

## After #3124, `tests-after-3124.txt`

The #3124 file with the 4650, 3119, branch-protection, rulesets, fleet-readiness, 3121, both Dependabot outcome and loud-failure files, both `test_dependabot_review.py` files, `test_path_constants_absolute.py`, `test_cwd_independence_4279.py` and `test_headless_tools_widen_stdout.py`: 432 passed, 0 failed.

## After #3141, `tests-after-3141.txt`

The #3141 file with the 4128, 3265/3266 and 4921 files, `test_path_constants_absolute.py` and `test_cwd_independence_4279.py`: 58 passed, 0 failed.

## After the last edit, `tests-after.txt`

Both sets together, rerun after the review's import was moved for ruff: 484 passed, 0 failed.

## Audits and ruff

`audits.txt`: `test_fail_open_audit.py`, `test_gate_registry.py`, `test_audit_gate_hygiene_4248.py`: 108 passed.

`ruff-after.txt`: the six tools, the two new test files and the three changed test files: 7 findings, none in lines this batch wrote (five DTZ005 `datetime.now()` in `tools/dependabot_review.py`, two DTZ001 in the 4650 file). `ruff-origin.txt`: origin/main's copies of the eight existing files, written by redirect into the scratch folder and checked under their own paths: the same 7 findings (the review's one line earlier). The change adds no finding.

## Full unit suite

Run by the lander after rebasing the branch onto origin/main `3fd60f07`, `full-suite.txt`, rootdir the worktree: 18026 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed, 39 warnings in 669.29s (0:11:09), exit 0.
