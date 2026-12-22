# Implementation Report — Issue #5155

## Summary

Fixed five defects uncovered during a line-by-line audit and live Poetry 2.x verification of `tools/new_repo.py`.

## Changes

1. **Poetry 2.x non-PyPI bootstrap (`package-mode = false`):**
   - Added regex-free, idempotent `_ensure_package_mode_false(pyproject_text)` to `tools/new_repo.py` and invoked it in `create_python_project()` when `enable_pypi=False` (before `poetry add` and verified before `poetry lock`) so Poetry 2.x `poetry install` succeeds without a `src/<pkg>/` package directory.
2. **Repo-local `/data/` ignore rule:**
   - Added `/data/` to `GITIGNORE_TEMPLATE` so newly scaffolded repositories ignore working `data/` directories on any host without relying on a machine-local global gitignore, while keeping `data-g/` and `data-dl/README.md` tracked.
3. **Classic-PAT REST in Steps 18 and 19 (no `gh` CLI subprocesses inside `classic_pat_session()`):**
   - Replaced the `gh api /repos/{owner}/{repo}/branches/main` pre-check in `configure_branch_protection()` with `_request_with_retry("GET", ..., pat)`.
   - Replaced `gh label create` subprocesses in `create_canonical_labels(github_user, repo_name, pat)` with `_request_with_retry("POST", .../labels, pat, json=...)` and HTTP 422 fallback to `_request_with_retry("PATCH", .../labels/{name}, pat, json=...)`, passing `pat` from Step 19.
4. **Complete 6-field branch-protection verification:**
   - Expanded `verify_branch_protection_on_origin()` to verify `required_status_checks.strict == REQUIRED_STATUS_CHECKS_STRICT`, `allow_force_pushes.enabled is False`, and `allow_deletions.enabled is False` alongside `enforce_admins`, review count, and `pr-sentinel / issue-reference`.
5. **Retried Step 14 repository starring:**
   - Switched Step 14 (`PUT /user/starred/{owner}/{name}`) from bare `requests.put` to `_request_with_retry("PUT", ...)`.

## Tests Added / Updated

- Added `tests/unit/test_new_repo_reaudit_5155.py` covering all five fixes, including a live non-mocked Poetry 2.x `poetry init` -> `poetry lock` -> `poetry check --lock` -> `poetry install --no-interaction` check (with virtualenv cleanup) and real `git -c core.excludesfile=/dev/null check-ignore` checks.
- Updated `tests/unit/test_new_repo.py`, `tests/unit/test_new_repo_loud_failure_4083.py`, `tests/unit/test_new_repo_4818_4808_4803.py`, `tests/unit/test_cerberus_after_auto_review.py`, `tests/unit/test_new_repo_post_create_hooks.py`, and `tests/unit/test_branch_protection_strict_3222.py` to match the REST API and 6-field verification behavior.
