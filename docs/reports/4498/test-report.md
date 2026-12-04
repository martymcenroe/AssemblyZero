# Test Report — Batch H (Issues 4498 and 4445)

## Checks Executed

1. **Ruff lint on changed/added Python files:**
   - `ruff check tools/archive_worktree_lineage.py tests/unit/test_ubuntu_worktree_venv_4498.py tests/unit/test_real_vitest_changed_line_coverage_4445.py`
   - Result: `All checks passed!`

2. **Targeted suites:**
   - `tests/unit/test_ubuntu_worktree_venv_4498.py`: `6 passed` (T1 measured `poetry config virtualenvs.in-project`, R3 `CLAUDE.md` check, T2 real linked worktree + isolated cached Poetry venv eviction leaving zero orphan env directories after `git worktree remove`, T3 unit + live Linux subprocess running from cached venv blocking eviction until process exits, and fail-closed `poetry_env_paths` error check).
   - `tests/unit/test_real_vitest_changed_line_coverage_4445.py`: `5 passed` (T1 verbatim CLI flags writing both `coverage-summary.json` and `coverage-final.json`, T2 covered changed lines + erased TS interface passing N5 at `100.0%`, T2 uncovered changed lines naming `web/src/engine.ts: 166-167` at `50.0%`, T2 unimported new TS module measured at `0.0%` naming `web/src/unimported.ts: 2-3`, R3 missing coverage provider halting in preflight).
   - Archival, merge instructions, loud failure, fail-open, gate hygiene, and gate registry suites: all passed (`82 passed` + `108 passed`).

3. **Full unit suite (uncontended, worktree Poetry venv):**
   - `PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q`
   - Result: `16523 passed, 67 skipped, 7 deselected, 7 xfailed in 729.16s (0:12:09)`.
