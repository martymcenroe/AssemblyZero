# Implementation Report: batch D46, docs only (#5040, #4958, #5041)

Lead issue for the branch and worktree: parent: #1364. The batch also serves parent: #1692. Both parents stay open. Base: origin/main `8e4d6ced`. Every changed path is under `docs/`. Suite figure: docs-only, no suite run; `tests/unit/test_solo_runbook.py` 18 passed again after the rebase onto origin/main `b7ce704e`.

## #5040: the babysit protocol names `tools/orchestrate.py` (parent: #1364)

`docs/babysit-protocol.md` gains one subsection, "One command for the whole chain: `tools/orchestrate.py`", inside the Pipeline section and before Step 1 (17 added lines). It says:

- Steps 1 to 3 are the per-stage path, and `tools/orchestrate.py` chains them and the stages around them in one command, running the stages `STAGE_ORDER` names (`triage`, `lld`, `visual`, `spec`, `impl`, `pr`, `cleanup`, read at `assemblyzero/workflows/orchestrator/state.py` 119).
- The relation to runbook 0952, worded as that runbook gives it (its line 5 and its `--models` row): the speedrun roll is the default way to run a campaign and starts `orchestrate.py` children; this protocol runs `orchestrate.py` directly only to watch and intervene. Default chosen: the tool is called "one command for the whole chain", not "the primary entry point".
- The command in the protocol's own redirect pattern (Hard Rule 1), with `--issue` and `--repo`, in the Ubuntu spelling.
- That the tool writes no log file of its own. The parent's "consolidated log" was not found: `tools/orchestrate.py` prints to stdout and never calls `assemblyzero/core/run_record.py`.
- The flags read at `tools/orchestrate.py` 184-226 and `assemblyzero/core/seats.py` 555-574.
- That the implementation stage needs the spec stage, worded from `assemblyzero/workflows/testing/nodes/load_lld.py` 1519-1532 and `build_spec_command` at 739-752.
- The two refusals before spending (exit 2): the merge driver check (`tools/orchestrate.py` 264-284, `assemblyzero/core/merge_driver.py` `check_configured` 61-78, `AZ_MERGE_DRIVER`) and the exhausted-provider check (315-347).
- Resuming, written from what the tool and runbook 0923 agree on: the failure banner names the failed stage and prints a resume command, and `--resume-from <stage>` starts `orchestrate.py` at a named stage. See the test report for where they differ.

Left out: the parent's `CLAUDE.md` half (its acceptance 1 and 2). The file is outside `docs/` and changes only on the operator's word. The protocol's existing `/c/Users/mcwiz/Projects` lines (25 and the three step blocks) are outside this batch (see #4780).

## #4958: runbook 0903 names the Ubuntu Projects root

`docs/runbooks/0903-windows-scheduled-tasks.md`: the 20 lines that named the old Windows Projects folder are respelled. The 17 paths Windows reads (table cells and PowerShell lines) now read `\\wsl.localhost\Ubuntu\home\mcwiz\Projects\<name>`, and the 3 paths a bash block reads now read `/home/mcwiz/Projects/<name>`. Only the folder part changed; every file name stays. One note under "Scheduled Tasks Overview" says why and what was checked: on 2026-12-04, `ls -l` found none of the daily audit, heartbeat or universal CLAUDE.md backup files, nor the agy rules task's JSONL log, at the Ubuntu root, so each path is to be confirmed before use. The header is now Version 1.3, Last Updated 2026-12-04. Nothing was moved or created. Whether those tasks still run, and from where, is not claimed.

## #5041: the Historian marked removed (parent: #1692)

Commit `7980701a` (PR #725, merged 2026-03-10) deleted `assemblyzero/workflows/issue/` (15 files, `nodes/historian.py` among them), `tools/run_issue_workflow.py` and `tests/unit/test_historian.py` under #691 ("chore: remove dead workflows/issue/ directory"). The same PR carried #704, the A06 audit fix, which is not the removal, so the marks cite #691 and PR #725.

- `docs/architecture/system-overview.md`: a second banner under the ADR-0223 banner saying the Historian's module was removed with the dead issue workflow and is not part of the ADR-0223 retirement; the node label reads "The Historian (removed)"; the row reads `Removed (#691, PR #725)` with the module marked `(deleted)`; the Intelligence Layer sentence says the Historian "(removed with the issue workflow) checked for duplicates".
- `docs/adrs/0210-discworld-persona-convention.md` 40: `Historian node (removed, #691)`, in the form of rows 37-39.
- `docs/architecture/data-flow.md` 15: the `HistCheck` node keeps "(duplicate detection)" and gains "(removed, #691)". Line 135 is left: it sits under the section's retired banner at line 76.
- `docs/architecture/workflow-interactions.md` 63: `I_Hist` gains "(removed, #691)", in the form of `R_Lib` at 78.

No row, node or edge was deleted. Left out: the wiki half of parent: #1692 (another repository), and `docs/0003-file-inventory.md` 404, 411 and 412, whose column may record the file's presence rather than the ADR's status.

## Not built

The `CLAUDE.md` edit; any wiki change; any change under `assemblyzero/`, `tools/` or `tests/`; a consolidated orchestrator log; moving or creating any scheduled-task file; a change to the 0003 all-documents table.
