# Implementation report: telemetry names the target repository and records completion (issues 3232, 4913)

Five tools changed: `tools/run_implement_from_lld.py`, `tools/run_requirements_workflow.py`, `tools/run_implementation_spec_workflow.py`, `tools/github_protection_audit.py` and `tools/run_scout_workflow.py`. Nothing under `assemblyzero/` changed. The shape follows the fix to `tools/run_audit.py` in PR 4914: the target repository's name is resolved before `track_tool` opens, and the exit is taken after the block closes. Issues 3237 and 3238, also in `tools/run_requirements_workflow.py`, are not part of this change.

## 3232: the repo dimension names the repository a run targets

On origin/main at f2e32f8e the string `repo="AssemblyZero"` stood at 10 sites in 7 files under `tools/` (the issue counted 13 in 9; `tools/run_audit.py` was fixed in PR 4914, and the two under `assemblyzero/telemetry/` are docstring examples).

- `tools/run_implement_from_lld.py`: both `workflow.cost` emits, on the failure path and on success, go through a new module-level `emit_run_cost(repo_root, issue_number, total_cost, *, status=None)`, which names `repo_root.name`. Both sites pass `original_repo_root`, the root `--repo` named, because `repo_root` is later reassigned to the worktree the run cuts. The metadata is unchanged: the failure event still carries `status: failed`, the success event carries no status.
- `tools/run_requirements_workflow.py` and `tools/run_implementation_spec_workflow.py`: `print_result(final_state, target_repo)` takes the run's resolved target and names `target_repo.name` in its `workflow.cost` event. Its three callers already held `target_repo`.
- The `track_tool` entry points of the implementation and requirements tools take a new `_target_repo_name(argv)`, resolved as the tool's own code resolves the target: `--repo`, then (requirements only) the repository that holds `--brief`, then the repository that holds the working directory. It is empty when git names none, and the run then refuses and alerts as before. It uses the tool's own parser, so an argument error still exits 2 before any event.
- Left as they are, after reading:
  - `tools/github_protection_audit.py` takes no `--repo`: it scans every repository of `--owner` and writes its report into this repository. The issue's statement that every listed tool takes `--repo` does not hold for it.
  - `tools/run_scout_workflow.py` takes no `--repo` and targets no repository; it searches public repositories and writes a brief.
  - `tools/backfill_telemetry.py` builds workflow events from this repository's own `logs/active/` (`resolve_workflow_logs_dir` defaults to it), so the name is correct by construction.
  - `tools/new_repo.py` line 459 is an operator alert, not a telemetry event, raised while stdin is detached at start-up, before any new repository exists.

## 4913: no sys.exit inside a track_tool block

`track_tool` emits `tool.complete` after its `yield` returns and `tool.error` from `except Exception`. `SystemExit` is a `BaseException`, so a `sys.exit` inside the block left only `tool.start`.

- All four entry points now store the exit code inside the block and call `sys.exit` after it closes.
- Inside the block each also catches `SystemExit` raised from deeper down and keeps its code: the alert-channel refusal (`alert.require_alert_channel` raises `SystemExit(1)`), a refused resume in the implementation tool, and an argument error in the protection audit. The plain shape alone would still have recorded no completion on those paths. Nothing is swallowed: `sys.exit` raises it again, with the same code, after the block closes. No alert is added; the refusal deliberately does not alert, because the channel is the broken thing, and the other paths alert where they happen.

## Not changed

- `assemblyzero/telemetry/emitter.py` and `__init__.py` mention `repo="AssemblyZero"` only in usage docstrings.
- Which consumers read the repo dimension was not traced, as in the issue.
