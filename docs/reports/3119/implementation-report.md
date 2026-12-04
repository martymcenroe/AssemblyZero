# Implementation report: batch D18 (issues 3119, 4935, 4939, 4942)

Lead issue: 3119. Branch `3119-audit-summary-janitor-commit`, cut from origin/main at 3952eb812c092a8bbcffbb3b8148eea0110a9862.

## #3119: the readiness audit's closing line gives all three counts

`tools/audit_fleet_auto_merge_readiness.py`. Checked against origin/main first: the issue's exit-code requirement is already met there. A run with any UNKNOWN repo returns 2, lists the UNKNOWN repos with their errors on stderr and alerts the operator. What remained was the closing line: a clean run ended with "All audited repos ready for auto-merge." and no count, and the failure path ended with the UNKNOWN list. The alert's cause gave the NOT_READY and UNKNOWN counts but not the READY count.

The change builds one tally, `READY=<n>, NOT_READY=<n>, UNKNOWN=<n>`, and uses it in three places:

- the alert's cause;
- a closing line on stderr after the alert on the failure path: `NOT READY FOR AUTO-MERGE: <tally> (UNKNOWN: could not be determined).`;
- the closing line on stdout on the clean path: `All audited repos ready for auto-merge: <tally>.`

The module docstring now lists the closing line and the exit codes 0, 1 and 2. The verdict logic, the TSV and the per-repo lines are unchanged.

## #4935: `--apply --create-pr` commits its fixes on the branch it pushes

`assemblyzero/workflows/janitor/fixers.py` and `graph.py`. Confirmed on origin/main by a test that failed: `create_fix_pr` ran `git checkout -b`, `git push -u origin` and `gh pr create` with no `git add` or `git commit` between them, and `n1_fixer` made its own commit only when `create_pr` was false. The pushed branch sat at `main`, and `README.md` stayed modified in the working tree.

- `create_fix_pr` takes a fourth argument, `files`. After `git checkout -b` it runs `git add -- <files>` and `git commit -m <message>`, both with `check=True`, inside the existing `try`, so a failure alerts the operator and raises, as a failed push already did. With no files it commits nothing. Its two existing callers in the tests, which pass three arguments, keep their behaviour.
- `n1_fixer` passes the files the fixer reports it changed: the `files_modified` of every applied `FixAction`, sorted and without repeats. When the fixer changed no file, it prints `janitor: the fixer changed no file; no pull request opened` and returns without making a branch, pushing or calling `gh`. Without this, a run whose only fixes are worktree prunes would push a branch with no commit and ask for an empty pull request, which is the defect this issue describes. This is a new default, chosen because it can be undone easily.

## #4939: the governance audit's `CANONICAL["strict"]` is the shared constant

`tools/test_governance_system.py` imports `REQUIRED_STATUS_CHECKS_STRICT` from `_branch_protection` and sets `CANONICAL["strict"]` to it, so test A07 compares against the same object the branch-protection writers send. It is imported the same way as `_pat_session`, which this module already imports with `tools/` on `sys.path`. `tests/unit/test_branch_protection_strict_3222.py` no longer has `LITERAL_ALLOWED`: its scan for literal `strict` values now covers every tool outside `done/`, this one included. Code only: the audit is run by the operator and was not run here, and no branch-protection tool was run.

## #4942 (filed by this batch): the branch name reads UTC

ruff reported DTZ005 at the branch name in `n1_fixer` on origin/main, and no issue recorded it, so this batch filed #4942. The name now uses `datetime.now(UTC)`, so it is the same whatever zone the machine is in. The format, `janitor/fixes-YYYY-MM-DD-HHMMSS`, is unchanged.

## Not changed

- `tools/run_janitor_workflow.py`: the `--create-pr` path runs through the graph and needed no change.
- `tools/_branch_protection.py`: read only.
- No distributable package changes behaviour, so the version stays 0.1.0.

## Found and filed separately

- #4943: `--repos` drops a name that is not in the listing without saying so, and a run that audits no repository closes with "All audited repos ready" and exits 0. Found by reading the code while working on #3119, and outside its requirements.
