# Test report: batch D14 (issues 3228, 3235, 4927)

## New tests: 30

| File | Tests | Issue |
|------|-------|-------|
| `tests/unit/test_run_audit_inventory_name_3228.py` | 8 | #3228 |
| `tests/unit/test_janitor/test_apply_gate_3235.py` | 18 | #3235 |
| `tests/unit/test_repo_drift_exit_codes_4927.py` | 4 | #4927 |

Nothing is mocked. The 0844 tests build real inventories and files in pytest's tmp_path, and one runs `tools/run_audit.py 0844 --repo` as a real child process against a real git repository. The janitor run tests drive `main()` in a real git repository in tmp_path: the links probe's `git ls-files` and the fixer's `git add` and `git commit` run as real child processes, and the tests read the file, `HEAD` and `git status` afterwards. The drift-check tests read the module docstring and `main`'s source, and run `main` against a real handoff file naming a missing repository directory.

Changed: three tests in `tests/unit/test_janitor/test_cli.py` that passed `--dry-run` now pass `--apply` or no flag.

## Against the code on origin/main

origin/main's `tools/`, `tests/` and `pyproject.toml` were extracted with `git archive` into the session scratchpad, the three new test files copied in, and pytest run there with this branch's environment (`assemblyzero/` is unchanged by this batch). 22 of the 30 new tests failed and 8 passed:

- #3228: all 8 failed (0844 SKIPs a 5-digit inventory, names no file, and words the skip as a missing 4-digit file).
- #4927: all 4 failed (the docstring lists 0 to 2 and says 2 covers every check error).
- #3235: 10 of 18 failed (a bare run fixes and commits, `--apply` is unknown, `--dry-run` is accepted, `--auto-fix ture` reads as false). The 8 that passed are the `--auto-fix` known-value cases, which the old parser also read correctly; they guard the new parser against refusing a value the old one took.

## Targeted runs on the new code

The new tests, the janitor, run_audit and drift-check suites, `test_utility_tools_loud_failure_4085.py`, `test_alert_channel_at_start.py`, `test_audit_and_scripts_loud_failure_4096.py`, `test_audit_tools_honesty_3227.py`, and the three audit tests (`test_fail_open_audit.py`, `test_gate_registry.py`, `test_audit_gate_hygiene_4248.py`): 424 passed, 0 failed.

`ruff check` on the three tools and four test files: clean; the same files on origin/main were clean.

## Full unit suite

`PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q`, run once after the last code edit: 17010 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed, in 552 seconds.
