# Test Report: Issue 4774

## New & Updated Regression Suites

`tests/unit/test_projects_roots_conversion_4774.py` verifies all three test pillars:

- **T1 (R1):** Repository-wide AST scan over `tools/**/*.py` and `assemblyzero/**/*.py` listing every importer of `assemblyzero.core.projects_root`, every caller of `projects_root()` / `projects_root_unix()`, and every `Path.home() / "Projects"` expression, plus verifying `tools/secret-inventory.sh` no longer defaults to `$HOME/Projects`, with a self-test proving synthetic violations fail fast.
- **T2 (R1, R2):** Two-root walker tests for all 7 converted walkers (`lint_per_repo_claude_md.py`, `audit_gitignore_drift.py`, `banned_command_sweep.py`, `audit_fully_landed.py`, `backfill_assemblyzero_flag.py`, `assemblyzero-permissions.py`, `secret-inventory.sh`), proving each visits repositories under both roots, reports and refuses to judge/modify duplicate repo names, and stops naming any missing root.
- **T3 (R3):** Two-root locator/matcher tests for all converted locators (`repo_drift_check.py`, `github_protection_audit.py`, `assemblyzero-permissions.py`, `batch_cleanup_security_hooks.py`, `batch_cleanup_quality_hooks.py`, `batch_deploy_hooks.py`, `assemblyzero-harvest.py`, `backfill_telemetry.py`, `land_staged_workflow.py`, `transcript_filters.py`), proving each finds a repository only under the second root and refuses a name present under both roots.

## Commands & Results

- `bash -n tools/secret-inventory.sh`: exit 0.
- `poetry run ruff check` across all 19 touched Python files: `All checks passed!`.
- Targeted suite (19 test modules including `test_fail_open_audit.py` and `test_audit_gate_hygiene_4248.py`): `667 passed` in `16.74s`.
- Full unit suite (`PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q`): `16553 passed, 67 skipped, 7 deselected, 7 xfailed` in `518.17s` (`8m 38s`).
