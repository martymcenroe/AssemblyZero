# Implementation Report: #5160 AGENTS.md for Codex

## Summary

Adds a root `AGENTS.md`, written by hand for Codex from this repository's `CLAUDE.md`, and `tests/unit/test_agents_md_5160.py`, which holds its opening, size and not-a-copy rules. `CLAUDE.md` is not changed.

## Source of each rule in AGENTS.md

Line numbers are those of `CLAUDE.md`.

| Rule in `AGENTS.md` | Source |
|---|---|
| Opening: who the file is for, read after the global instructions | Issue #5160, point 5 |
| This is the canonical source; fix shared rules and tools here | Lines 5 and 6 |
| Run tools from `tools/`, do not copy them elsewhere | Line 6 |
| Engineering standards are in `docs/standards/` | Line 43 |
| Run workflow scripts from this directory with `poetry run python` | Lines 10, 17, 25 and 37 |
| Name the target repository with `--repo` | Line 37 |
| Read `docs/babysit-protocol.md` before running a workflow | Line 11 |
| Set `PYTHONUNBUFFERED=1` | Line 33 |
| LLD workflow command | Lines 13 to 19 |
| Implementation workflow command | Lines 21 to 27 |
| Only the LLD workflow takes `--yes` | Line 35 |
| Pass `--no-worktree` only after confirming the stale worktree is safe | Line 36 |
| Failures are loud; standard 0034, its test, the report section | Line 41, which names `WORKFLOW.md`; its "Loud Failure" section |
| Archive the lineage after the last test run, before the merge driver | Lines 55 to 58 |
| The archive stages what it copies; what `--evict-venv` removes and when it is refused | Line 60 |
| No `[skip ci]` on a branch that will be landed | Line 62 |
| Close with an open question; no options; no next issue | Line 47 |

## What is left out of CLAUDE.md, and why

| Section or line | Reason |
|---|---|
| Line 3, universal rules are auto-loaded | A Claude Code loading mechanism; Codex reads its global instructions |
| Line 34, nested Claude sessions | Concerns the Claude provider's own environment variable; no action is asked of the writer |
| Line 37, running from the wrong directory | Carried by the rule to run from this directory |
| Line 42, `tools/` holds merge and batch-workflow tooling | `tools/` is already covered; the word "merge" is stale (below) |
| Line 41, `WORKFLOW.md` as the home of workflow gates | Only its loud-failure rule is carried. The file also tells a reader to commit some changes directly to `main` and to read `CLAUDE.md` |
| "Merging PRs", lines 51 to 53, land with the merge driver and never by hand | The global instructions say it |
| Line 60, Poetry's environment paths on each system and the Windows case | Codex runs on Ubuntu; only the effect of the flag is needed |
| Line 62, why `[skip ci]` matters and the Actions bill | History and reason; the rule is carried |
| "Banned Practices", regular expressions | The global instructions ban them outright |

## Stale lines found, not carried and not changed

- `CLAUDE.md` line 42 names "merge" among the tooling in `tools/`; no merge tool for landing a branch is there.
- `CLAUDE.md` line 62 says `[skip ci]` skips the `test` check. The `test` job in `.github/workflows/ci.yml` is `if: false`, so it does not run either way.
- `WORKFLOW.md`, which `CLAUDE.md` line 41 names, says docs may be committed directly to `main`, and points to `CLAUDE.md` for a post-merge cleanup procedure that the merge driver now does.
- `docs/babysit-protocol.md` spells its log path for Git Bash on Windows and names Claude Code tools.

## Loud-failure compliance

No program code changed. The one new file of Python is a test, with no handler and no fallback.
