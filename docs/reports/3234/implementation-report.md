# Implementation report: issues 3234, 3237 and 3238

Batch D10. Branch `3234-silent-exit-codes-resume-graph`, cut from `origin/main` at `914bb8b4`.

## Issue 3234: the janitor's two failure classes shared exit code 2

Checked against `origin/main` first. The issue's first requirement (drop the `if not args.silent:` guard from both error paths) was already done: both messages reach stderr under `--silent`. The second was still live: "not a git repository" and an unexpected exception both returned 2, and `main`'s docstring listed one fatal code.

`tools/run_janitor_workflow.py`:

- New module constants `EXIT_CLEAN` (0), `EXIT_UNFIXABLE` (1), `EXIT_FATAL` (2) and `EXIT_NOT_A_GIT_REPO` (3).
- A working directory outside any git repository now returns 3. A crash keeps 2, because the janitor graph's own HALT node already sets `exit_code` 2 for a fatal halt, so 2 stays "fatal" everywhere.
- Each alert's `consequence` names the code the run returns.
- The module docstring gains an exit-code table and says `--silent` quiets only the success summary; `main`'s docstring lists all four codes.

## Issue 3237: the resumed review hand-built a drifted copy of the requirements graph

`run_resume_review` re-declared nine nodes and six routing maps. Read against `assemblyzero/workflows/requirements/graph.py` on `origin/main`, the copy differed on more routes than the issue lists:

- Ponder's map shared no key with what `route_after_ponder` returns (the issue's point 1).
- Test-plan validation routed into Ponder, the order #565 reversed, and could not reach N2 or N3 (point 2).
- `N5_FINALIZE -> END` was unconditional, the edge #2233 replaced (point 3).
- Not in the issue: `route_after_generate_draft`'s map lacked `N_ponder_stibbons`, and Ponder, both human gates and finalize lacked the `HALT` destinations #3864 added.

The fix is the one the issue names. `create_requirements_graph` takes `start_at` (default `N0_LOAD_INPUT`) and adds the `START` edge to it, refusing with `ValueError` a name that is not one of its nodes. `run_resume_review` now compiles `create_requirements_graph(start_at=N3_REVIEW)`, so the node set and every route exist once. The resumed nodes also narrate their position as the full run's do. About 120 lines of hand-built graph are gone, along with an unused `compiled` local, a ruff F841 finding on `origin/main`.

## Issue 3238: `--all` treated any lineage directory as a finished brief

N0 creates the lineage directory before anything is drafted, so `--all` skipped every brief whose run had ever started, counted it as Skipped, and exited 0.

`tools/run_requirements_workflow.py`:

- New `brief_lineage_state(slug, target_repo)` reads the lineage's `NNN-<kind>.md` artifacts, both at the top level and in each per-run subdirectory (#1467), and returns `new`, `complete` (a `NNN-final.md` exists), `halted` (a draft and no final) or `unstarted` (no draft and no final).
- `run_all_briefs` skips a complete brief as `SKIPPED (complete...)` and runs again a brief that never got past its first draft (`REPROCESSING`). A halted brief gets `SKIPPED (halted, resumable...)` with the `--resume` line that finishes it. The rest of the batch still runs. The summary counts Processed, Reprocessed, Skipped (complete) and Halted separately.
- When any brief is halted, the batch raises `RunFailed` after its summary, naming each halted brief, so it exits 1 and alerts once. The alert names no single brief, and its consequence says every other brief ran.
- `audit_dir_exists` is unchanged: `--resume` still uses it, correctly, to ask whether there is anything to resume.

## Files

- `tools/run_janitor_workflow.py`
- `tools/run_requirements_workflow.py`
- `assemblyzero/workflows/requirements/graph.py`: the `start_at` parameter. It is outside the work order's file list, but issue 3237 names it as the fix.
- `tests/unit/test_janitor/test_exit_codes_3234.py` (new), `tests/unit/test_janitor/test_cli.py`, `tests/unit/test_utility_tools_loud_failure_4085.py`, `tests/unit/test_run_requirements_workflow_loud_failure.py`

## Not changed

- The janitor's `--auto-fix` default (issue 3235) needs an operator ruling and stays out of this batch.
- No distributable package changed behaviour, so the version stays 0.1.0.
