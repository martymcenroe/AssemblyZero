# Implementation Report — Issues #4810, #4806, #4802

## Summary

Completed the remaining three `tools/new_repo.py` and `tools/assemblyzero-generate.py` reliability fixes: dedicated `poetry add` timeout and non-blocking post-failure scaffold validation (`#4810`), removing absolute AssemblyZero paths from tracked `.claude/project.json` files (`#4806`), and replacing false resume claims with honest stopped-run guidance for all three partial states (`#4802`).

## Changes

### `#4810` — `poetry add` timeout & valid scaffold on Step 2 failure
- `tools/new_repo.py`:
  - Added `DEFAULT_COMMAND_TIMEOUT_SECONDS = 60` and `POETRY_ADD_TIMEOUT_SECONDS = 300`, and added an optional `timeout` parameter to `run_command()`.
  - Step 1b normalizes `requires-python` and `license` right after `poetry init` (before Step 2 `poetry add`), so a `poetry add` non-zero exit or `TimeoutExpired` leaves a scaffold with valid PEP 440 `requires-python` that `validate_scaffold()` passes without aborting.
  - Step 2 passes `timeout=POETRY_ADD_TIMEOUT_SECONDS` and prints an explicit timeout warning naming the `300s` limit and manual recovery command while returning `False` so `python_ok` records the bootstrap failure.

### `#4806` — No absolute AssemblyZero path in tracked `.claude/project.json`
- `tools/new_repo.py`: `project_json_content()` now writes `"inherit_from": "AssemblyZero"` (a logical repo name with no absolute path, drive letter, or WSL share).
- `tools/assemblyzero-generate.py`: added `resolve_inherit_from()` resolving bare logical names like `"AssemblyZero"` from the per-machine setting (`~/.assemblyzero/config.json` `paths.assemblyzero_root` when set, otherwise `projects_root.locate_repo("AssemblyZero")` over `paths.projects_roots_file`), stopping loudly naming the setting when AssemblyZero is not found there, while preserving full compatibility with legacy `project.json` absolute/relative paths via `inherit_from_path()`.

### `#4802` — Honest stopped-run guidance across all three partial states
- `tools/new_repo.py`:
  - Added `stopped_run_guidance()` covering all three partial states: local scaffold only (`not github_created`), GitHub repository created and nothing pushed (`github_created and not push_succeeded`), and pushed and not configured (`github_created and push_succeeded`).
  - Every stopped-run message accurately states that a second run of `new_repo.py` stops at pre-flight on existing local/remote state (does not resume) and gives the concrete operator next step for that state.
  - Removed all false resume claims from push-failure, PAT-failure, branch-protection, and `Next steps` output.

## Tests

- `tests/unit/test_new_repo_4810_4806_4802.py`: covers `#4810` T1–T3, `#4806` T1–T3, and `#4802` T1–T2 (including real second-run pre-flight refusal checks for all three states).
- Updated `tests/unit/test_new_repo.py`, `tests/unit/test_new_repo_ubuntu_run.py`, and `tests/unit/test_new_repo_no_auto_review_caller.py` for the logical `"AssemblyZero"` `inherit_from` and `run_command(..., timeout=...)` signature.
