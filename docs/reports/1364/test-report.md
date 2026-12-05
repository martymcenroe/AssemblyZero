# Test Report: batch D46, docs only (#5040, #4958, #5041)

No code changed, so every requirement is checked by a fixed-string `grep -F -c`, one call per check, run on the untouched tree and again after the edits. Base: origin/main `8e4d6ced`. Full unit suite: docs-only, no suite run; `tests/unit/test_solo_runbook.py` 18 passed again after the rebase onto origin/main `b7ce704e`.

## Existing test

`tests/unit/test_solo_runbook.py` (its head-of-file test reads the protocol's first 1200 characters): 18 passed before, 18 passed after. Nothing above the protocol's line 12 changed.

## #5040, `docs/babysit-protocol.md`

| Check | Before | After | Needed |
|-------|--------|-------|--------|
| T1 `orchestrate.py` | 0 | 4 | at least 2 |
| T2 `STAGE_ORDER` | 0 | 2 | at least 1 |
| T4 `run_implementation_spec_workflow.py` | 1 | 2 | at least 1 |
| T4 `The implementation stage needs the spec stage` | 0 | 1 | 1 |
| T5 `AZ_MERGE_DRIVER` | 0 | 1 | at least 1 |
| T5 `--resume-from` | 0 | 2 | at least 1 |
| T6 `consolidated` | 0 | 0 | 0 |

T2: the seven stage names listed are those of `STAGE_ORDER` at `assemblyzero/workflows/orchestrator/state.py` 119.

T3, each flag named, counted as the quoted argparse string: in `tools/orchestrate.py`, `--issue`, `--repo`, `--dry-run`, `--mock`, `--resume-from`, `--skip-lld`, `--no-skip-lld`, `--skip-spec`, `--no-skip-spec`, `--gate-pr`, `--no-gate-pr`, `--ignore-capacity` and `--base-branch` each 1; in `assemblyzero/core/seats.py`, `--models` 2 and `--seat` 1 (`--seat` counts 0 in `tools/orchestrate.py`, as expected).

T5, where the tool and runbook 0923 differ: the failure banner (`tools/orchestrate.py` 145-146 and 154-168, through `assemblyzero/core/recovery_plan.py` `build_resume_command`) prints `poetry run python tools/speedrun_roll.py --issue N --repo <repo>`, which takes no `--resume-from` and resumes from the failed stage on its own. Runbook 0923 (41, 164-167) gives `orchestrate.py --resume-from <stage>`. Both commands exist; they differ only in which one each recommends. The protocol says only what both support: the banner names the failed stage and prints a resume command, and `--resume-from <stage>` starts `orchestrate.py` at a named stage.

T8: fixed-string searches of `docs/` (outside `docs/lineage`, `docs/audit`, `docs/audits` and `docs/reports`) for `two scripts` and `two-script` find no hit, before or after.

## #4958, `docs/runbooks/0903-windows-scheduled-tasks.md`

| Check | Before | After | Needed |
|-------|--------|-------|--------|
| T6 `C:\Users\mcwiz\Projects` | 17 | 0 | 0 |
| T6 `/c/Users/mcwiz/Projects` | 3 | 0 | 0 |
| T1 `.agy-rules-nightly-wrapper.log`, `wsl.localhost` spelling | 1 | 1 | 1 |
| T2 `.agy-rules-nightly.jsonl`, `wsl.localhost` spelling | 0 | 1 | 1 |
| `\\wsl.localhost\Ubuntu\home\mcwiz\Projects` | 9 | 27 | rise of 18 |
| `/home/mcwiz/Projects/` | 2 | 6 | rise of 4 |
| note phrase `were not found there` | 0 | 1 | 1 |

The `wsl.localhost` count rose by 18: 17 Windows-side lines and the note. The 3 bash-side lines now read `/home/mcwiz/Projects/`. In all, 20 lines respelled, and old-folder lines went from 20 to 0.

File names, before and after: `claude-daily-audit.ps1` 7 and 7, `claude-heartbeat.ps1` 3 and 3, `claude-audit-state.json` 3 and 3, `claude-daily-audit.log` 3 and 3, `claude-heartbeat.log` 3 and 3, `.universal-claude-md-backup.jsonl` 1 and 1, `.universal-claude-md-backup-wrapper.log` 1 and 1.

`ls -l` at `/home/mcwiz/Projects/` on 2026-12-04: none of the eight file names the old-folder lines carry was found; `.agy-rules-nightly-wrapper.log` was found (747 bytes, written 08:00 that day).

## #5041, the Historian

| Check | File | Before | After | Needed |
|-------|------|--------|-------|--------|
| T1 `Implemented \| #91` | system-overview | 1 | 0 | 0 |
| T1 `The Historian` | system-overview | 2 | 3 | at least 1 |
| T2 `removed with the dead issue workflow` | system-overview | 0 | 1 | 1 |
| T2 `ADR-0223` | system-overview | 6 | 7 | at least 6 |
| T3 `(removed` | ADR 0210 | 0 | 1 | at least 1 |
| T3 `ADR-0223` | ADR 0210 | 2 | 2 | at least 2 |
| T5 `Historian` | system-overview | 5 | 6 | at least 5 |
| T5 `Historian` | ADR 0210 | 1 | 1 | at least 1 |
| T5 `Historian` | data-flow | 2 | 2 | at least 2 |
| T5 `Historian` | workflow-interactions | 1 | 1 | at least 1 |

T4, the three sites:

- `docs/architecture/data-flow.md` 15, before `HistCheck["Historian Check<br/>(duplicate detection)"]`, after `HistCheck["Historian Check<br/>(duplicate detection)<br/>(removed, #691)"]`. Marked: the pipeline diagram has no banner and showed it as live.
- `docs/architecture/data-flow.md` 135, `| **Historian** | Issue brief | Past issues, closed lineage | Issue workflow (before drafting) |`, unchanged. Left: it sits in the RAG Data Flow section under its retired banner (line 76).
- `docs/architecture/workflow-interactions.md` 63, before `I_Hist["Historian Node"]`, after `I_Hist["Historian Node<br/>(removed, #691)"]`. Marked: the section has no banner and showed it as live.

## Membrane

A live visibility check found AssemblyZero public, the only repository the changed lines name. A fixed-string, case-insensitive count of the changed lines for each of the 71 private repository names a live listing gave: 0. The word the operator holds for a ruling: 0.

## Scope

`git diff --name-only` against the base lists only paths under `docs/`, and under `docs/reports/` only these two files.
