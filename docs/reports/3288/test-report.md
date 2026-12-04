# Test Report — Issues 3288, 4896, 4897, 4907

## Verification Commands and Results

1. Targeted tests, in the worktree:
   `poetry run pytest tests/unit/test_answer_key.py tests/unit/test_arc_doc_sync.py tests/unit/test_issue_161.py tests/unit/test_validate_mechanical.py tests/unit/test_roll_blocker_preflight.py tests/unit/test_cascade_hook_integration.py tests/unit/test_lld_parsing_chain.py tests/unit/tools/test_modernize_dependencies_safety_3200.py tests/unit/tools/test_modernize_dependencies.py tests/unit/test_ops_tools_loud_failure_4046.py -q`
   - Result: `393 passed`, none xfailed.

2. Fail-before for 4897 and 4907: `tools/modernize_dependencies.py`, `LLD-825.md` and `LLD-1688.md` were set back to origin/main's content with a named-path stash, the stash was applied back afterwards, and the restored files were checked against it.
   - Result: `8 failed, 164 passed`. The eight were two 4907 tests (`test_default_dry_run_report_does_not_refuse_apply`, refused for `?? docs/`, and `test_unrelated_untracked_file_is_still_refused_and_named_alone`, which named `docs/` as well as the file) and the three parsing tests on each of `LLD-825.md` and `LLD-1688.md`. The two 4907 tests that still passed (`test_staged_or_misplaced_report_is_still_refused` and `test_explicit_report_file_is_written_where_named`) check that the guard stays strict, which held before the change and still holds.

3. 3288 fail-before is shown by the test itself: `test_missing_script_is_not_read_as_a_block` asserts that CPython exits 2 for a script path that does not exist, and the old assertion (`returncode == 2` alone) accepted exactly that result. `_assert_hook_blocked` rejects it.

4. 4896 behaviour unchanged: the five files (`test_answer_key.py`, `test_arc_doc_sync.py`, `test_issue_161.py`, `test_validate_mechanical.py`, `test_roll_blocker_preflight.py`)
   - origin/main `f8ce935f`, primary checkout: `138 passed`.
   - This branch: `138 passed`.

5. `poetry run ruff check` on every touched Python file (the five 4896 files, `test_cascade_hook_integration.py`, `test_lld_parsing_chain.py`, `tools/modernize_dependencies.py`, `tests/unit/tools/test_modernize_dependencies_safety_3200.py`):
   - origin/main: 19 findings across these files, among them the 10 that 4896 names.
   - This branch: 1 finding, the pre-existing `DTZ005` on `datetime.now()` in `_save_report`, which origin/main reports at line 562. The change adds no finding.

6. Audit tests: `poetry run pytest tests/unit/test_fail_open_audit.py tests/unit/test_gate_registry.py tests/unit/test_audit_gate_hygiene_4248.py -q`
   - Result: `108 passed`.

7. Full unit suite: `PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q`
   - Result: `16908 passed, 66 skipped, 7 deselected, 6 xfailed` in 521.08s, exit code 0, no failures.
