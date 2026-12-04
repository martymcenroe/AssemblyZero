# Implementation report: batch D14 (issues 3228, 3235, 4927)

Lead issue: #3228. Branch `3228-audit-janitor-drift`, cut from origin/main at bcc6f12f.

Each issue was checked against origin/main before any edit; all three were live.

## #3228: audit 0844 reads the inventory under either name

`tools/run_audit.py` looked only for `docs/0003-file-inventory.md`. Standard 0009 settles the names: child repositories use the 5-digit `docs/00003-file-inventory.md` that `tools/new_repo.py` writes, and AssemblyZero keeps its own 4-digit `docs/0003-file-inventory.md` (the standard's scope note). So 0844 SKIPped on every scaffolded repository.

- A new constant, `INVENTORY_FILE_NAMES`, lists `00003-file-inventory.md` then `0003-file-inventory.md`, with a comment giving standard 0009 as the reason.
- `check_0844_file_inventory_drift` looks for each in that order, adds an INFO finding `Inventory file: docs/<name>` naming the one it read, and uses that name in its read-error and parse-error messages and alerts.
- With neither file, the SKIP message says the repository has no file inventory and names both files it looked for, so it no longer reads as a check that found nothing wrong.
- The module docstring and `_parse_inventory_counts` docstring no longer name only the 4-digit file.

Not changed: `tools/new_repo.py` still spells its file name literally. The issue's longer fix (one shared definition for both tools) is not needed for the two to agree now that 0844 reads both names.

## #3235: the janitor writes and commits only with `--apply`

`tools/run_janitor_workflow.py` applied every auto-fix and committed it by default.

- New `--apply` flag. `build_initial_state` sets `dry_run = not args.apply`, so a bare run is a dry run: no file changed, no worktree pruned, nothing committed. `--create-pr` now says it applies with `--apply`.
- `--dry-run` is removed, as PR #4915 did for the verdict analyzer; argparse refuses it.
- `--auto-fix` takes `_parse_bool`, which accepts true/false, 1/0 and yes/no in any case and raises `argparse.ArgumentTypeError` for anything else, so `--auto-fix ture` is refused instead of silently meaning false.
- The summary says when a run was a dry run, prints `Would fix:` in place of `Fixed:`, and gives the status `[DRY RUN] N fix(es) not applied; pass --apply` instead of `[PASS] All clean` when fixes were planned and not applied.
- The module docstring and help text give the new flags.

Callers and docs of the retired flag: none outside the tool and `tests/unit/test_janitor/test_cli.py`. Nothing under `.github/workflows/` runs the janitor. The only other mentions are under `ideas/done/` and `docs/audit/done/`, which are not edited.

Found and filed, not fixed here: the dry run still files or updates the GitHub report of unfixable findings, because `n2_reporter` in `assemblyzero/workflows/janitor/graph.py` never reads `dry_run` (#4930). The help text says so. Also filed: `--apply` still commits on whatever branch is checked out, with no branch guard (#4932).

## #4927: the drift check's docstring gives all four exit codes

The module docstring of `tools/repo_drift_check.py` listed 0, 1 and 2 and said 2 covered every check error. It now lists 0, 1, 2 and 3 with the meanings `main`'s comment gives each. Code behaviour is unchanged.

## Files

- `tools/run_audit.py`
- `tools/run_janitor_workflow.py`
- `tools/repo_drift_check.py`
- `tests/unit/test_run_audit_inventory_name_3228.py` (new)
- `tests/unit/test_janitor/test_apply_gate_3235.py` (new)
- `tests/unit/test_repo_drift_exit_codes_4927.py` (new)
- `tests/unit/test_janitor/test_cli.py` (three tests moved from `--dry-run` to `--apply`)
