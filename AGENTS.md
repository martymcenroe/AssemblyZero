# AssemblyZero: rules for Codex

Written for Codex, and read after your global instructions, which apply here in full. Another agent that loads this file follows its own instructions where the two differ.

## What this repository is

AssemblyZero is the canonical source for core rules, tools and workflow. Fix a shared rule or tool here, not in a copy inside another project. Run the tools from `tools/` in this repository; do not copy them elsewhere.

Engineering standards are in `docs/standards/`.

## Running the workflows

Run every workflow script from `/home/mcwiz/Projects/AssemblyZero` with `poetry run python`, and name the target repository with `--repo`. Read `docs/babysit-protocol.md` before you run one.

Set `PYTHONUNBUFFERED=1`, or a background run shows no output.

Write an LLD for an issue:

```bash
PYTHONUNBUFFERED=1 poetry run python tools/run_requirements_workflow.py --type lld --issue NUMBER --repo /home/mcwiz/Projects/TARGET_REPO --yes
```

Implement code from an LLD:

```bash
PYTHONUNBUFFERED=1 poetry run python tools/run_implement_from_lld.py --issue NUMBER --repo /home/mcwiz/Projects/TARGET_REPO
```

- Only the LLD workflow takes `--yes`. The implementation workflow has no such flag.
- If an implementation run stops because its worktree already exists, pass `--no-worktree` only after you have confirmed that the stale worktree is archived or otherwise safe.

## Failing loudly

Every failure is loud: logged with details, stopping what depends on it, and alerting the operator. Read `docs/standards/0034-loud-failure.md` before you write error handling; `tests/unit/test_loud_failure_check.py` fails on a swallowed handler. Every implementation report states compliance in a "Loud-failure compliance" section.

## Before a landing

After the last test run and before the merge driver, archive the workflow lineage from inside the worktree, with the issue's number for `{ID}`:

```bash
poetry run python tools/archive_worktree_lineage.py --worktree . --issue {ID} --main-repo . --evict-venv
git commit -m "chore: archive workflow lineage (Closes #{ID})"
```

The first command stages what it copies; if it stages nothing, there is nothing to commit. `--evict-venv` removes the worktree's Poetry environment, and is refused while another process is running from the worktree or that environment.

Never put `[skip ci]` in a commit on a branch that will be landed.

## Closing a task

End with an open question. Do not offer numbered or yes/no options, and do not suggest the next issue unless a standing order is live.
