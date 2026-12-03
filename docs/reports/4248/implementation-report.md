# Implementation Report: Audit & Gate Registry Hygiene (Closes #4248, #4250, #4251)

## Summary

Addressed three audit and gate-registry hygiene issues:

1. **#4248 (`tools/view_audit.py` + `tools/*` import guard):**
   - Verified `tools/view_audit.py` imports `ReviewAuditLog` and `ReviewLogEntry` from `assemblyzero.core.audit` and renders entries written by `ReviewAuditLog` / `create_log_entry`.
   - Added an AST-backed unit test guard in `tests/unit/test_audit_gate_hygiene_4248.py` that discovers and imports every `tools/*.py` module defining a top-level `main()`, plus a negative regression test proving the guard catches a fixture tool importing a nonexistent symbol.

2. **#4250 (`assemblyzero/core/gate_registry.py::scan_halt_sites`):**
   - `scan_halt_sites` now raises `HaltScanError` naming both `subdir` and `root` when `root / subdir` does not exist as a directory instead of silently returning `[]`.
   - When an existing scope directory contains zero Python files, `scan_halt_sites` returns `([], coverage)` and emits a single-line `INFO` log naming the scope and root.

3. **#4251 (Remove dead `files_unparseable` field and all readers):**
   - Removed `files_unparseable` from `Coverage` (`assemblyzero/core/fail_open_audit.py`) and `WalkCoverage` (`assemblyzero/core/gate_registry.py`), along with now-unused `dataclasses.field` imports and stale docstring references.
   - Removed all `files_unparseable` rendering and checking branches from `tools/audit_fail_open.py` and `tools/audit_halt_sites.py` (unreadable/unparseable files already abort via `ScanError` / `HaltScanError`).
   - Updated existing unit test readers (`tests/unit/test_gate_registry.py`, `tests/unit/test_fail_open_audit.py`, `tests/unit/test_audit_tools_loud_failure_4666.py`) and added an AST regression guard verifying zero occurrences of `files_unparseable` remain under `assemblyzero/` or `tools/`.

## Files Changed

- `assemblyzero/core/fail_open_audit.py`
- `assemblyzero/core/gate_registry.py`
- `tools/audit_fail_open.py`
- `tools/audit_halt_sites.py`
- `tests/unit/test_gate_registry.py`
- `tests/unit/test_fail_open_audit.py`
- `tests/unit/test_audit_tools_loud_failure_4666.py`
- `tests/unit/test_audit_gate_hygiene_4248.py`
- `docs/reports/4248/implementation-report.md`
