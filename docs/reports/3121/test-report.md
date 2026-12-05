# Test report: batch D58 (#3121, #3122)

Logs are in `data/scratch-2026-12-04-d58/` of the primary checkout. Every test builds its trees, its `git init` repository and its working directory under pytest's `tmp_path` and runs the real `main()` in process. Only `REPO_ROOT` / `_REPO_ROOT` is patched, and for the rulesets tool its two GitHub boundary functions (`list_user_repos`, `list_ruleset_summaries`) as the 4650 file does; nothing reaches GitHub. The autouse `operator_alerts` fixture records alerts. Test (k) reads the live index relative to the test file.

New files:
- `tests/unit/test_audit_output_under_data_3121.py`, 6 tests: (a) neither docstring names `/tmp` and each `--output` example starts `data/scratch-`; (b) no `tools/*.py` contains `--output /tmp`; (c) each `default_output()` is absolute, under the patched checkout's `data/scratch-<today>-<topic>/`; (d) the tracked-writers tool, run from an empty working directory on a one-module repository, exits 0 and writes its TSV under its checkout's `data/`, leaving the working directory and the audited repository untouched; (e) the same for the rulesets tool with one repository and no rulesets; (f) an explicit `--output` in two folders that do not exist exits 0 and is written.
- `tests/unit/test_audit_schedule_root_and_links_3122.py`, 7 tests: (g) `--root` names the tree from an empty working directory and the check passes; (h) a `--root` without `docs/` exits 1 with one alert naming `docs/` and the root; (i) `main()` and `main([])` both read the working directory; (j) a matrix row the parse drops (`| **Monthly** | | 0828 |`) exits 1 naming `0828` and the index, one alert saying the check did not run; (j2) a matrix audit the index does not link exits 1 naming it; (k) the live index's mapped matrix numbers and linked numbers are the same 41; (l) a five-digit index (`10800`) whose matrix says `0816` and which links `10816-audit-sample.md` passes.

Changed: `tests/unit/test_remaining_audits_loud_failure_4650.py`, one line added to `_SAMPLE_INDEX` (the link to `0816-audit-sample.md`).

## Before the fix (untouched code), `tests-before-fix.txt`

13 failed, 0 passed, each for the reason the change addresses: (a) the docstring names `/tmp`; (b) two tools hold `--output /tmp`; (c) no `default_output`; (d) and (e) the TSV is not under the checkout's `data/` (it landed in the working directory); (f) exit 1 with one alert (`FileNotFoundError` on the missing folder); (g), (h), (j), (j2) and (l) `main() takes 0 positional arguments but 1 was given`; (i) `main()` passed and `main([])` raised the same `TypeError`; (k) no `matrix_audit_numbers`.

## After #3121, `tests-after-3121.txt`

The #3121 file with `test_audit_tracked_log_writers.py`, `test_audit_fleet_rulesets.py`, `test_remaining_audits_loud_failure_4650.py`, `test_audit_tools_loud_failure_4666.py`, `test_path_constants_absolute.py` and `test_cwd_independence_4279.py`, unchanged: 143 passed, 0 failed.

## After #3122, `tests-after.txt`

Both new files with the files above, `test_audit_schedule_check.py` added and the 4650 file with its one added line: 169 passed, 0 failed (13 new, 156 existing). Rerun after the local-date change: 169 passed.

## Audits and ruff

`audits.txt`: `test_fail_open_audit.py`, `test_gate_registry.py`, `test_audit_gate_hygiene_4248.py`: 108 passed.

`ruff-after.txt`: the three tools, the 4650 file and the two new test files: 4 findings, all in lines this batch did not write (`audit_schedule_check.py` DTZ007 at the `strptime` in `get_latest_audit_date` and DTZ005 at `datetime.now()` in `main`; the 4650 file's two DTZ001 `datetime(2026, 5, 1)` calls). `ruff-origin.txt`: origin/main's copies of the same four existing files: the same 4 findings at their old lines. The change adds no finding.

## Full unit suite

After rebasing onto origin/main `eabaa004` (batch D57), `PYTHONUNBUFFERED=1 poetry --directory <worktree> run pytest --rootdir <worktree> <worktree>/tests/unit/`, rootdir the worktree, log `full-suite.txt`: exit 0, 17896 passed, 66 skipped, 7 deselected, 6 xfailed, 0 failed, in 1342.99s.
