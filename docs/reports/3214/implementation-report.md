# Implementation report: batch D66 (#3214, #3224)

Worktree `../AssemblyZero-3214`, branch `3214-d66-orchestrate-flag-pairs-required-check`, cut from origin/main `63f9c24d`, the tip the order was written at. D64 (`../AssemblyZero-3176`) and D65 (`../AssemblyZero-3181`) were built and unlanded at the cut; their diff listings were repeated before the first edit and name none of this batch's files.

## #3214: orchestrate.py refuses each contradictory flag pair

`tools/orchestrate.py`:
- The six flag declarations (202-207 at `63f9c24d`) are now three groups, each `parser.add_mutually_exclusive_group()` holding its pair with the same flag names, `action`, `default` and help text: `--skip-lld` with `--no-skip-lld`, `--skip-spec` with `--no-skip-spec`, `--gate-pr` (still `default=None`) with `--no-gate-pr`. One comment above them says each pair is mutually exclusive, so a contradictory invocation is refused by argparse (exit 2) before anything runs, and `--gate-pr --no-gate-pr` can no longer resolve silently to no human gate.
- The override block (236-247 at `63f9c24d`) is unchanged: with the groups at most one flag of each pair is set, so its order no longer decides anything.

## #3224: the branch-protection remediator requires the issue-reference check by name

`tools/_branch_protection.py`: new `REQUIRED_CHECK_CONTEXT_FRAGMENT: str = "issue-reference"`, with a comment that a required status check satisfies the fleet's issue-reference gate when its context contains this text (both `pr-sentinel / issue-reference` and the bare `issue-reference` do), and that the governance audit's A06 and the remediator read it from here so they agree. The module docstring names it.

`tools/test_governance_system.py` (two lines): line 52 also imports `REQUIRED_CHECK_CONTEXT_FRAGMENT`; line 73, `CANONICAL["context_must_contain"]`, is now that name instead of the literal. The comment at 71-72 and A06 are untouched.

`tools/remediate_fleet_branch_protection.py`:
- Line 52 also imports `REQUIRED_CHECK_CONTEXT_FRAGMENT`.
- New helper `_required_contexts(rsc)`: the strings in `contexts`, then the `context` of each dict in `checks`, keeping only `str` values, in that order, a repeat dropped.
- `summarize_protection` carries `required_contexts` by name: `[]` for an unprotected branch, `_required_contexts(rsc)` for a protected one. `has_status_checks` stays.
- `diff_lines`: the `NONE ->` delta still fires when there is no check at all. Otherwise, when no entry of `required_contexts` contains the fragment (a missing key counts as none), it appends `required_status_checks: <contexts> -> [pr-sentinel / issue-reference] (no required check contains 'issue-reference')`. A repo requiring only `build` is now planned for, and PUT under `--apply`, instead of reported as compliant.

## Departures from the order and the issues

1. #3214, default 1: argparse's own mutual-exclusion error (`not allowed with argument`) and exit 2, not `tools/new_repo.py`'s hand-written message and exit 1 the issue cites as precedent; the issue's own fix names the group. The override block 236-247 is left as it is.
2. #3224, default 2: `has_status_checks` stays and `required_contexts` is added beside it, because the existing remediator tests read `has_status_checks`; a repo with no check keeps the `NONE ->` delta text.
3. #3224, default 3: a check satisfies the gate when its context contains `issue-reference` (A06's rule, which accepts both forms its comment allows), read over both `contexts` and `checks[].context`, since GitHub reports a required check under either.
4. #3224, default 4: the fragment lives in `tools/_branch_protection.py` and both A06's `CANONICAL` and the remediator read it, as #3222 did for `strict`; the remediator does not import the governance audit module, so the issue's "import A06's predicate" is met by a shared constant, not a shared function.
5. #3224, default 5: a summary without `required_contexts` gets the delta (fails closed), so the one hand-built strict summary in `tests/unit/test_remediate_fleet_branch_protection.py` (`test_diff_strict_repo_returns_empty`) gains the line `"required_contexts": ["pr-sentinel / issue-reference"],`.
6. Default 6: the remediator tests patch only `GH_API`, `TARGET_REPOS` and `classic_pat_session`; the orchestrator tests patch nothing.
7. #3224: the issue's "Not established" (whether any target repository carries a wrong-named required check) was not checked: it needs live GitHub.
8. The order gave `tools/test_governance_system.py` two changed lines. The import at 52 is a parenthesized four-line import naming both constants, in that file and in the remediator (52 at `63f9c24d`; the order cites it as 51), because ruff's I001 refused the one-line form of either; so that file changes five lines (four for 52, one for 73), not two.
9. Outside the order, allowed by the coordinator: one added line in `tests/unit/test_governance_canonical_strict_4939.py`, in `test_requirement_1_canonical_strict_follows_the_shared_module`, after the stand-in's `REQUIRED_STATUS_CHECKS_STRICT` line: `stand_in.REQUIRED_CHECK_CONTEXT_FRAGMENT = "issue-reference"`. The test puts a stand-in `_branch_protection` module in `sys.modules` and loads the audit, whose import now also names `REQUIRED_CHECK_CONTEXT_FRAGMENT`; without the attribute the load raised `ImportError` before the test's assertion ran. No assertion there or anywhere is changed, removed, skipped or weakened.

No version bump (0.1.0).
