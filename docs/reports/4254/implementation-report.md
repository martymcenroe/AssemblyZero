# Implementation Report: Spec, Orchestrator, Checkpoint & Recovery Fixes (Issues #4254, #4261, #4295, #4290, #4291)

## Summary

Fixed five defects across spec completeness validation, orchestrator LLD verdict handling, checkpoint measurement recording, halt classification, and recovery-plan recommendations:

1. **#4254 (`assemblyzero/workflows/implementation_spec/nodes/validate_completeness.py`):**
   - Removed `importlib.import_module` from `_resolve_stdlib_class` so model-supplied stdlib base names never execute module imports (preventing side effects such as `antigravity` opening a browser).
   - Replaced dynamic stdlib importing with a closed static allow-list (`_SAFE_STDLIB_BASE_MODULES`) of pure side-effect-free standard-library modules; non-allow-listed stdlib modules return `_BaseResolutionFailure` loudly under ADR 0236.

2. **#4261 (`assemblyzero/workflows/orchestrator/stages.py`):**
   - Added `LLD_VERDICT_STATE_KEY = "lld_status"`, `MissingLLDVerdictError`, and `_extract_lld_verdict()` so `run_lld_stage` reads the key `RequirementsWorkflowState` actually populates instead of nonexistent `final_verdict`/`review_verdict`, alerting and raising when missing.
   - Updated legacy orchestrator stage unit-test fixtures that still returned `"final_verdict"`.

3. **#4295 (`assemblyzero/workflows/testing/checkpoints.py`):**
   - Updated `record_measurement()` so a non-empty `worktree_path` that is not a directory logs an `ERROR [N5]` line on stderr naming the path and measurement and raises `CheckpointError`, matching the git-failure outcome (#3810) and docstring.
   - Updated `tests/unit/test_impl_resume_prefers_best_measured.py`.

4. **#4290 (`assemblyzero/core/halt_node.py`, `assemblyzero/core/recovery_plan.py`):**
   - Updated `classify_error()` to classify missing-`agy` preflight failures as `transport_missing` and other `check_gemini_transport` failures as `transport_error` while keeping genuine 429/quota preflight failures as `quota_exhausted`.
   - Added non-transient recovery advice for `transport_missing` naming `~/.local/bin/agy`, `PATH`, Linux, and WSL on Windows, stating that waiting does not help, with no `"quota"` mention, plus advice for `transport_error`.

5. **#4291 (`assemblyzero/core/recovery_plan.py`):**
   - Removed `--reviewer claude:opus` recommendations from `capacity_exhausted` and `quota_exhausted` recovery advice, keeping wait-and-retry guidance and adding a regression test across every recovery error type.
