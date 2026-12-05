# Babysit Protocol (The Perdita Protocol)

> **Solo operation is the default; this document is the exception (#2087).**
> For an ordinary campaign run — launch, walk away, evaluate afterwards from
> artifacts — follow `docs/runbooks/0952-speedrun-operator-solo.md`. Watching a
> run costs tokens for the whole of its duration to learn what the logs already
> record.
>
> Use this protocol only when you intend to **intervene mid-run**: debugging a
> new failure mode live, or validating a change to the pipeline itself.

When the user says "babysit": run a workflow in the background, monitor its execution mechanically, and intervene only when the **Perdita Protocol** guardrails are triggered.

## The Perdita Shift (Mechanical Monitoring)

As of March 2026, babysitting has shifted from manual "human-watching-agent" to **Mechanical Safety Gates**. The agent is expected to babysit itself using the following rules:

1.  **Two-Strike Rule:** Maximum of 2 retries per file/node. If the second attempt fails, the workflow must **Halt and Plan**.
2.  **Surgical Context:** Retries must prune context (LLD + current file only) to conserve the $200/month Claude Pro Max token budget.
3.  **File Size Safety Gate:** Reject any 'Modify' operation that results in a >50% reduction in line count unless explicitly authorized.
4.  **Isolation:** Work only in isolated worktrees (`../AssemblyZero-{ID}`).

## Hard Rules

1. **ALWAYS redirect output to the target repo's `data/` directory.** Use `> /c/Users/mcwiz/Projects/{TARGET_REPO}/data/workflow-{ISSUE}.log 2>&1`, and launch with the Bash tool's `run_in_background` rather than `&`. Never `/tmp` (a hidden space the fleet's rules ban) and never `echo` (the shell guard denies it); the background launch reports the process itself, so `$!` is not needed (#3514).
2. **NEVER use the TaskOutput tool to monitor workflows.** Read the run's own record: the tool's first line is `[run] <tag> -> <path>` (#3503), and `<tag>-events.log` beside that path carries node transitions, the crash record and the left-in-place list. `tail -n 40 <path>` is the monitor.
3. **One workflow at a time** unless explicitly told otherwise.
4. **Token discipline is paramount.** Use surgical context pruning on all retries.
5. **When something produces no output, redirect to file FIRST.**
6. **Stay focused.** Don't propose parallel work while a babysit is in progress.

## Pipeline (LLD → Impl Spec → TDD)

All commands run from AssemblyZero. The `--repo` flag points to the target repo.

### One command for the whole chain: `tools/orchestrate.py`

Steps 1 to 3 below are the per-stage path. `tools/orchestrate.py` chains the three stages, and the stages around them, in one command. It runs the stages `STAGE_ORDER` names in `assemblyzero/workflows/orchestrator/state.py`, in this order: `triage`, `lld`, `visual`, `spec`, `impl`, `pr`, `cleanup`. Runbook 0952's speedrun roll (`tools/speedrun_roll.py`) is the default way to run a campaign and starts `orchestrate.py` children; run `orchestrate.py` yourself here only when you mean to watch and intervene.

```bash
cd /home/mcwiz/Projects/AssemblyZero
PYTHONUNBUFFERED=1 poetry run python tools/orchestrate.py \
    --issue {NUMBER} --repo /home/mcwiz/Projects/{TARGET_REPO} \
    > /home/mcwiz/Projects/{TARGET_REPO}/data/orchestrate-{NUMBER}.log 2>&1
```

- It writes no log file of its own. It prints its progress, so redirect it as Hard Rule 1 says.
- Flags: `--dry-run` (show the planned stages), `--mock` (mock model providers, no branch cut, no PR), `--resume-from <stage>`, `--skip-lld` or `--no-skip-lld`, `--skip-spec` or `--no-skip-spec`, `--gate-pr` or `--no-gate-pr` (the human gate before the PR), `--ignore-capacity`, `--base-branch`, and `--models` and `--seat` (the model profile, and one seat's override).
- The implementation stage needs the spec stage. It reads the implementation spec, and when none exists it stops with "No Implementation Spec found for issue #N", calls that a missing required input rather than a transient fault, and prints the `run_implementation_spec_workflow.py` command to run first (Step 2).
- A real run (neither `--dry-run` nor `--mock`) refuses with exit 2, before it spends anything, when `AZ_MERGE_DRIVER` does not name the merge driver's file, or when a provider is recorded as exhausted (`--ignore-capacity` starts it anyway).
- Resuming: a failed run's banner names the stage that failed and prints a resume command. `--resume-from <stage>` starts `orchestrate.py` at a named stage from `STAGE_ORDER`, as runbook 0923 documents.

### Step 1 — LLD
```bash
cd /c/Users/mcwiz/Projects/AssemblyZero
PYTHONUNBUFFERED=1 poetry run python tools/run_requirements_workflow.py \
    --type lld --issue {NUMBER} --repo /c/Users/mcwiz/Projects/{TARGET_REPO} --yes \
    > /c/Users/mcwiz/Projects/{TARGET_REPO}/data/lld-{NUMBER}.log 2>&1
```

### Step 2 — Implementation Spec
```bash
cd /c/Users/mcwiz/Projects/AssemblyZero
PYTHONUNBUFFERED=1 poetry run python tools/run_implementation_spec_workflow.py \
    --issue {NUMBER} --repo /c/Users/mcwiz/Projects/{TARGET_REPO} \
    > /c/Users/mcwiz/Projects/{TARGET_REPO}/data/impl-spec-{NUMBER}.log 2>&1
```

### Step 3 — TDD Implementation
```bash
cd /c/Users/mcwiz/Projects/AssemblyZero
PYTHONUNBUFFERED=1 poetry run python tools/run_implement_from_lld.py \
    --issue {NUMBER} --repo /c/Users/mcwiz/Projects/{TARGET_REPO} \
    > /c/Users/mcwiz/Projects/{TARGET_REPO}/data/tdd-{NUMBER}.log 2>&1
```

## Monitoring (The Perdita Watch)

Watch logs and watch for: `[CIRCUIT]`, `[STAGNATION]`, `ERROR`, `FAILED`, tracebacks, >120s silence.

Two-strike rule applies per issue per phase.

## Done Criteria

- LLD: `docs/lld/active/LLD-{NUMBER}.md` exists with APPROVED verdict
- Impl Spec: spec exists under `docs/lld/drafts/` with APPROVED verdict
- TDD: tests pass, no regressions

## Closing Issues

The naked `(#NUMBER)` format is permanently banned. You must NEVER use it in commit messages or PR titles.
You must append exactly `Closes #{NUMBER}` to every git commit message — never use `gh issue close`.
After push, verify issues show CLOSED on GitHub.

### Worktree Cleanup
Archival must happen BEFORE creating the PR. Inside your worktree, run:
```bash
poetry run python tools/archive_worktree_lineage.py --worktree . --issue {NUMBER} --main-repo .
git commit -m "chore: archive workflow lineage (Closes #{NUMBER})"
```
Submit the lineage as part of your feature PR.
