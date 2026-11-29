# Test report: issue 4820

Data-only: every changed file is under `docs/` or is `CLAUDE.md` or `.agents/rules/`, so no test suite was run (rule: a data-only change pushes after its targeted tests).

Targeted checks:

- T1: `old_root_rewrite.py --checkout <worktree> --claude-md` after the change reports 24 lines in 4 files that would change, all of them the lines restored by the membrane rule; 0 CLAUDE.md lines; 0 held.
- T2: the remaining `Users/mcwiz/Projects` lines in `docs/runbooks` are the Windows-side files and share spellings listed in the implementation report, plus the restored lines.
- T3: the 24 restored lines are identical to `origin/main`.
- T4: `agy_repo_rules.py --repo <worktree> --check` prints ok.
- T5: `git diff --name-only` lists only `docs/runbooks/`, `CLAUDE.md` and `.agents/rules/repo-claude-md.md`, and the two reports.
