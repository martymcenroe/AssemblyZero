# Test report: batch D38 (issues 3054, 3055, 3056)

Every new test drives the real N4 code. The 3054 tests use real child
processes: a `git` shim (a `#!/bin/sh` file that `exec`s `sleep 30`) alone on
PATH, an empty directory as the whole PATH for the missing git, and real git
repositories in pytest's `tmp_path` for the guards; the only patch is the
timeout constant, set to one second. No mock is written to make a test pass.

Logs are kept in the batch's scratch folder (`data/scratch-2026-12-04-d38/`
in the primary checkout).

## New test files

- `tests/unit/test_n4_git_query_bounded_3054.py` (8 tests)

## Against the untouched code

`new-tests-before-fix.txt` (the three new files together): 33 failed,
5 passed.

- 3054: 5 fail. A hanging git is waited for to its end (30 seconds) and
  answered True, so no `TimeoutExpired` is raised; the constant does not
  exist; a missing git raises `FileNotFoundError` with no ERROR line; with the
  hanging git, `_should_skip_existing_file` answers False and
  `resolve_change_type` answers "Modify" instead of raising. 3 pass, as
  guards: a missing git already left both callers as an exception, a tracked
  and an untracked file keep True and False, and a directory that is not a
  repository still raises `CalledProcessError`.

`existing-tests-before.txt`: the existing files named by the order and the
three audit tests, before any edit: 340 passed.

## After each fix

- 3054 (`3054-after-fix.txt`): the 3054 file with
  `test_orchestrator_loud_failure.py`, `test_implementation_base_collision.py`,
  `test_impl_skip_guard.py`, `test_implement_code_timeout.py` and
  `test_modify_on_missing_is_an_add.py`: 72 passed.

## Full unit suite

SUITE_PENDING.
