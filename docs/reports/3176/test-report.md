# Test report: #3176 (batch D64)

Run logs are in the batch scratch folder, `data/scratch-2026-12-04-d64/`.

## Before the fix

`tests/unit/test_fleet_summary_outcomes_3176.py` (new, 16 tests) and `tests/unit/tools/test_fleet_delete_pr_sentinel.py` (38 tests, six lines changed) against the untouched tools: 20 failed, 34 passed (`test-before-fix.txt`). Every new test failed, and the four changed tests failed; the reasons:

- the `RepoLine` test (both tools) and the four changed tests: `AttributeError`, neither module has `RepoLine`;
- the six-shape `process_repo` test: `AttributeError`, a `str` has no `outcome`;
- the sentinel's dry run: the summary was `merged: 0  skipped: 0  errored: 0` for two `WOULD` lines;
- the sentinel's mixed run: no `would` or `total` in `merged: 1  skipped: 2  errored: 2`;
- the permission-mode tool's dry run and mixed run: no `total`;
- the two no-outcome tests: exit 0 where 1 is expected;
- the two outcome-not-words tests: exit 1 where 0 is expected.

## After the fix

The same two files with `tests/unit/test_fleet_ops_loud_failure_4051.py`, `tests/unit/test_fleet_set_permission_mode.py`, `tests/unit/test_fleet_outcome_3124.py`, `tests/unit/test_path_constants_absolute.py` and `tests/unit/test_cwd_independence_4279.py`, unchanged: 155 passed (`test-after-fix.txt`).

## Audit tests

`tests/unit/test_fail_open_audit.py`, `tests/unit/test_gate_registry.py` and `tests/unit/test_audit_gate_hygiene_4248.py`: 108 passed (`audit-tests.txt`). After the lint step, the seven files above and the three audit tests together: 263 passed (`test-after-ruff.txt`).

## Ruff

`ruff check` on the two tools, the new test file and the changed test file: 5 findings at first (`ruff-branch.txt`: PYI034 on each `RepoLine.__new__`, two unused `noqa` and one `zip` over successive pairs in the new test), all fixed; then `All checks passed!` (`ruff-branch-2.txt`). origin/main's copies of the three existing files: `All checks passed!` (`ruff-main.txt`). No finding added.

## New tests

`tests/unit/test_fleet_summary_outcomes_3176.py` runs the real `process_repo`, `main` and `RepoLine` of each tool in process; only the GitHub boundary functions are stubbed, keyed by repository name, and every `requests` call is refused.

- `RepoLine` refuses an unknown outcome with `ValueError` and keeps its text, `str` type and outcome (both tools).
- The sentinel's `process_repo` returns `skipped`, `skipped`, `would`, `errored`, `errored`, `merged` for an absent file, an open PR, a dry run, a stalled PR, a failed merge and a merge.
- The sentinel's dry run over two repositories exits 0 with `would: 2` and `total: 2`, and no mutating call runs.
- The sentinel over five repositories (one each of merged, absent, open PR, stalled, failed merge) exits 1 with `merged: 1  skipped: 2  would: 0  errored: 2  total: 5`, and the parts sum to the total.
- The sentinel counts a `skipped` line whose words hold `ERROR` as skipped: exit 0, `errored: 0`, no alert.
- The sentinel counts a bare line with no outcome as errored: exit 1, `no outcome` on stderr, `errored: 1`, `total: 1`, an alert.
- The permission-mode tool's dry run over two repositories exits 0 with `would: 2` and `total: 2`, and no mutating call runs.
- The permission-mode tool over four repositories (merged, absent, stalled, failed merge) exits 1 with `merged: 1  skipped: 1  errored: 2  would: 0  total: 4`, and the parts sum to the total.
- The permission-mode tool counts a `skipped` line whose words hold `ERROR` as skipped (exit 0) and a bare line as errored (exit 1, `no outcome`).

## Full suite

After the rebase on origin/main `63f9c24d`, `tests/unit/` in the worktree: 18087 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed, in 621.04s (`full-suite.txt`, rootdir the worktree).
