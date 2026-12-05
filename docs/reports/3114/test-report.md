# Test report: batch D57 (issue 3114)

Every new test writes real Python files under `tmp_path` (`pkg/mod.py`,
`pkg/other.py`, `t/test_mod.py`), parsed by the real tool; the real `audit()`
and `main()` run in process with nothing patched but the tool's `ROOT`,
`SOURCE_DIRS`, `TEST_DIRS` and `REVIEWED`. The autouse `operator_alerts`
fixture records alerts; nothing is sent. Test (g) runs the real audit on the
live tree. Logs are in `data/scratch-2026-12-04-d57/` in the primary checkout.

Full unit suite: 17883 passed, 66 skipped, 7 deselected, 6 xfailed, 0 failed (1486.60s), run by the lander after rebasing onto origin/main `488d97d8` (PR #5051, D56) with `PYTHONUNBUFFERED=1 poetry --directory <worktree> run pytest --rootdir <worktree> <worktree>/tests/unit/`, rootdir the worktree, log `full-suite.txt`. It is the first run of the cross-module audit over D56's new test file; the live-tree gate passed.

## New test file

`tests/unit/test_audit_default_arg_patches_cross_module_3114.py`, 9 tests.
Before the fix: 7 failed, 2 passed (`new-tests-before-fix.txt`).

| Order item | Tests | Before the fix | After (passed) |
|------------|------:|----------------|---------------:|
| (a) omitting call by name in `pkg/other.py`: one finding, frozen `file`, `function`, `parameter`, line 5 | 1 | failed (no finding, one suspect) | 1 |
| (b) omitting call by attribute `m.repo_slug(r)`: one finding | 1 | failed (no finding) | 1 |
| (c) the other file passes `runner=` by keyword, or two positionals: no finding, one suspect | 2 | 2 passed (guard) | 2 |
| (d) `main([])` exits 1, prints `VACUOUS` and `pkg/other.py` | 1 | failed (returned 0) | 1 |
| (e) `main(["--suspects"])` drops "every call passes the argument explicitly." and names `pkg` and `t` | 1 | failed (old sentence printed) | 1 |
| (f) `REVIEWED` patched: no finding, one suspect with `reviewed` and frozen sites; `main` exits 0 and prints the reason | 2 | 2 failed (no `REVIEWED`) | 2 |
| (g) live tree: every `REVIEWED` key matches a reviewed suspect with frozen sites | 1 | failed (no `REVIEWED`) | 1 |

## Test (h): the live-tree gate

`tests/unit/test_audit_default_arg_patches.py::TestTheLiveTreeIsClean::test_no_vacuous_patches_on_main`,
unchanged. Run once with the index built, line 90 of the 4616 test still
present and `REVIEWED` emptied for that run only: 1 failed
(`live-gate-index-built-no-reviewed.txt`); the audit printed exactly two
findings, the home-state guard's `AGE_METER_STATE_PATH` and the 4616 test's
`BOOSTGAUGE_ARC` (`live-audit-index-built-no-reviewed.txt`). After the fix,
the deletion and `REVIEWED`: passed.

## Existing tests, run unchanged

| File | Tests | After |
|------|------:|------:|
| `tests/unit/test_audit_default_arg_patches.py` | 13 | 13 passed |
| `tests/unit/test_audit_tools_loud_failure_4666.py` | 33 | 33 passed |
| `tests/unit/test_speedrun_loud_failure_4616.py` (line 90 deleted) | 27 | 27 passed |
| `tests/unit/test_home_state_guard.py` | 20 | 20 passed |

The five files together: 102 passed (`targeted-final.txt`).

## Audit tests and ruff

- `tests/unit/test_fail_open_audit.py`, `tests/unit/test_gate_registry.py`,
  `tests/unit/test_audit_gate_hygiene_4248.py`: 108 passed (`audit-tests.txt`).
- `ruff check` on the three touched files: 2 findings, both DTZ001 in
  `tests/unit/test_speedrun_loud_failure_4616.py` (lines 665-666), the same two
  origin/main's copy has at 666-667. `tools/audit_default_arg_patches.py`: none,
  as on origin/main. The new test file: none. No finding added
  (`ruff-after.txt`).

## Not tested

Import-aware matching and calls inside the test directories: neither is built
(defaults 1 and 2).
