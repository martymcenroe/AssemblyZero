# Implementation Report — Batch H (Issues 4498 and 4445)

## Summary

1. **Issue 4498 — Ubuntu worktree Poetry virtualenvs and archival docstring/guard:**
   - Updated module and `evict_poetry_venv` docstrings in `tools/archive_worktree_lineage.py` to state the measured `poetry config virtualenvs.in-project` settings across Windows workstation (`true`), Ubuntu workstation (`false`, cached under `~/.cache/pypoetry/virtualenvs`), and GitHub Actions CI (`true` via `.github/workflows/ci.yml`).
   - Added `poetry_env_paths()` and `_parse_poetry_env_list()` in `tools/archive_worktree_lineage.py` and extended `processes_using()` so the busy-process guard also discovers external cached Poetry environments when no in-project `.venv` exists and checks `exe`, `cwd`, and `cmdline` against them (catching Linux symlinked `<env>/bin/python` processes running with `cwd` outside the worktree). Fails closed with loud `ERROR` + operator alert if `poetry env list --full-path` fails.
   - Preserved the opt-in `--evict-venv` contract so archival without `--evict-venv` still leaves environments untouched while tests run.
   - Updated `CLAUDE.md`'s lineage step to pass `--evict-venv` after the last test run and explicitly document Ubuntu vs Windows behavior (noting the merge driver also evicts Ubuntu worktree environments before removal).

2. **Issue 4445 — Real Vitest changed-line coverage verification:**
   - Exercised the exact Vitest coverage CLI flags and N5 (`verify_green_phase`) against a real `vitest@4` + `@vitest/coverage-v8@4` installation and real git repositories in `tests/unit/test_real_vitest_changed_line_coverage_4445.py`.
   - Verified both `coverage/coverage-summary.json` and `coverage/coverage-final.json` are generated cleanly, strict whole-file project thresholds (`99%`) are overridden cleanly via `--coverage.thresholds.*=0`, erased TypeScript interface lines are excluded from the denominator, covered changed lines pass N5 at `100.0%` despite `3.6%` whole-file coverage, uncovered changed lines report exact TypeScript line numbers (`web/src/engine.ts: 166-167`), and unimported newly added TypeScript modules report `0.0%` via `--coverage.include` rather than a measurement failure. No gate or stand-in discrepancies were found.

## Files Changed

- `tools/archive_worktree_lineage.py`
- `CLAUDE.md`
- `tests/unit/test_ubuntu_worktree_venv_4498.py`
- `tests/unit/test_real_vitest_changed_line_coverage_4445.py`
