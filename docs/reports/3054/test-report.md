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
- `tests/unit/test_n4_halt_events_name_repo_and_reason_3055.py` (24 tests).
  `orchestrator.emit` is replaced by a recorder, as `test_telemetry_events.py`
  does, and the model by the `FakeModel` seam the N4 tests use; each of the
  ten halts is reached for real (a `[NON-RETRYABLE]` reply, an `HTTP 529`
  reply with no retry left, a summary, a reply with no code block, a reply
  that fails validation, `max_retries=0`, an edit-script answer with no edit
  blocks on every attempt, a Delete then a Modify of one file, an LLD of
  800,000 characters, and a directory where the atomic write's temp file
  goes). A static test parses `orchestrator.py` with `ast` and fails if any
  halt emit sends a constant repo or reuses a reason.

- `tests/unit/test_n4_plan_over_cap_halts_3056.py` (6 tests): real git
  repository and real `implement_code`, plans of 50, 51 and 55 Add files; one
  test runs the registry walker and checks a halt row names the site.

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

- 3055: 23 fail. Each of the ten halts sends `repo=""` and
  `max_retries_exceeded` (10); with no `repo_root` the seven optional-root
  halts fail on the reason (7); the ten reasons are one (1); a `repo_root` that is
  not four parents above `audit_dir` is replaced by that ancestor, and with no
  `repo_root` the strike names a path taken from `audit_dir` (2); the three
  static checks find `repo=""`, the shared reason and `audit_dir.parent` (3).
  1 passes as a guard: with `repo_root` equal to `audit_dir`'s fourth parent
  the old arithmetic gave the same answer.

- 3056: 5 fail. Plans of 51 and 55 run on their first fifty (the model is
  called, files are written, no message names a dropped path), no ERROR line,
  no `MAX_PLAN_FILES`, and the walker finds no "Plan has" site. 1 passes as a
  guard: a plan of fifty reaches the model.

`existing-tests-before.txt`: the existing files named by the order and the
three audit tests, before any edit: 340 passed.

## After each fix

- 3054 (`3054-after-fix.txt`): the 3054 file with
  `test_orchestrator_loud_failure.py`, `test_implementation_base_collision.py`,
  `test_impl_skip_guard.py`, `test_implement_code_timeout.py` and
  `test_modify_on_missing_is_an_add.py`: 72 passed.
- 3055 (`3055-after-fix-before-assertion-edit.txt`): the 3055 file with
  `test_telemetry_events.py`, `test_orchestrator_loud_failure.py`,
  `test_retry_mode.py`, `test_n4_large_file_edit_script.py`,
  `test_edit_script_reaches_the_mid_arc_fix.py`,
  `test_green_phase_real_run_defects.py` and
  `tests/unit/tools/test_mine_quality_patterns.py`: 1 failed, 206 passed. The
  one failure is the named assertion in `test_telemetry_events.py`
  (`'retry_gate_halt' == 'max_retries_exceeded'`). After that one string was
  edited (`3055-after-fix.txt`): 207 passed.
- 3056, before registering (`3056-walker-unregistered.txt`): the walker
  reports `implement_code::return::5` unregistered (2 failed, 2 passed).
- After the last edit (`all-targeted-after.txt`): the three new files, every
  existing file the order names and the three audit tests
  (`test_fail_open_audit.py`, `test_gate_registry.py`,
  `test_audit_gate_hygiene_4248.py`): 378 passed.

## Ruff

On the branch and on origin/main, per file: `orchestrator.py` 4 and 4,
`gate_registry.py` 1 and 1, `test_telemetry_events.py` 1 and 1; the three new
test files 0. No finding added.

## Full unit suite

17537 passed, 66 skipped, 7 deselected, 6 xfailed in 670.23s.
