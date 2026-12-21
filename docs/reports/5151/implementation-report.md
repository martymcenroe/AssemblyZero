# Implementation Report — Issue #5151

## Summary

Line-by-line audit and repair of `tools/new_repo.py` (5,019 lines) for Poetry 2.x PEP 621 correctness, license fidelity, stub interpolation, current GitHub Actions versions, and zero-regex compliance.

## Changes

- **`tools/new_repo.py`:**
  - **R1 (Poetry 2.x PEP 621 `--pypi` scaffold):** Added `_inject_poetry_packages()` so `packages = [{include = "<module>", from = "src"}]` is placed under `[tool.poetry]` (appending `[tool.poetry]` when Poetry 2.x `poetry init` emits only `[project]`, inserting inside `[tool.poetry]` when already present, and failing loud if neither section exists). Updated `_PYPROJECT_PYPI_BLOCK` to emit PEP 621 `[project.scripts]` and `[project.urls]` (eliminating Poetry 2.5.1 `poetry check --lock` deprecation warnings), preserved `name` verbatim in repository URLs, and updated `_project_specific_context("pypi", ...)` to reference `[project.scripts]`.
  - **R2 (Python stub interpolation):** Added the missing `f` prefix in `_project_specific_context("python", name)` so the TODO example renders `` `src/{name}/` `` with the actual project name while keeping the `**Stack:**` line layout-agnostic (`#1304`).
  - **R3 (License fidelity):** Added optional `license_id: str = "polyform"` parameter to `create_readme()` and `create_file_inventory()`, mapped via `_LICENSE_DISPLAY`, and passed `args.license` from `_create_repo()` so `--license mit` produces consistent MIT references across `LICENSE`, `README.md`, and `docs/00003-file-inventory.md`.
  - **R4 (Initial commit message):** Removed the stale hardcoded `Co-Authored-By: Claude Opus 4.7 <noreply@anthropic.com>` trailer from Step 12's initial commit.
  - **R5 (Release workflow actions):** Updated `create_github_workflows()` `release.yml` from `actions/checkout@v4` and `actions/setup-python@v5` to `actions/checkout@v7` and `actions/setup-python@v7` (matching `AssemblyZero`'s own workflows).
  - **R6 (Hygiene & zero regex):** Removed `import re` and replaced all 5 regexes (`validate_name`, `_normalize_requires_python`, `_normalize_license`, and `packages` injection) with exact string/character parsing; fixed spacing typo in `audit_structure()`; added `timeout=DEFAULT_COMMAND_TIMEOUT_SECONDS` and `stdin=subprocess.DEVNULL` to `git check-ignore` calls; switched naive `datetime.now()` calls to `datetime.now(tz=UTC)` (`DTZ005`).
- **Tests updated/added:**
  - `tests/unit/test_new_repo_audit_5151.py` (new): 11 regression tests covering R1–R6, including a live Poetry `poetry check --lock` zero-deprecation-warning check and an AST zero-regex check on `tools/new_repo.py`.
  - `tests/unit/test_new_repo.py`, `tests/unit/test_new_repo_pypi.py`, `tests/unit/test_new_repo_diff_headers_vitest_4518.py`, `tests/unit/test_new_repo_loud_failure_4083.py`: updated assertions from deprecated `[tool.poetry.scripts]`/`[tool.poetry.urls]` and old `description =` anchor to PEP 621 `[project.scripts]`/`[project.urls]` and missing-section failure check.
