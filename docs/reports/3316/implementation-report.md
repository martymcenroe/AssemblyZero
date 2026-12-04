# Implementation Report — Issues 3316, 3317, 3318, 3319, 3320, 3321, 3322, 3323, 3324, 3327, 3328

## Summary

Eleven unit-test harnesses drove `implement_code` or `run_impl_stage` inside `except Exception: pass` (or `contextlib.suppress(Exception)`), so a crash in the code under test was swallowed and the assertions ran against whatever state existed before it. Every one was verified as still present on `origin/main` at `f16a7dae` before editing. Each swallow was removed. Where a harness deliberately stops the run early, it now stops on a dedicated sentinel class that only `pytest.raises(<sentinel>)` catches.

## What the swallows were hiding

Removing the swallows one at a time showed what each harness actually did:

- **Issue 3319 was a live fail-open.** `test_freeze_tests_symmetry_break.py::test_frozen_test_files_are_not_rewritten` stubbed `extract_paths_from_lld` to return `None`. `implement_code` subscripts that result (`path_spec["test_files"]`, orchestrator.py line 955) before its file loop, so every run died on `TypeError: 'NoneType' object is not subscriptable` before the freeze check at line 1263. The test passed because `calls == []` and the unchanged file both hold when nothing runs. The comment "the freeze check runs first" was false.
- **Issue 3318 swallowed its own guard.** `test_failure_attribution_by_frame.py` stubs `generate_file_with_retry` with `side_effect=AssertionError("full regeneration must not run")`; `except Exception` would have swallowed that `AssertionError` had the regeneration path ever run.
- **Issues 3321, 3322 and 3324 ended on incidental crashes.** The worktree-add harnesses had no deliberate stop. Their runs ended when real provisioning failed (`FrameworkResolutionError: the project root ... is not a directory`) or on `[Errno 17] File exists: .../data/speedrun/telemetry`, and `run_impl_stage`'s own `except Exception` turned each into a failed stage result.
- **The other five `implement_code` harnesses (issues 3316, 3317, 3318, 3327, 3328) already ran to completion**, so the swallow masked nothing today but would have masked any future crash.

## Changes

1. **`implement_code` harnesses: swallow removed, run to completion**
   - `tests/unit/test_edit_script_reaches_the_mid_arc_fix.py` (issue 3316): `_run` calls `orch.implement_code(state)` directly.
   - `tests/unit/test_failed_patch_on_a_test_file_leaves_it.py` (issue 3317): `_run` calls `orchestrator.implement_code(state)` directly.
   - `tests/unit/test_failure_attribution_by_frame.py` (issue 3318): `TestTheLoopLeavesUnattributedFilesAlone._run` calls it directly, so the `AssertionError` guard on full regeneration now fails the test.
   - `tests/unit/test_modify_on_missing_is_an_add.py` (issue 3327): `result = orchestrator.implement_code(state)` with no fallback to `{}`, so the `error_message` assertion reads the real result.
   - `tests/unit/test_planned_imports_resolve.py` (issue 3328): `test_every_generation_receives_the_whole_plan` calls it directly.

2. **Freeze test driven to the freeze check (issue 3319)**
   - `tests/unit/test_freeze_tests_symmetry_break.py`: dropped the `extract_paths_from_lld` stub and gave the state a real `## 2.1 Files` LLD, so the real parser runs and the loop is reached. `audit_dir` now points at `tmp_path / "audit"`; the old `""` is `Path("")`, the working directory, which would have taken the audit trail into the repo root once the run got that far, the hazard recorded in #2699. Added an assertion that the run printed `tests/test_m.py — frozen (contract; not rewritten)`, so a run that never reaches the freeze skip fails.

3. **`run_impl_stage` harnesses: dedicated `BaseException` sentinels**
   - `run_impl_stage` catches `Exception` and records it as a failed stage, so a stop raised as `Exception` cannot be told apart from a crash before the stub. Each sentinel derives from `BaseException`, the same reasoning `tests/conftest.py` gives for `RealAlertTransportReached` (see #3728), and is caught only by `pytest.raises(<sentinel>)`. A crash before the stub now ends the run some other way, and `pytest.raises` fails with `DID NOT RAISE`; a crash outside `run_impl_stage`'s own handler propagates as itself.
   - `tests/unit/test_impl_invoke_payload_is_declared.py` (issue 3320) and `tests/unit/test_impl_resume_reuses_existing_worktree.py` (issue 3323): the stub `app.invoke` raises `_PayloadCaptured` instead of `RuntimeError`.
   - `tests/unit/test_impl_resume_from_preserved_attempt.py` (issue 3321): `_run_impl` stubs `provision_worktree` with `_StoppedAtProvisioning`; `TestTheSubWorkflowIsToldItIsALaterAttempt._invoked_state`, which must get past provisioning, now has its own patch stack ending on `_PayloadCaptured` at `app.invoke` and asserts the payload was seen.
   - `tests/unit/test_impl_resume_prefers_best_measured.py` (issue 3322) and `tests/unit/test_impl_worktree_base.py` (issue 3324): `_run_impl` stubs `provision_worktree` with `_StoppedAtProvisioning`, so real provisioning no longer runs against a worktree that was never cut.

4. **Lint**
   - Removed the `contextlib` imports the change left unused in three files, and sorted two pre-existing unsorted import blocks (`test_edit_script_reaches_the_mid_arc_fix.py`, `test_failed_patch_on_a_test_file_leaves_it.py`) so `ruff check` passes on every touched file.

No production code under `assemblyzero/` changed.
