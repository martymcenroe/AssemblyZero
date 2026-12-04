# Test report: batch D16 (issues 4930, 4932)

## New tests: 15

| File | Tests | Issue |
|------|-------|-------|
| `tests/unit/test_janitor/test_dry_run_report_4930.py` | 7 | #4930 |
| `tests/unit/test_janitor/test_default_branch_guard_4932.py` | 8 | #4932 |

Nothing is mocked. A stand-in `gh` on PATH, a Python script written into pytest's tmp_path, records every call it gets and answers `auth status`, `issue list`, `issue create`, `issue edit` and `pr create` as the real one would; the real `GitHubReporter` and `create_fix_pr` run it as a child process, so nothing reaches GitHub. The run tests drive `main()` inside real git repositories in tmp_path: the links probe's `git ls-files`, the fixer's `git add` and `git commit`, the guard's `git symbolic-ref` reads and the `--create-pr` push (to a bare repository in tmp_path) all run as real child processes. The tests read the files, `HEAD`, the branch refs and `git status` afterwards.

- #4930: `n2_reporter` with `dry_run` true, with and without an open report, makes neither `issue create` nor `issue edit` and prints the body; a control shows a non-dry run makes each through the stand-in; `main()` without `--apply` and the default github reporter exits 1, files nothing and prints the report; the `--apply` help and the module docstring no longer say the report is still filed.
- #4932: `--apply` is refused with exit 4 on `main`, on `master`, on a `trunk` that `origin/HEAD` names, and on a detached HEAD, with the file, `HEAD` and the working tree unchanged and the reason on stderr; on a feature branch it commits there and `main` is unmoved; a dry run on `main` and `--apply --create-pr` on `main` are not refused; exit code 4 is distinct and both docstrings list it.

Changed: `test_apply_writes_the_fix_and_commits_it` in `tests/unit/test_janitor/test_apply_gate_3235.py` switches to a feature branch before `--apply`, since `main` is now refused.

## Against the code on origin/main

The new tests were run in the worktree before any code change (log `old-code-new-tests-2.txt` in the batch scratch folder): 10 of the 15 failed and 5 passed.

- #4930: 5 of 7 failed (the dry run called `issue create` or `issue edit`; the help and docstring said the report is still filed). The 2 that passed are the non-dry-run controls, which prove the stand-in records a filing.
- #4932: 5 of 8 failed (`--apply` returned 0 and committed on `main`, `master`, `trunk` and a detached HEAD; exit code 4 did not exist). The 3 that passed are the feature-branch commit, the dry run on `main` and `--create-pr` on `main`, which guard the fix against refusing what it should allow.
- The edited 3235 test passed on the old code.

## Targeted runs on the new code

`tests/unit/test_janitor/`, `tests/unit/test_janitor_loud_failure_4583.py` and the three audit tests (`test_fail_open_audit.py`, `test_gate_registry.py`, `test_audit_gate_hygiene_4248.py`): 285 passed, 0 failed. `tests/unit/test_janitor_workflow.py` and `tests/unit/test_alert_channel_at_start.py`: 18 passed, 0 failed.

`ruff check` on the five touched Python files: one finding, DTZ005 (`datetime.now()` without `tz`) at the branch name in `n1_fixer`, which the same file on origin/main has at the same line; the change adds none. `tools/run_janitor_workflow.py` and the 3235 test are clean, as on origin/main.

## Full unit suite

`PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q`, run once after the last code edit: 17047 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed, in 632 seconds.
