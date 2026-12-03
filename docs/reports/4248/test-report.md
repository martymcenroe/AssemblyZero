# Test Report: Audit & Gate Registry Hygiene (Closes #4248, #4250, #4251)

## Commands Run

1. `poetry --directory /home/mcwiz/Projects/AssemblyZero-4248 run ruff check tools/audit_halt_sites.py tools/audit_fail_open.py tests/unit/test_audit_gate_hygiene_4248.py tests/unit/test_audit_tools_loud_failure_4666.py`
   - Result: `All checks passed!`
2. `poetry --directory /home/mcwiz/Projects/AssemblyZero-4248 run pytest tests/unit/test_audit_default_arg_patches.py tests/unit/test_audit_gate_hygiene_4248.py tests/unit/test_gate_registry.py tests/unit/test_routing_policy.py tests/unit/test_audit_tools_loud_failure_4666.py tests/unit/test_fail_open_audit.py tests/unit/test_loud_failure_check.py -q`
   - Result: `205 passed in 17.18s`
3. `poetry --directory /home/mcwiz/Projects/AssemblyZero-4248 run python tools/audit_fail_open.py --check --strict`
   - Result: `PASS -- 320 files, 11507 sites examined, no new fail-open, denominator matches.`
4. `poetry --directory /home/mcwiz/Projects/AssemblyZero-4248 run python tools/audit_halt_sites.py --check --strict`
   - Result: `PASS -- 185 files, 220 halt sites, every one registered; 116 gates, halt rows: {'impl': 50, 'lld': 15, 'orchestrator': 18, 'spec': 21}; 64 row(s) paired to their own return, 2 exempt (#2814); denominator matches.`
5. `poetry --directory /home/mcwiz/Projects/AssemblyZero-4248 run pytest tests/unit -q`
   - Result: `16417 passed, 67 skipped, 7 deselected, 7 xfailed in 785.05s`

## Acceptance Verification

- **#4248 (`tools/view_audit.py` + `tools/*` import guard):** `import tools.view_audit` succeeds and renders fixture `ReviewAuditLog` entries; AST-backed import guard verifies every `tools/*.py` module defining a top-level `main()` imports cleanly and fails on a fixture tool importing a nonexistent symbol.
- **#4250 (`scan_halt_sites` missing & empty scopes):** Missing scope subdirectory raises `HaltScanError` naming both the scope subdirectory and root; existing empty scope returns `([], coverage)` and logs a single-line `INFO` record naming the scope and root.
- **#4251 (Remove dead `files_unparseable`):** Removed `files_unparseable` from `Coverage`, `WalkCoverage`, `tools/audit_fail_open.py`, `tools/audit_halt_sites.py`, and test readers; AST regression check confirms zero `files_unparseable` references under `assemblyzero/` and `tools/`; both `--check --strict` audit tools pass on HEAD.
