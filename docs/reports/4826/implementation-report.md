# Implementation Report: Issue #4826

**Issue:** `martymcenroe/AssemblyZero#4826` — Fix 15 unit-test failures on `main` in `bare_claude_guard`, `projects_root`, and `repo_drift_check`
**Branch:** `4826-fix-unit-test-failures`
**Date:** 2026-12-03 (US Central)

## Root Causes and Fixes

1. **`tests/unit/test_bare_claude_guard.py` (12 failures):**
   - Installed `/home/mcwiz/.claude/hooks/bare-claude-guard.sh` wraps PreToolUse refusals (`exit 2`) into a `PreToolUse` JSON `permissionDecision: "deny"` stdout payload with `exit 0` whenever `jq` is present, while keeping `exit 2` + stderr when `jq` is absent.
   - Added `_block_reason()` to accept both valid PreToolUse block protocols (JSON deny on stdout with exit 0 or legacy exit 2 on stderr), asserted `"bare-claude-guard" in reason` on all 12 `BLOCKED` cases, and strengthened `test_allowed`, `test_missing_tool_input_allows`, and `test_malformed_json_allows_fail_open` to assert `_block_reason(proc) is None` so a false-positive JSON deny cannot pass unnoticed.
2. **`tests/unit/test_projects_root.py` (2 failures):**
   - `#4773` made `projects_root.PROJECTS` read `~/.assemblyzero/config.json` (`paths.projects_roots_file`) when configured and fall back to `REPO_ROOT.parent` when absent, while `spellings()` defaults to `REPO_ROOT.parent` without reading config.
   - Updated `test_projects_root.py` to import `projects_root as pr` dynamically rather than freezing host-config `PROJECTS` at import time, isolated `pr.CONFIG_PATH` under `tmp_path` for the unconfigured fallback tests, and added `test_projects_is_first_configured_root` to verify configured multi-root resolution directly.
3. **`tests/unit/test_repo_drift_check.py` (1 failure):**
   - Updated `test_the_root_is_derived_not_spelled` to verify `repo_drift_check.PROJECTS_ROOT == pr.PROJECTS` (derived from `assemblyzero.core.projects_root`, never hardcoded) and confirmed the unconfigured fallback resolves to `Path(repo_drift_check.__file__).resolve().parents[2]`.
   - Fixed unused `stdout` unpack (`_stdout`) flagged by `ruff`.
