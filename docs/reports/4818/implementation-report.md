# Implementation Report: Issues #4818, #4808, #4803, #4804, #4805, and #4809

**Issues:** `martymcenroe/AssemblyZero#4818` (rewrite deprecated `[project.license]` table), `#4808` (fix `_diagnose_existing_path` recovery advice), `#4803` (remove unread `--force` flag and pin parser flag coverage), `#4804` (include Python bootstrap, workflow upload, canonical labels, and Dependabot in `failed_steps`), `#4805` (distinguish PAT-session open errors from post-create exceptions and always print summary + repo URL), and `#4809` (strip caller `VIRTUAL_ENV` from nested Poetry calls and report created Poetry environment)
**Branch:** `4818-new-repo-cleanups`
**Date:** 2026-12-03 (US Central)

## Changes

1. **`tools/new_repo.py` (#4818 R1–R3):**
   - Added `_normalize_license()` rewriting Poetry's deprecated `license = {text = "<id>"}` table into the PEP 621 SPDX string `license = "<id>"` and inserting `license-files = ["LICENSE"]` beneath it (idempotent).
   - Wired `_normalize_license` alongside `_normalize_requires_python` in `create_python_project()` both immediately after `poetry init` (before `poetry add` builds `poetry.lock`) and in Step 3b so generated repositories pass `poetry check --lock` with zero `[project.license]` table deprecation warnings for both `polyform` (`PolyForm-Noncommercial-1.0.0`) and `mit` (`MIT`).
2. **`tools/new_repo.py` (#4808 R1–R3):**
   - Updated `_diagnose_existing_path()` to resolve `project_path.resolve()` and emit side-appropriate recovery advice: no `powershell` or Windows file-lock guidance on POSIX, no banned commands (`rm -rf`, `Stop-Process`, `&&`) on either side, explicit statement that removal is the operator's decision, and every printed command (`rm '<abs>'`, `poetry --directory '<abs>' env remove --all`) standalone on its own line with absolute paths.
3. **`tools/new_repo.py` & `tests/unit/test_new_repo.py` (#4803 R1–R2):**
   - Extracted `build_parser()` from `main()` and removed the unread `--force` CLI option so passing `--force` stops with argparse's exit-2 usage error.
   - Updated `TestMain.test_T270_removed_force_flag_exits_with_usage_error` in `tests/unit/test_new_repo.py`.
4. **`tools/new_repo.py` (#4804 R1–R3):**
   - Tracked `python_ok`, `workflows_deployed`, `labels_counts = (created, total)`, and `dependabot_ok` / `dependabot_error` in `_create_repo()`, printed their status in `SUMMARY`, and wired all four into `failed_steps()` so any failure (including `created < total` labels) prints `[FAILED]`, alerts, and exits non-zero.
5. **`tools/new_repo.py` (#4805 R1–R3):**
   - Tracked `session_opened` inside `with classic_pat_session(DEFAULT_PAT_PATH) as pat:` so `pat_failure` is attributed ONLY when opening the session failed; any exception raised after opening (including `FileNotFoundError`, `RuntimeError`, and `requests.ConnectionError`) is captured as `body_exception`, reports the GitHub repository URL when `github_created` is True, never blames PAT setup, and falls through to `SUMMARY`, `failed_steps`, `[FAILED]`, operator alert, and exit `1`.
6. **`tools/new_repo.py` (#4809 R1–R3):**
   - Added `_poetry_env()` stripping `VIRTUAL_ENV` and `POETRY_ACTIVE` and wired `run_command()` to apply it automatically for nested `poetry` invocations so they never modify AssemblyZero's own environment.
   - Added `_detect_poetry_env()` and reported the new repository's Poetry environment path (or exact `poetry --directory '<abs>' install` command if none was created) in the summary.
7. **`tests/unit/test_new_repo_4818_4808_4803.py` and `tests/unit/test_new_repo_no_auto_review_caller.py`:**
   - Added unit and real-Poetry tests covering all requirements and acceptance criteria of `#4818`, `#4808`, `#4803`, `#4804`, `#4805`, and `#4809`.
   - Updated `_ok()` in `tests/unit/test_new_repo_no_auto_review_caller.py` to emit a minimal `pyproject.toml` on `poetry init` so its mocked `--pypi` run satisfies the newly enforced `#4804` Python bootstrap check.
