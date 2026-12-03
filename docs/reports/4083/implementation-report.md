# Implementation Report: Loud Failure for tools/new_repo.py (#4083)

## Summary

Resolved all remaining live Standard 0034 (ADR 0236) loud-failure sweep sites in `tools/new_repo.py`, removed all 3 parser-visible baseline entries (`run_post_create_hooks::swallowed_handler::1`, `_create_repo::swallowed_handler::1`, `_create_repo::swallowed_handler::2`), and updated all 68 sweep ledger rows in `docs/audits/0908-loud-failure-sweep-ledger.md`.

## Sites Resolved

- **Stdin detachment (`:409`, `:2790`):** `detach_stdin()` emits stderr `ERROR:`, alerts the operator, and raises `RuntimeError` if `os.dup2` fails on a real stdin descriptor; `main()` stops with exit 1 instead of ignoring the failure.
- **Python bootstrap (`:1531`, `:1534`, `:1542`, `:1546`, `:1560`, `:1574`, `:1584`, `:1612`, `:1641`, `:1661`, `:3328`):** Every failure branch in `create_python_project()` emits stderr `ERROR:` and calls `alert_operator`, and `_create_repo()` stops before creating any GitHub repository if Python bootstrap fails.
- **npm test-script check & settings merge (`:1930`, `:2045`):** `warn_npm_dirs_without_test_script()` and `create_settings_json()` emit stderr `ERROR:` and alert the operator on missing npm test scripts or unparseable `.claude/settings.json`; `_create_repo()` raises if `create_settings_json()` encounters unparseable JSON.
- **GitHub REST helpers (`:2139`, `:2142`, `:2167`, `:2168`, `:2201`, `:2202`, `:2260`, `:2312`, `:2314`):** `configure_branch_protection()`, `configure_repo_settings()`, and `_deploy_workflows_via_contents_api()` emit stderr `ERROR:`, alert the operator, and raise `RuntimeError` with status/stderr/cause; `create_canonical_labels()` logs stderr `ERROR:` + alerts on non-zero exit and raises `RuntimeError` on timeout/`OSError`.
- **Post-create hooks (`:2781`):** `run_post_create_hooks()` emits stderr `ERROR:` and calls `alert_operator` when a hook raises (without ever exposing the PAT), clearing `run_post_create_hooks::swallowed_handler::1`.
- **CLI pre-flight & scaffold validation (`:2918`, `:2976`, `:2993`, `:3003`, `:3125`, `:3147`, `:3192`, `:3466`, `:3500`, `:3510`, `:3518`):** All pre-flight exits emit stderr `ERROR:` and alert; `validate_scaffold()` treats unavailable `packaging`/`PyYAML` as blocking errors; `_create_repo()` fails the gate on any blocking or advisory validation error, distinguishes `git check-ignore` error codes (`> 1`) from not-ignored (`1`), and aborts before creating a GitHub repo if local verification fails.
- **GitHub remote setup steps (`:3579`, `:3582`, `:3604`, `:3613`, `:3628`, `:3643`, `:3660`, `:3672`, `:3686`, `:3690`, `:3709`):** `POST /user/repos`, `git remote add`, `git push`, repo starring, workflow upload, Step 16 `git fetch`/`git pull` (which fetches first, stages `.github/workflows` aside, and restores it if `git pull` fails), repo settings, branch protection, partial labels, and Dependabot enablement all emit stderr `ERROR:` and raise into `_create_repo()`'s loud-failure handler (summary + `alert_operator` + exit 1), clearing `_create_repo::swallowed_handler::1` and `swallowed_handler::2`.
- **Prior retirements/fixes recorded in ledger:** Cerberus PEM sites (`:49`, `:2676`, `:2690`, `:2699`, `:2709`, `:2960`, `:3731`, `:3742`, `:3745`) retired by `#4724`/`#4728`; pr-sentinel checks (`:2630`, `:2635`, `:2637`, `:3843`) fixed by `#4785`; per-repo hook step (`:3257`) removed by `#4137`; summary/exit handling (`:3016`, `:3780`, `:3847`, `:3853`, `:3861`, `:3881`, `:3885`) fixed by `#4136`.

## Regression Suite

Added `tests/unit/test_new_repo_loud_failure_4083.py`.
