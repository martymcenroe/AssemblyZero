# Implementation report: batch D17 (issue 3222)

Issue 3222 found five tools that write branch protection holding two different values for `required_status_checks.strict`, two of them writing `true` against the `false` that the governance audit's test A07 asserts.

## What origin/main held

Checked on origin/main at d54242f1 before any edit:

- Standard 0016, section 3 (`docs/standards/0016-pr-sentinel-system-architecture.md`, line 189) gives `required_status_checks.strict` as `false`: "Do not require branch to be up-to-date before merge". The issue had not established which value the standard gives; it is `false`, so the two `true` writers are the divergent ones.
- `tools/test_governance_system.py` line 68: `CANONICAL["strict"]` is `False`, and A07 (line 1015) compares the deployed value with it.
- Of the five files the issue names, three remain. `tools/remediate_fleet_branch_protection.py` line 76 and `tools/fix_branch_protections.py` line 212 wrote `True`; `tools/new_repo.py` line 2325 wrote `False`. The other two, `tools/deploy_auto_reviewer_fleet.py` and the single-repository remediation script, were deleted from main by PR #4442 (commit 0fff609c), so they write nothing.
- `tools/sentinel_migrate.py` also builds a protection body, but copies `strict` from the repository's current protection on purpose (it changes only the required check). It holds no value of its own and is left as it is.

## Change

- New `tools/_branch_protection.py` holds `REQUIRED_STATUS_CHECKS_STRICT = False`, citing standard 0016 section 3 as the authority. It follows the other `tools/_*.py` shared helpers (`_npm_manifest.py`, `_pat_session.py`).
- `tools/remediate_fleet_branch_protection.py`: `TARGET_CONFIG["required_status_checks"]["strict"]` is the shared constant. Its PUT now sends `false`.
- `tools/fix_branch_protections.py`: the payload `set_branch_protection` PUTs takes `strict` from the shared constant. Its PUT now sends `false`.
- `tools/new_repo.py`: `configure_branch_protection` takes `strict` from the shared constant, imported the way the file imports its other `tools/` helpers. Its PUT still sends `false`.

No tool was run, not even as a dry run, and no repository's branch protection was read or changed. The tools write a guard surface, so they are proven by reading their code and by tests that read the body each one sends.

## Left for a follow-up

The issue also asked that `tools/test_governance_system.py` import the same constant for `CANONICAL["strict"]`. This batch may not edit that file, so the audit keeps its own `False` literal, held to the shared constant by a test that fails if the two part. Follow-up: #4939.

Not part of this issue and already tracked elsewhere: `fix_branch_protections.py` requires zero approving reviews against the standard's one (#3163), and its read-back verifies only some of the fields it wrote (#3165).
