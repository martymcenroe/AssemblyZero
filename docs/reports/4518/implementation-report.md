# Implementation Report: New-Repo Lock Sync, Indented Diff Headers & Unmeasured Vitest Gate (Issues #4518, #4559, #4488)

## Summary

1. **#4518 (`tools/new_repo.py`):**
   - Updated `create_python_project` to run `poetry lock` (Step 7) after the final edit to `pyproject.toml`, covering both `--no-pypi` (`enable_pypi=False`) and default PyPI (`enable_pypi=True`) scaffolds so `poetry check --lock` passes on the initial commit.
   - Reported any failed/timed-out/unstartable `poetry lock` via `_bootstrap_fail("poetry lock", ...)`, matching all other bootstrap failures with a stderr diagnostic, operator alert, and `False` return.

2. **#4559 (`assemblyzero/utils/diff_headers.py`):**
   - Updated `with_header_paths` to track fenced markdown code blocks (` ``` ` / ` ~~~ `) and strip up to the enclosing fence's leading spaces inside diff/patch/bare fences before applying the closed unified-diff header grammar.
   - Kept headers paired strictly within the same block, left non-diff fences untouched, and preserved prose lines (e.g., `--- a/x.ts` or indented look-alikes outside a fence) unchanged.

3. **#4488 (`tests/unit/test_new_repo_diff_headers_vitest_4518.py`):**
   - Added dedicated two-framework (`pytest` + `vitest` in `web/` without a coverage provider) regression coverage proving that Python-only runs pass preflight and run Vitest's whole suite at the full-suite gate without demanding a coverage provider, while runs with Vitest test files or changed TypeScript source halt naming `@vitest/coverage-v8`.
