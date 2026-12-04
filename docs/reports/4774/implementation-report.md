# Implementation Report: Issue 4774

## Summary

Converted every AssemblyZero tool that walked or located repositories under a single Projects root to use the multi-root API in `assemblyzero.core.projects_root` (`projects_roots()`, `repositories()`, `locate_repo()`, `missing_roots()`, `spellings()`), and documented all single-root / root-independent classifications (R1–R3 of #4774, R3 of #4773).

## Converted Walkers (R1, R2)

- `tools/lint_per_repo_claude_md.py`: converted `scan_fleet` and `main` from `config.projects_root()` to `projects_roots()` + `repositories()`; missing roots abort with exit 1 naming the missing root, and duplicate repo names across roots are reported as `DUPLICATE` without being judged.
- `tools/audit_gitignore_drift.py`: converted to `projects_roots()` + `repositories()` + `missing_roots()` (repeatable `--root`); stops with exit 2 on any missing root, reports duplicates to stderr without judging or modifying them, and applies `--apply` only to each resolved `row["path"]`.
- `tools/banned_command_sweep.py`: converted to `projects_roots()` + `missing_roots()` (repeatable `--root`); stops with exit 2 naming any missing root and reports duplicate repo names without judging them.
- `tools/audit_fully_landed.py`: converted to `projects_roots()` + `repositories()` (repeatable `--root`); stops naming missing roots, reports duplicate repo names without auditing either copy, and audits each resolved checkout path.
- `tools/backfill_assemblyzero_flag.py`: added `discover_repos_across_roots()` using `projects_roots()` + `missing_roots()` (repeatable `--root`); stops naming missing roots, excludes and reports duplicate repo names so `--apply` never mutates a stale copy, and acts only on resolved paths.
- `tools/assemblyzero-permissions.py`: replaced `Path.home() / "Projects"` and `config.projects_root_unix()` with `projects_roots()`, `repositories()`, `locate_repo()`, and `spellings()`; checks worktree vend patterns across every configured root's Unix spellings.
- `tools/secret-inventory.sh` + `assemblyzero/core/projects_root.py`: added `python -m assemblyzero.core.projects_root --require-all` CLI and updated `secret-inventory.sh` to walk every configured root when `PROJECTS_DIR` is unset, alerting and aborting before scanning if any root is missing.

## Converted Locators & Multi-Root Matchers (R1, R3)

- `tools/repo_drift_check.py`: converted from single-root `PROJECTS` to `projects_roots()`, `locate_repo()`, and multi-root `spellings()`; extracts paths from handoffs under any configured root, locates repos under the second root, and reports duplicates (`status="duplicate"`) rather than judging a stale copy.
- `tools/github_protection_audit.py`: converted `run_hook_verification()` and `main()` to resolve each target repository via `locate_repo()` across `projects_roots()`.
- `tools/batch_cleanup_security_hooks.py`: converted from single-root `PROJECTS` to `locate_repo()` across `projects_roots()`.
- `tools/batch_cleanup_quality_hooks.py`: converted from single-root `PROJECTS` to `locate_repo()` across `projects_roots()`.
- `tools/batch_deploy_hooks.py`: converted deprecated reference script from `PROJECTS` to `REPO_ROOT` + `locate_repo()` across `projects_roots()`.
- `tools/assemblyzero-harvest.py`: replaced `config.projects_root_unix()` with multi-root `spellings()`, and added `resolve_project_path()` resolving sibling `"../<name>"` registry entries via `locate_repo()` across `projects_roots()`.
- `tools/transcript_filters.py`: added `build_path_patterns()` checking every configured root's Unix/WSL/Windows spellings dynamically in `is_garbage()`.
- `tools/backfill_telemetry.py`: replaced both `Path.home() / "Projects"` hardcodes with `resolve_workflow_logs_dir()` and `resolve_friction_logs_dir()` backed by `locate_repo()` and `repositories()`.
- `tools/land_staged_workflow.py`: updated `checkout_path()` and `default_projects_root()` to locate target checkouts across all configured roots via `locate_repo()` when `projects_root` is omitted.

## Classified as Single-Root / Root-Independent (R1)

- `tools/speedrun_roll.py` (`--detach`, `schtasks`): single-repo CLI that forwards the explicit resolved `--repo` path verbatim; Windows-only `--detach` refuses on non-Windows.
- `tools/run_requirements_workflow.py` (`_detect_repo_from_path`): already root-independent (`git -C <brief_dir> rev-parse --show-toplevel`).
- `tools/run_implementation_spec_workflow.py` (`resolve_roots`): already root-independent (`--repo` or `git rev-parse --show-toplevel`).
- `assemblyzero/speedrun/worktrees.py` (`discover_pipeline_worktrees`) and `assemblyzero/speedrun/archive.py` (`find_orphan_worktrees`): single-root by design — scans `repo.parent` for sibling worktrees of one given repository.
- `tools/readonly_attribute_audit.py`: Windows-only NTFS/Drive ReadOnly attribute audit of one tree (`--root`, defaults to `PROJECTS`); exits on Ubuntu/Linux.
- `tools/assemblyzero_config.py`: legacy config provider defining `projects_root()` / `projects_root_unix()` / `projects_roots_file()`.
- `assemblyzero/workflows/testing/nodes/review_test_plan.py`: imports only `REPO_ROOT` for this AssemblyZero checkout.
