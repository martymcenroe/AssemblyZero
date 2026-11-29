# Implementation report: issue 4820

Closes the old-root lines in live runbooks (see issue 4819) and in the agent rules copy.

## What changed (counts read from `git diff --stat`: 18 files, 90 lines)

1. The old-root rewrite (`--apply --claude-md`) changed 49 lines in 11 files: 25 remain after restoring lines that name a repository outside this one's public set (below).
2. 34 lines the rewrite held for a person were judged by hand. 64 Git Bash spellings `/c/Users/mcwiz/Projects/<X>` (AssemblyZero, Aletheia, boostgauge and the placeholders `<repo>`, `{REPO}`, `TARGET_REPO`, `YourProject`, `OtherProject`, `MyNewProject`, `MyProject`) became `/home/mcwiz/Projects/<X>`.
3. Five sample-output or prose lines that used the Windows spelling for a path in a repository now on Ubuntu were respelled (`0901:219`, `0952:331`, `0952:379`, `0952:426`, `0940:71`).
4. `CLAUDE.md` lines 18 and 26 (`--repo /c/Users/mcwiz/Projects/TARGET_REPO`, a placeholder) became `/home/mcwiz/Projects/TARGET_REPO`; the agent copy `.agents/rules/repo-claude-md.md` was regenerated from it and its check mode prints ok.

## Restored

24 lines the rewrite changed name a repository that is not part of this public change. They stay as they were on main, by the membrane rule.

## Kept on purpose (Windows side)

- Files that live in the Windows Projects root itself (`claude-daily-audit.ps1`, `claude-heartbeat.ps1`, their logs, `claude-audit-state.json`, the backup logs, `CLAUDE.md`, `dependabot-fleet.log`): the scheduled tasks and the universal CLAUDE.md are still on Windows (runbooks 0903, 0911, 0940, 0941).
- Lines the rewrite turned into the Windows share spelling `\\wsl.localhost\Ubuntu\home\...` for a Windows scheduled task (0903 lines 60, 61, 345, 346; 0950 lines 122, 255, 355, 397).
