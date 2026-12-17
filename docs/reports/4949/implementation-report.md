# Implementation report: #4949, the nightly Dependabot review merges through the external merge driver

The operator's ruling on #4949 routes the nightly Dependabot review's merge through the external merge driver's Dependabot mode, once that mode is deployed, and leaves the `gh` wrapper untouched. The ruling's three cleanup items landed in PR #5112 (#5107, #5108, #5109); this change is the merge routing only.

## The gate

The mode is deployed: the external merge driver's file holds the fixed string `merge-dependabot-pr` 9 times (`grep -c -F`, 2026-12-16 21:44 CST). Its interface was read from its argument definitions and verdicts; the driver was never started in that mode.

## The mode's interface, as read

- Command line: `/usr/bin/python3 -I <driver> --merge-dependabot-pr N --repo-slug OWNER/NAME`. N is a positive PR number, digits only; OWNER/NAME is strict. The mode takes no other flag: any landing flag beside it is an argument error.
- It refuses a start that is not isolated (`python -I`).
- It prints one verdict line, `[OK] stage=landed`, `[FAIL] stage=<stage>` or `[HELD] stage=held_for_operator`, then that run's detail, a run-record line and `exit_code=N`.
- Exit codes: 0 landed (squash merged and confirmed on the base by GitHub's compare), 1 not landed, 2 bad start or argument error, 3 held.
- Stages at exit 1: the gates' refusals before any merge call (`dependabot_not_open`, `dependabot_not_dependabot`, `dependabot_not_approved`, `dependabot_unreadable`, `dependabot_read_timed_out`, `dependabot_checks_failed`, `dependabot_checks_pending`, `dependabot_workflow_file`, `dependabot_protected_path`), a merge that did not go through (`dependabot_merge_failed`) and a merge whose squash was not confirmed on the base (`dependabot_merged_unverified`).

## What changed

`assemblyzero/core/merge_driver.py` gains `land_dependabot`, which reads the driver's path from `AZ_MERGE_DRIVER` as `land` does, checks that the driver's text carries `--merge-dependabot-pr`, starts it once with the argv above (timeout 900 s) and returns a `DependabotLanding` holding one of four outcomes:

| Driver result | Outcome |
|---|---|
| exit 0 with `[OK] stage=landed` | merged |
| exit 3 | held |
| exit 1 at a gate-refusal stage | refused |
| exit 0 without the landed line, exit 1 at any other stage, exit 2, any other exit, not configured, driver could not be read, no Dependabot mode, could not start, timed out | error |

Every failure before the driver's verdict (not configured, `driver_unreadable`, `no_dependabot_mode`, `could_not_start`, `timed_out`) is built by one function, `dependabot_failure`, so each is the same errored outcome. `has_dependabot_mode` raises when the driver cannot be read instead of answering False, so an unreadable driver is reported as unreadable, not as one without the mode. The repository's fail-open audit (`tools/audit_fail_open.py`) found the first cut's three `except` handlers to be new fail-open sites, because each returned a value it could not tell from a result; each now returns `dependabot_failure(...)`, which the audit reads as a reported failure, so the audit's baseline and tests are unchanged.

`tools/dependabot_review.py`:

- `squash_merge(pr_number, repo)` calls `land_dependabot` with `_start_merge_driver`, the tool's one process boundary for a merge, and returns an `Outcome`: merged becomes `merged`; held and refused become `deferred` (the approval stays and the next night asks again, as R1's "stated deferred outcome" reads); error becomes `errored`. The reason names the outcome, the driver's stage, its exit code and its detail. The driver's lines are printed into the run log, each prefixed `[merge driver]`. The `gh pr merge` call and the `gh api .../pulls/N --jq .merged` re-read after it are gone: the driver confirms the squash on the base itself.
- An outcome other than merged sends no alert. `squash_merge` holds one record for it in `RUN_ALERTS`, so the night's one summary email (#5108) names the PR once; outside a run nothing is held and nothing is emailed. The summary's heading now reads "Failures and unmerged PRs held for this summary", and the no-errored-item email says "failure(s) or unmerged PR(s)".
- `_process_pr_inside_worktree` prints `ERROR:` to stdout and stderr for an errored merge, `DEFER:` for a deferred one, and returns the driver's outcome; the `squash merge PR` alert is gone.
- No `gh pr merge` call remains in the tool; the module docstring and the `wait_for_mergeable` docstring no longer describe one.

`docs/runbooks/0911-dependabot-pr-audit.md` (v2.5): step 6e, the Summary's outcome descriptions, a new section "Merging through the external merge driver" with the outcome table, and a history row. It says the night's environment must set `AZ_MERGE_DRIVER`.

## Not changed

- The `gh` wrapper, by the ruling.
- The version, as PR #5102 left it.

## Found, not changed

- Nothing in this repository sets `AZ_MERGE_DRIVER` for the night: the scheduled task's wrapper lives outside it (runbook 0911 §Daily Schedule, #2156). Until the night's environment sets it, every approved PR is recorded errored as not configured, and nothing merges.
- The mode starts under `/usr/bin/python3`, as the ruling says. Runbook 0911 still describes the night as a Windows scheduled task; a night run where `/usr/bin/python3` does not exist records every approved PR errored at `could_not_start`.
- The driver's checks gate is stricter than the tool's `mergeable_state` wait: a PR whose non-required checks fail (`unstable`) is refused at `dependabot_checks_failed` and deferred, where `gh pr merge` used to merge it.
