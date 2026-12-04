# CLAUDE.md - AssemblyZero

Universal rules at `Projects/CLAUDE.md` are auto-loaded for all projects.

AssemblyZero is the canonical source for core rules, tools, and workflow.
Fix things in AssemblyZero, not in local project copies. Tools execute from `AssemblyZero/tools/`, not copied locally.

## Running Workflows (CRITICAL)

All workflow scripts live in `tools/` and MUST be run from the AssemblyZero directory with `poetry run python`.
Babysit protocol: read `docs/babysit-protocol.md` before running.

### LLD Workflow (write an LLD for an issue)

```bash
cd /home/mcwiz/Projects/AssemblyZero
PYTHONUNBUFFERED=1 poetry run python tools/run_requirements_workflow.py \
    --type lld --issue NUMBER --repo /home/mcwiz/Projects/TARGET_REPO --yes
```

### Implementation Workflow (implement code from an LLD)

```bash
cd /home/mcwiz/Projects/AssemblyZero
PYTHONUNBUFFERED=1 poetry run python tools/run_implement_from_lld.py \
    --issue NUMBER --repo /home/mcwiz/Projects/TARGET_REPO 
```

### Common Gotchas

| Gotcha | Fix |
|--------|-----|
| No output in background runs | `PYTHONUNBUFFERED=1` — Python buffers stdout when not on a TTY |
| Nested Claude sessions fail | The provider clears `CLAUDECODE` itself for every nested `claude -p` (#3505); no prefix is needed. `PYTHONUNBUFFERED=1 poetry run ...` still applies for output |
| `--yes` flag on implementation | Does NOT exist — only the LLD workflow has `--yes` |
| Worktree already exists | ONLY if you have confirmed the stale worktree is archived/safe: use `--no-worktree` flag |
| Workflow runs from wrong dir | ALWAYS `cd` to AssemblyZero first. The `--repo` flag points to the target |

## Key Files

- `WORKFLOW.md` — Development workflow gates (worktrees, reviews, reports)
- `tools/` — Shared tooling (merge, batch-workflow)
- `docs/standards/` — Engineering standards (0001–0999)

## Cascade Prevention

After a task, close with an open-ended question; never offer numbered or yes/no options or suggest the next issue, except while a standing order is live. The root CLAUDE.md's "Communication", "Hard Rules" and "Standing Orders" sections carry the full rule.

## Merging PRs

Land every PR with the merge driver, as the root CLAUDE.md "Merging PRs (Universal)" says, and when it fails follow the route that section gives for the stage it printed. The driver pushes, opens the PR, merges, removes the worktree and deletes the branch; never do any of those by hand (#3803).

**The one override: archive the lineage before the driver runs.** Inside the worktree, after the last test run:

```bash
poetry run python tools/archive_worktree_lineage.py --worktree . --issue {ID} --main-repo . --evict-venv
git commit -m "chore: archive workflow lineage (Closes #{ID})"
```

It copies the lineage and stages it. Without `--evict-venv`, it leaves the worktree's poetry environment alone so it can run safely while tests are still running (#3614, #3626). On Ubuntu (`virtualenvs.in-project = false`), Poetry caches each worktree's environment under `~/.cache/pypoetry/virtualenvs`, outside the worktree where `git worktree remove` cannot reach it (#4498); passing `--evict-venv` after the last test run removes it (and the merge driver also evicts Ubuntu worktree environments before removing the worktree). On Windows (`virtualenvs.in-project = true`), `.venv` lives inside the worktree and `git worktree remove` deletes it with the worktree, so `--evict-venv` is unnecessary. Eviction always refuses while any other process runs from the worktree or its cached Poetry environment (#3614, #3626, #4498).

**Never put `[skip ci]` in a commit on a branch the driver lands.** GitHub skips the `test` check when the head commit carries it, and the PR merges anyway: PR #3683 merged with only the two pr-sentinel checks run. The driver pushes a branch once, which is what keeps the Actions bill down.

## Banned Practices (Agent Limitations)

**NEVER USE REGEX.** You must never use regular expressions (e.g., in Python scripts, grep, re.search, etc.) to scan, parse, or process code in place of manual reading and comprehension. Regex is permanently banned for auditing and review tasks.
