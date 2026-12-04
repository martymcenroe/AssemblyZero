# Implementation report: ledger rows for three removed tools

Issues: the three loud-failure issues for `tools/deploy_auto_reviewer_workflow.py`, `tools/upgrade_auto_reviewer_caller.py` and `tools/deploy_cerberus_secrets.py` (#4041, #4118, #4044).

## What was checked against origin/main (bcc6f12f)

- None of the three files exists on main. `git log origin/main` shows `tools/deploy_auto_reviewer_workflow.py` and `tools/upgrade_auto_reviewer_caller.py` deleted by PR #4722, and `tools/deploy_cerberus_secrets.py` deleted by PR #4731.
- Requirement 1 and 2 (each site loud, no `# fail-open:` tag): the code is gone, so no site and no tag remains.
- Requirement 3 (baseline and `BASELINE_CEILING`): `tests/fixtures/loud_failure_baseline.json` holds no entry for any of the three files, and the ceiling comment already records the removals.
- Requirement 4 (ledger Fix column names the PR): live before this change; the 36 rows still showed the original planned fix.

## Change

`docs/audits/0908-loud-failure-sweep-ledger.md`: the Fix cell of 36 rows (23 for the workflow deployer, 5 for the caller upgrader, 8 for the secrets deployer) now reads `WON'T DO (PR #N): the file is removed`, the form the ledger uses for other removed tools. No other cell or line changed.
