# Test Report: #5157 Harden `new_repo.py` and `enable_dependabot.py`

## Coverage

- Expanded `tests/unit/test_new_repo_reaudit_5155.py::TestGitignoreDataDir5155` to verify `data-dl/audio/recording.mp3`, `data-dl/transcripts/whisper.txt`, and `data-dl/reference/contract.pdf` return exit 0 (ignored) and `data-dl/{audio,transcripts,reference}/.gitkeep` return exit 1 (tracked) under real `git -c core.excludesfile=/dev/null check-ignore`.
- Added `tests/unit/test_new_repo_hardening_5157.py` covering `--lang none` README rendering, explicit `allow_squash_merge`, `_deploy_workflows_via_contents_api(skip_existing=True)`, `enable_dependabot.py` transient 5xx/429/network retries and read-back propagation retry, `verify_pr_sentinel_installation` retries, `--resume` safety refusals (incompatible flags, stale worktree, unborn repo, wrong branch, mismatched origin, unrelated remote history), and real-git two-run `--resume` convergence after Step 20 failure without overwriting local files.
- Added autouse `time.sleep` stub fixtures to `tests/unit/test_enable_dependabot.py` and `tests/unit/test_ops_tools_loud_failure_4046.py` and updated the three retryable-error loud-failure assertions in `test_ops_tools_loud_failure_4046.py` to verify bounded retry exhaustion while still stopping before `automated-security-fixes`.
- Verified with `poetry run ruff check` and full unit test pass across all `test_new_repo*`, `test_enable_dependabot`, `test_audit_gitignore_drift`, and all 21 related cross-module invariant/loud-failure suites.
