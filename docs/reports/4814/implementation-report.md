# Implementation report: rewrite old roots to the new place (#4814)

Source: the coordinator's session of 2026-11-28.

AssemblyZero and the other repositories moved from `/mnt/c/Users/mcwiz/Projects/<name>` to `/home/mcwiz/Projects/<name>`. The rewrite tool changed each old root in tracked files to its new place and held for a person every line it could not judge.

## What changed

- First commit, the whole rewrite on origin/main: 143 lines in 28 files, 2 of them CLAUDE.md lines; 5419 lines kept; 34 held for a person (left as they were).
- `.agents/rules/repo-claude-md.md` regenerated from CLAUDE.md; the generator's check mode reports it clean.
- Second commit: the sixteen runbooks under `docs/runbooks/` that the kept branch `4780-runbook-paths` changes were put back to origin/main's text, left to that branch. Of the sixteen, eleven had rewritten lines (49 lines in total); five (0926, 0927, 0934, 0940, 0952) had none.
- Net change of the pull request: 94 lines in 17 files (one of them the agy copy, regenerated), counted from `git diff --stat origin/main`.

## What was restored, and why

- The sixteen runbooks, as above, by instruction: the kept branch changes them.
- Membrane: every changed line outside those sixteen was checked against the list of private repositories; none names one. No other line was restored.
- Windows spellings in code: no Python or other code file changed. `.assemblyzero/config.example.json` lines 5 and 6 carry the share spelling in its `windows` field by design.

## Tests

Not data-only: `.assemblyzero/config.example.json` and `.implement-status-608.json` are JSON that code may read, so the full suite runs; see the test report.
