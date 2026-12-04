# Implementation report: batch D16 (issues 4930, 4932)

Two fixes to the janitor workflow, both found while PR #4933 made its writes opt-in with `--apply`.

## Issue 4930: the dry run filed its GitHub report

`n2_reporter` in `assemblyzero/workflows/janitor/graph.py` never read `state["dry_run"]`. With unfixable findings it built the reporter, looked for an open "Janitor Report" issue and edited it, or opened a new one, through `gh`, with or without `--apply`.

Change:

- `n2_reporter` builds the report body and its severity as before, then, in a dry run, prints a header line and the body on stdout and returns `report_url` None and exit code 1. It never builds the reporter, so a dry run makes no `gh` call at all (not even the read-only `auth status` and `issue list`) and the local reporter writes no file under `janitor-reports/`. The report is printed whatever `--silent` says: `--silent` quiets only a successful run's summary, and a run with unfixable findings exits 1.
- `tools/run_janitor_workflow.py`: the `--apply` help and the module docstring no longer say the dry run still files the report; they say a dry run files no report and prints it instead.

## Issue 4932: `--apply` committed on the default branch

`tools/run_janitor_workflow.py --apply` without `--create-pr` committed its fixes on whatever branch was checked out.

Change:

- New `default_branch_refusal(repo_root)` reads the checked-out branch with `git symbolic-ref --quiet --short HEAD` and the remote's default with `git symbolic-ref --quiet --short refs/remotes/origin/HEAD`, and returns the reason to refuse, or None.
- `main()` calls it when `--apply` is given without `--create-pr`, after the git-repository check and before the graph runs, so no file is written. A refusal prints the reason on stderr with what to do instead (a feature branch, or `--create-pr`), alerts the operator as every other failure does, and returns the new exit code 4, `EXIT_REFUSED_BRANCH`. The module docstring and `main`'s docstring list it.

Where the issue left the behaviour open, the reversible default was taken: refuse.

- The default branch is the one `origin/HEAD` names, and `main` and `master` whatever the remote says. A repository without `origin/HEAD` is judged on those two names.
- A detached HEAD is refused: no branch can be named for the commit to land on.
- A failure of `git symbolic-ref HEAD` other than a detached HEAD is refused, with git's stderr.
- The refusal covers every `--apply` run without `--create-pr`, whatever `--scope` is, including a worktrees-only run that would prune and commit nothing.
- `--create-pr` is not refused: that path cuts its own branch.

## Found and filed

- `--apply --create-pr` never commits its fixes: `n1_fixer` skips `create_fix_commit` when `create_pr` is set and `create_fix_pr` only cuts a branch, pushes and opens the PR, so the PR carries no change and the fixes stay uncommitted. Filed as #4935; not fixed here.

## Files

- `assemblyzero/workflows/janitor/graph.py`: `n2_reporter` dry-run branch; module docstring.
- `tools/run_janitor_workflow.py`: `default_branch_refusal`, `EXIT_REFUSED_BRANCH`, the guard in `main()`, help text and docstrings.
- `tests/unit/test_janitor/test_dry_run_report_4930.py`: new, 7 tests.
- `tests/unit/test_janitor/test_default_branch_guard_4932.py`: new, 8 tests.
- `tests/unit/test_janitor/test_apply_gate_3235.py`: the `--apply` commit test now runs on a feature branch, since `main` is refused.
