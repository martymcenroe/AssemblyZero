# Implementation Report — Issues 3200, 3201, 3202, 3203, 3204

All five concern `tools/modernize_dependencies.py`. Each was checked against origin/main `07655bf3` before editing. Issues 3200, 3201 and 3202 were fully live. Issues 3203 and 3204 were partly addressed by PR 4853 (the rollback reinstall's return code and the `git add` result are checked, and a failed commit stops the run and exits 1); the parts still live are described under each.

## 3200: mutation was the default

On main a bare run called `poetry add` for every outdated package, reinstalled, tested and committed. Now:

- `--apply` is the only way into the update loop. `--apply`, `--dry-run` and `--report-only` are a mutually exclusive group, so `--apply --dry-run` is an argparse error (exit 2).
- A bare run, or `--dry-run`, lists the packages, writes the report with each status `dry_run`, prints that nothing was changed and how to apply, and runs no `poetry add`, `install` or `run` and no git command.
- `modernize()` itself defaults to the dry run: its `dry_run` parameter is replaced by `apply: bool = False`.
- No `--execute` or typed phrase: the source holds no banned command (`poetry add`, `poetry install`, `git add`, `git commit`, `git branch --show-current`, `git status --short` and `git symbolic-ref` are ordinary).

## 3201: commits carried no issue reference

- `--issue N` is required with `--apply`; without it argparse stops the run before any `poetry` or git command, with the message `--apply requires --issue N`. The value must be a positive integer.
- `commit_update` takes a keyword-only `issue` and writes the subject `deps: update <name> <old> -> <new>` followed by the closing keyword and the issue number in parentheses.
- The tool still commits rather than opening a pull request. The run's commits go on a branch the operator names (see 3202), and that branch lands through the merge driver like any other, so the pull request carries the issue reference there.

## 3202: no branch guard and no clean-tree check

Under `--apply`, `check_apply_preconditions` runs before discovery and before any change, and refuses (printing `ERROR: refusing --apply: ...`, alerting, exit 1) when:

- HEAD is detached (`git branch --show-current` prints nothing);
- the checked-out branch is not the one `--branch NAME` names (`--branch` is required with `--apply`, exit 2 without it);
- the checked-out branch is a default branch: always `main` and `master`, plus the remote's recorded default when `git symbolic-ref refs/remotes/origin/HEAD` gives one (its absence relaxes nothing);
- `git status --short` shows anything; every dirty line is named in the message.

A failing read-only git command in this check alerts and stops the run the same way.

Decision, named here: the tool does not create the run's branch. Creating or switching a branch moves the checkout's HEAD, which is the hazard this issue describes for a shared checkout, and the fleet's way to start work is a worktree cut from the default branch. The module docstring gives the `git worktree add --relative-paths -b <N>-deps ../<repo>-<N> origin/main` form, and the refusals say to cut a worktree.

Consequence to know: the default report path is `docs/reports/dep-modernization-<timestamp>.json` inside the checkout, so a dry run that writes its report there leaves an untracked file, and a following `--apply` in the same checkout is refused naming that file. Pass `--report-file` outside the checkout for the dry run, or commit the report.

## 3203: rollback failure (the parts still live)

On main a non-zero rollback reinstall already raised, but `subprocess.TimeoutExpired` from the 300-second limit was not caught inside the rollback, and either failure left the loop before `_save_report`, so no report named the package the run died on. Now:

- `restore_lockfiles` catches `TimeoutExpired`, decodes whatever output was captured (bytes on POSIX), prints it, alerts, and raises `ModernizationError` from it. The limit is the module constant `ROLLBACK_INSTALL_TIMEOUT_SECONDS = 300`.
- The loop's rollback goes through `_rollback`, which on a `ModernizationError` records the package as `rollback_failed` with the error and counts it under `failed` before the error propagates.
- `modernize()` catches `ModernizationError` from the loop, writes the report and prints the summary, then re-raises; `main()` exits 1.

## 3204: failed commit reporting (the parts still live)

On main a failed `git add` raised out of the loop before the report was written, and a failed commit was counted under `failed`, with git's stderr printed but not kept in the report. Now:

- A failed `git add` is recorded as `stage_failed` with the error (which carries git's stderr), counted under `failed`, and the report is written before the run stops (the same path as 3203).
- `commit_update` returns `(committed, detail)`; on failure the detail is `rc=<n>: <git stderr>`.
- A failed commit is recorded as `commit_failed` with that detail, in its own summary bucket `uncommitted`, and no longer under `failed` or `updated`. The run prints `NOT COMMITTED: ... left changed in the working tree`, never `OK:`, alerts, and stops the remaining updates.
- The summary line reads `<n> updated, <n> uncommitted, <n> failed, <n> skipped out of <n>`, and `main()` exits 1 when `failed` or `uncommitted` is above zero.

## Tests changed

- New: `tests/unit/tools/test_modernize_dependencies_safety_3200.py`, 15 tests that drive `main()` against a real git repository with a real `pyproject.toml` and `poetry.lock` in pytest's `tmp_path`. Only the `poetry` binary is a stand-in, a small Python program first on `PATH` that logs each call and acts on the test's environment variables. Git is real throughout: the branches, the detached HEAD, a held `.git/index.lock` for the `git add` failure and a refusing pre-commit hook for the commit failure.
- `tests/unit/tools/test_modernize_dependencies.py`: the three loop tests now pass `apply=True`, an issue and a branch, in a real repository on a feature branch; `commit_update`'s stand-in returns the new tuple; the two dry-run tests drop the removed `dry_run` argument.
- `tests/unit/test_ops_tools_loud_failure_4046.py`: the three loop tests run through a helper that builds the same kind of repository and calls `modernize(apply=True, ...)`; the `git add` test passes `issue`; the commit-failure test is renamed `..._records_uncommitted_...` and asserts the `uncommitted` bucket and the carried error.

## Audits and version

No file under `assemblyzero/` changed. Every new `except` block in the tool re-raises after alerting or recording. The three audit tests pass (see the test report). The package version stays at `0.1.0`: the tool runs from this checkout and is not part of a released package.
