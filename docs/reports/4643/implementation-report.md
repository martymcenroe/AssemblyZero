# Implementation Report — AssemblyZero Core Tools Loud-Failure Batch (#4643, #4644, #4645, #4646)

## Scope

Fixes all 40 Standard 0034 loud-failure sweep-ledger sites across four core tooling scripts:

| Issue | Tool | Ledger Sites | Summary of Changes |
|---|---|---|---|
| `#4643` | `tools/archive_worktree_lineage.py` | 10 (`:53`, `:74`, `:94`, `:108`, `:124`, `:131`, `:145`, `:189`, `:197`, `:222`) | Document absent `docs/lineage/active/` as a legitimate no-op for non-workflow PRs; log `ERROR:` + `alert_operator` + re-raise on `shutil.copytree` `OSError`; carry `git rev-parse` return code and stderr into non-linked worktree refusals with `ERROR:` + alert; catch `git add` `CalledProcessError` and unexpected `git diff --cached` exit codes (`!= 0, 1`) with `ERROR:`, alert, and exit 1; log `ERROR:`, alert, and re-raise on `psutil.Error` in `_own_lineage()`; emit `ERROR:`, alert, and exit non-zero when `--evict-venv` lacks `pyproject.toml`, sees running worktree processes, or `poetry env remove --all` returns non-zero. Preserves zero deletion calls (`rmtree`/`unlink`/`remove`/`rmdir`). |
| `#4644` | `tools/assemblyzero-generate.py` | 6 (`:27`, `:132`, `:190`, `:215`, `:245`, `:249`) | Write `ERROR:` to stderr and call `alert_operator` before exiting 1 on missing `project.json`, missing project directory, missing templates directory, or zero generated `*.template` files; raise `ValueError` before writing any file containing unsubstituted `{{VAR}}` placeholders; wrap `main()` in an alerting exception handler returning exit 1. |
| `#4645` | `tools/assemblyzero-harvest.py` | 12 (`:27`, `:63`, `:68`, `:75`, `:83`, `:95`, `:136`, `:199`, `:213`, `:255`, `:308`, `:446`) | Remove silent `ImportError` fallback for `assemblyzero_config`; log `ERROR:`, alert, and exit 1 on missing/invalid/empty project registry or missing active project path; raise `FileNotFoundError` when AssemblyZero commands/tools/templates baseline directories are missing; read tool files strictly as UTF-8 raising `ValueError` with the path on undecodable bytes; log `ERROR:`, alert, and raise on unreadable project settings, AssemblyZero baseline settings, or `CLAUDE.md`; wrap `main()` in an alerting handler exiting 1. |
| `#4646` | `tools/assemblyzero-permissions.py` | 12 (`:40`, `:102`, `:215`, `:219`, `:276`, `:292`, `:492`, `:578`, `:641`, `:685`, `:937`, `:946`) | Remove silent `ImportError` fallback for `assemblyzero_config`; raise with `ERROR:` stderr and `alert_operator` on invalid/unreadable settings JSON; write `ERROR:` to stderr and alert when master settings repair fails (bad backup or no backup); chain exceptions with `from e` in `save_settings`; check and fail loudly with stderr `ERROR:`, alert, and exit 1 on `--audit`, `--clean`, `--merge-up`, and `--restore` failures; emit stderr `ERROR:` and alert in `quick_check`; abort `merge_up` immediately instead of skipping unloadable project settings; wrap `main()` in an alerting handler exiting 1. |

## Tests

- Added 40 regression tests in `tests/unit/test_az_tools_loud_failure_4643.py` (one per sweep-ledger site across all four issues).
- Verified existing tests (`test_worktree_cleanup.py`, `test_archive_keeps_venv.py`, `test_archival_tool_passes_the_guard.py`, `test_rmtree_sites_are_gated.py`, `test_assemblyzero_generate.py`, `test_loud_failure_check.py`).
- Updated `docs/audits/0908-loud-failure-sweep-ledger.md` marking all 40 rows `FIXED` and regenerated `tests/fixtures/loud_failure_baseline.json` / `BASELINE_CEILING` if baselined sites were eliminated.
