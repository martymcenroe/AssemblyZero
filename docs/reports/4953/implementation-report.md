# Implementation report, issue 4953

Source: the AssemblyZero docs batch session, 2026-12-04. The operator ruled on 4780 that the runbooks should be updated.

## Change

Twenty-four runbook lines moved from the old Windows Projects folder to the Ubuntu Projects root, each with `<repo>` in the repository's place:

- docs/runbooks/0801-orchestrator-workflow.md: line 190.
- docs/runbooks/0903-windows-scheduled-tasks.md: lines 62 and 63 (the table rows use the `\\wsl.localhost\Ubuntu\home\mcwiz\Projects\<repo>` spelling that the earlier part of 4780 used in that table).
- docs/runbooks/0931-fleet-branch-cleanup.md: line 33.
- docs/runbooks/0950-dependabot-stuck-repos.md: lines 45, 50, 58, 66, 74, 80, 107, 152, 157, 165, 174, 184, 192, 279, 284, 292, 300, 308, 309 and 310.

All 24 lines are in docs/; none is in a program. No test or baseline file pins these lines (fixed-string search of tests/, tools/ and assemblyzero/ for the four runbook names found nothing).

## Left as written

Other lines in these runbooks that spell the old folder name files at the Projects root itself (scheduled-task scripts, logs and the universal rules file), not a repository's location. They are outside the 24 lines.
