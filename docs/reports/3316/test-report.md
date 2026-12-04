# Test Report — Issues 3316, 3317, 3318, 3319, 3320, 3321, 3322, 3323, 3324, 3327, 3328

## Verification Commands and Results

1. **Probe: every swallow removed, nothing else changed**
   - Command:
     `poetry run pytest tests/unit/test_edit_script_reaches_the_mid_arc_fix.py tests/unit/test_failed_patch_on_a_test_file_leaves_it.py tests/unit/test_failure_attribution_by_frame.py tests/unit/test_freeze_tests_symmetry_break.py tests/unit/test_modify_on_missing_is_an_add.py tests/unit/test_planned_imports_resolve.py tests/unit/test_impl_invoke_payload_is_declared.py tests/unit/test_impl_resume_reuses_existing_worktree.py tests/unit/test_impl_resume_from_preserved_attempt.py tests/unit/test_impl_resume_prefers_best_measured.py tests/unit/test_impl_worktree_base.py -q`
   - Result: `1 failed, 116 passed`. The failure was `test_freeze_tests_symmetry_break.py::TestN4HonorsTheFreeze::test_frozen_test_files_are_not_rewritten`, `TypeError: 'NoneType' object is not subscriptable` at `assemblyzero/workflows/testing/nodes/implementation/orchestrator.py:955`, which the swallow had hidden.
   - The same probe run with `-s` showed how the `run_impl_stage` harnesses ended: the worktree-add harnesses on real provisioning failing (`FrameworkResolutionError`) or `[Errno 17] File exists: .../data/speedrun/telemetry`, each absorbed by `run_impl_stage` as a failed stage.

2. **The 11 touched files after the change**
   - Command: the same file list, `-q`.
   - Result: `117 passed, 1 warning`.
   - `git status --short` afterwards listed only the 11 modified test files: no audit or prompt files written into the working directory.

3. **Linter**
   - Command:
     `poetry run ruff check` on the same 11 files.
   - Result: `All checks passed!`

4. **Full unit suite**
   - Command:
     `PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q`
   - Result: `16631 passed, 66 skipped, 7 deselected, 6 xfailed, 37 warnings in 605.71s (0:10:05)`, exit 0.

No file under `assemblyzero/` changed, so the fail-open and gate-registry audits the order requires for production changes do not apply; they ran as part of the full unit suite.
