# Implementation Report: #5157 Harden `new_repo.py` and `enable_dependabot.py`

## Summary

Applies the remaining live-audit fixes to `tools/new_repo.py` and `tools/enable_dependabot.py`:

- **`GITIGNORE_TEMPLATE` (`tools/new_repo.py`):** Added `data-dl/audio/*`, `data-dl/transcripts/*`, and `data-dl/reference/*` immediately before each `!<subdir>/.gitkeep` negation so downloaded binary assets inside those subdirectories are ignored by git while `README.md` and `.gitkeep` stay tracked. Expanded local post-setup verification in `_create_repo()` to probe all three subdirectories.
- **`--resume` convergence mode (`tools/new_repo.py`):** Added explicit `--resume` flag that validates a primary checkout on `main` with an initial commit and matching `origin` URL (refusing `--audit`, `--no-github`, stale worktrees, unborn repos, non-main branches, wrong `origin` URLs, and unrelated remote `origin/main` histories), skips local file overwrites, checks `GET /repos/{owner}/{name}` before creating, skips redundant push when remote `main` already includes `HEAD`, passes `skip_existing=True` to `_deploy_workflows_via_contents_api` (checking `GET /contents/...` first), syncs only untracked local workflows safely, and updates `stopped_run_guidance()` while keeping all `#4802` plain-rerun refusal wording intact.
- **Retry resilience & squash-merge parity:**
  - `tools/enable_dependabot.py`: routed all 7 HTTP calls through `_http_with_retry` (bounded 5xx/429/network backoff preserving `@patch("enable_dependabot.requests")` test seams) plus brief read-back propagation retry when freshly written toggles lag on a brand-new repository.
  - `tools/new_repo.py`: added bounded transient retry to Step 13 (`POST /user/repos`, `GET /repos/...`) and `verify_pr_sentinel_installation()`, added explicit `"allow_squash_merge": True` to `configure_repo_settings()`, updated `create_readme()` to omit Poetry commands under `--lang none`, and added `--template=` to `git init`.
