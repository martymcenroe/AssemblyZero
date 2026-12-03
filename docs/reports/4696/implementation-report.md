# Implementation Report — Issues #4696 & #4697

## Summary

Added a single AST-based framework test-location resolver (`assemblyzero/workflows/testing/test_locations.py`) using `tree-sitter-typescript` (for Vitest configs) and `tomllib`/`configparser` (for pytest configs), and wired it into both N4 test-file protection (`#4697`) and N5/N8.5 Vitest full-suite gating (`#4696`).

## Changes

### `#4697` — Framework-aware test-file protection at N4
- `assemblyzero/workflows/testing/test_locations.py`:
  - `resolve_vitest_locations()` / `try_resolve_vitest_locations()` parse `vitest.config.*` / `vite.config.*` via `tree-sitter-typescript` AST (no regex), extracting static `test.include` / `test.exclude` globs (defaulting to Vitest defaults when omitted) and rejecting computed, imported, spread, or syntactically invalid configs.
  - `resolve_pytest_locations()` reads `pyproject.toml` (`[tool.pytest.ini_options]`), `pytest.ini`, `setup.cfg`, and `tox.ini` (`testpaths` and `python_files`).
  - `ProjectTestMatcher.is_protected_test_file()` and `build_test_matcher(state, repo_root)` recognise test files for all configured frameworks (including nested suites such as `web/tests/*.test.ts`) as well as spec-owned `state["test_files"]`, raising `TestLocationError` naming the framework if any framework's test locations cannot be determined.
- `assemblyzero/workflows/testing/nodes/implementation/orchestrator.py`:
  - Builds `test_matcher = build_test_matcher(state, repo_root)` up front in `implement_code()`, returning a loud `error_message` naming the framework on `TestLocationError` without generating any file (R3).
  - Replaced hardcoded top-level `tests/` checks at the `freeze_tests` guard, large-file failed-patch guard, edit-script failed-patch guard, passing-test contract check (for `.py`), and test-only failure attribution routing with `test_matcher.is_protected_test_file()` (R1, R2).

### `#4696` — Empty Vitest project handling at N5 / N8.5 and report recording
- `assemblyzero/workflows/testing/nodes/verify_phases.py`:
  - Added `_vitest_empty_project_note()` using `try_resolve_vitest_locations()` + `VitestLocations.matching_files()` (R1).
  - In `_full_suite_gate()` (N5 and N8.5): when a Vitest project directory exists on disk and its statically resolved `include`/`exclude` globs match zero files, prints and records `no test files: <project> includes <globs>, which match no file in this tree` in `full_suite_skipped_projects` and passes for that project without invoking Vitest (R2).
  - When matching files exist (R3) or the config cannot be statically resolved (R4), Vitest runs unchanged so `#3087` decides.
  - Updated `_preflight_legs()` so an empty whole-suite-only Vitest leg is not blocked before `_full_suite_gate()` prints and skips it.
- `assemblyzero/workflows/testing/state.py`: declared `full_suite_skipped_projects: list[str]`.
- `assemblyzero/workflows/testing/completeness/report_generator.py`, `assemblyzero/workflows/testing/nodes/completeness_gate.py`, `assemblyzero/workflows/testing/nodes/finalize.py`, `assemblyzero/workflows/testing/audit.py`:
  - Added `## Full-Suite Skipped Projects` section to implementation reports (both in `generate_implementation_report()` and via idempotent `append_skipped_projects_to_implementation_report()` invoked by `finalize()` before archival) and to test reports (R5).

## Tests

- `tests/unit/test_vitest_empty_and_test_protection_4696_4697.py`: covers `#4696` T1–T4 (AC1–AC4) and `#4697` T1–T2 (AC1–AC2).
