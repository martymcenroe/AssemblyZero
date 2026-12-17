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
| exit 0 without the landed line, exit 1 at any other stage, exit 2, any other exit, not configured, no Dependabot mode, could not start, timed out | error |

`tools/dependabot_review.py`: see the section below, filled in with the tool's change.
