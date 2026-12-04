# Test report: batch D17 (issue 3222)

## New tests: 8

All in `tests/unit/test_branch_protection_strict_3222.py`.

The expected value is read from standard 0016 itself: the test finds the `required_status_checks.strict` row of the section 3 table and reads its value cell, so a writer is held to the standard, not to a copy of it.

The three payload tests run each tool's real PUT path. A local HTTP server in the test process stands in for the GitHub API (each tool's API base is pointed at it) and records the path and JSON body of every PUT. Where a tool looks up the default branch or checks the branch with `gh`, a stand-in `gh` on PATH, a Python script written into pytest's tmp_path, answers `main` as a real child process. Nothing reaches GitHub, and nothing is mocked: the tests read the body the tool actually sent.

- Requirement 1, one value held once: the standard gives `false`; `_branch_protection.REQUIRED_STATUS_CHECKS_STRICT` equals the standard's value; the governance audit's `CANONICAL["strict"]` equals the shared constant.
- Requirement 2, each writer sends the standard's value: `remediate_fleet_branch_protection.apply_protection`, `fix_branch_protections.set_branch_protection` and `new_repo.configure_branch_protection` each send one PUT to the protection endpoint whose `required_status_checks.strict` is the standard's value.
- Requirement 3, no writer holds its own value: the `strict` dict entry in each of the three writers is the name `REQUIRED_STATUS_CHECKS_STRICT` (read with `ast`); no Python file under `tools/` outside `done/` stores a literal `True` or `False` under the key `strict`. The audit's own `CANONICAL` table is the one exception, tracked in #4939.

## Against the code on origin/main

The new tests were run in the worktree before any code change (log `test-3222-before.log` in the batch scratch folder): 6 of the 8 failed and 2 passed.

- Failed: the shared-constant and audit tests (the module did not exist); the `remediate_fleet_branch_protection` and `fix_branch_protections` PUTs (each sent `strict: true`); the writer test (`fix_branch_protections.py` line 212 held `True`); the literal scan (`fix_branch_protections.py:212 strict=True`, `new_repo.py:2325 strict=False`, `remediate_fleet_branch_protection.py:76 strict=True`).
- Passed: the standard's value is `false`, and `new_repo` already sent `false`; both guard the fix against changing what was right.

## Targeted runs on the new code

The new file with the existing tests that drive these tools (`test_remediate_fleet_branch_protection.py`, `test_new_repo_loud_failure_4083.py`, `test_new_repo_4818_4808_4803.py`, `test_new_repo_post_create_hooks.py`, `test_utility_tools_loud_failure_4085.py`, `test_cerberus_after_auto_review.py`): 140 passed, 0 failed. The new file with the three audit tests (`test_fail_open_audit.py`, `test_gate_registry.py`, `test_audit_gate_hygiene_4248.py`): 116 passed, 0 failed.

`ruff check` on the five touched Python files: four findings, all DTZ005 (`datetime.now()` without `tz`) in `tools/new_repo.py`, which the same file on origin/main has at the same four sites, eight lines earlier; the change adds none. The other four files are clean, as on origin/main.

## Full unit suite

`PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q`, run once after the last code edit: 17055 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed, in 644 seconds.
