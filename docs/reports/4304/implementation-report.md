# Implementation Report — Testing Sweep Follow-Up Batch 1 (#4301, #4304, #4305, #4306, #4307)

## Summary

Resolved five testing-workflow and launcher defects identified during the loud-failure sweep:

1. **#4301 (`assemblyzero/workflows/testing/nodes/load_lld.py`)**: Routed `_framework_resolution_failed`'s `[N0] ERROR` output to `sys.stderr` while preserving its exact message text so every `ERROR` print in `load_lld.py` writes to standard error.
2. **#4304 (`assemblyzero/workflows/testing/runners/jest_runner.py`)**: Replaced default-zero `.get(...)` lookups in `JestRunner.parse_results` with explicit validation of `numPassedTests`, `numFailedTests`, and `numPendingTests`. A Jest/Vitest JSON report missing any count key (or carrying `null`) now emits an `ERROR` line and raises `RunnerError` naming the missing key(s).
3. **#4305 (`assemblyzero/workflows/testing/templates/runbook.py`)**: Replaced the duplicated single-digit section heading regexes with one shared heading prefix (`_SECTION_HEADING_PREFIX`) and builder (`_section_pattern`) across `extract_procedure_from_lld`, `extract_prerequisites_from_lld`, and `extract_verification_from_lld`, matching unnumbered, single/multi-digit, and dotted subsection headings at any markdown heading level (`#` through `######`).
4. **#4306 (`tools/run_implement_from_lld.py`)**: Updated `_write_status_file` to import `assemblyzero.workflows.testing.audit` and read `testing_audit.WORKFLOW_AUDIT_FILE` instead of the retired `docs/lineage/workflow-audit.jsonl` path. When the audit log is absent, `_write_status_file` writes an `ERROR` line naming the path to `sys.stderr` and omits `"events"`; when unreadable (`OSError`), it writes an `ERROR` line naming the path and raises `RunFailed`.
5. **#4307 (`assemblyzero/workflows/testing/nodes/verify_phases.py`)**: Deleted the unused `_resolve_framework_enum` wrapper (zero production callers) and updated the three unit test files that referenced it to test `runner_registry.resolve_framework` directly and use `def _verify_red_non_pytest(` as the source-slicing boundary.

## Modified Files

- `assemblyzero/workflows/testing/nodes/load_lld.py`
- `assemblyzero/workflows/testing/runners/jest_runner.py`
- `assemblyzero/workflows/testing/templates/runbook.py`
- `assemblyzero/workflows/testing/nodes/verify_phases.py`
- `tools/run_implement_from_lld.py`
- `tests/unit/test_changed_lines.py`
- `tests/unit/test_checkpoint_carries_no_enums.py`
- `tests/unit/test_edit_blocks_never_write_markers.py`
- `tests/unit/test_framework_integration.py`
- `tests/unit/test_implement_status_file.py`
- `tests/unit/test_vitest_typecheck.py`
- `tests/unit/test_testing_fixes_batch1_4301_4307.py`
