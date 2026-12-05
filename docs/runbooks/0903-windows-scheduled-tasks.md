# 0903 - Windows Scheduled Tasks

**Category:** Runbook / Operational Procedure
**Version:** 1.3
**Last Updated:** 2026-12-04

---

## Purpose

Documents the Windows Task Scheduler tasks that automate Claude Code operations: daily rotating audits across projects, hourly health/usage monitoring, and the daily fleet-wide dependabot sweep.

This runbook is also the **canonical pattern** for any new scheduled task an agent (or operator) creates. The Hard Rules below are mandatory; root `CLAUDE.md § Windows Scheduled Tasks` mirrors them for agent visibility outside this repo.

---

## Hard Rules (#1099)

When registering ANY new task — agent or operator:

1. **No admin required.** `Register-ScheduledTask` with default principal (current user) and default `-RunLevel` (Limited) does NOT need UAC. Never use `-Principal` to set a SYSTEM account, never use `-RunLevel Highest`, never use `schtasks /Create /RU SYSTEM`.
2. **Always include `-WindowStyle Hidden -NoProfile`** in the PowerShell argument string. Without those, the scheduled run pops a console that steals focus from whatever the user is doing — twice/hour for hourly tasks, daily for nightly tasks. The popup can intercept keystrokes and break the user's flow mid-sentence.
3. **Verify subprocess silence too.** `-WindowStyle Hidden` only affects the parent `powershell.exe`. Children that allocate their own console (winpty `PtyProcess.spawn`, interactive REPLs like `claude`/`gh auth`, `cmd /c start`) WILL still appear regardless of the parent's window-style. Test by manually firing the task (`Start-ScheduledTask -TaskName <name>`) and watching for window flashes.
4. **Use the user's gh credentials when the task does GitHub work.** Tasks running as the current user inherit `gh auth` from the user's profile. Don't try to thread a PAT through env vars or set up a service account; both lose review-attribution credit (cf. AssemblyZero #1091/#1092). The default current-user principal is also the right principal for credit.
5. **Runbook 0918's elevation claim is wrong.** It predates these rules. If a document tells you to "Run as Administrator" for a user-context `Register-ScheduledTask`, ignore it and follow this runbook (#1099).
6. **Never invoke `powershell.exe -NoProfile -Command "..."` from bash when the inline script contains `WindowStyle Hidden` or changes scheduled tasks.** Windows Defender flags it as `Trojan:Win32/PowhidSubExec.B`, quarantines the shell snapshot, and the command fails anyway. The operator runs such a command in his own PowerShell window, given verbatim on its own line.

---

## Scheduled Tasks Overview

| Task Name | Schedule | Purpose |
|-----------|----------|---------|
| Claude-DailyAudit | Daily 4:30 AM | Rotates through projects running `/audit` |
| Claude-Heartbeat | Hourly | Monitors usage quotas and Claude availability |
| Claude-Capture | Hourly :58 | Quota scrape just before hour boundary |
| Claude-AgyRulesNightly | Daily 5:45 AM | Keeps every repository's `.agents/rules/repo-claude-md.md` in step with its `CLAUDE.md`; opens and merges a PR per repository that drifted. Code lives in a private repository. (#4226) |
| Claude-UniversalClaudeMdBackup | Daily 5:55 AM | Nightly versioned snapshot of `\\wsl.localhost\Ubuntu\home\mcwiz\Projects\CLAUDE.md` into a private repository's canonical copy. Opens a PR on drift and merges it once checks pass. (#1262, #4226) |
| Claude-DependabotFleet | Daily 6:00 AM | Fleet-wide dependabot PR review + merge (#1091, #1092) |

**Paths in this runbook.** Every path below names the Ubuntu Projects root (`\\wsl.localhost\Ubuntu\home\mcwiz\Projects\` from Windows, `/home/mcwiz/Projects/` from bash), because the Windows Projects folder is no longer used. On 2026-12-04 the scripts, state file and logs of the daily audit, the heartbeat and the universal CLAUDE.md backup, and the agy rules task's JSONL log, were not found there by `ls -l`, so confirm each path before relying on it (see #4958).

---

## Claude-DailyAudit

### Configuration

| Property | Value |
|----------|-------|
| **Trigger** | Daily at 4:30 AM |
| **Script** | `\\wsl.localhost\Ubuntu\home\mcwiz\Projects\claude-daily-audit.ps1` |
| **Model** | Sonnet |
| **Max Turns** | 15 |

### Rotation Order

The audit rotates through these projects (one per night):

| Index | Project | Path |
|-------|---------|------|
| 0 | Aletheia | `\\wsl.localhost\Ubuntu\home\mcwiz\Projects\Aletheia` |
| 1 | AssemblyZero | `\\wsl.localhost\Ubuntu\home\mcwiz\Projects\AssemblyZero` |
| 2 | <repo> | `\\wsl.localhost\Ubuntu\home\mcwiz\Projects\<repo>` |
| 3 | <repo> | `\\wsl.localhost\Ubuntu\home\mcwiz\Projects\<repo>` |

### Quota Gate

The audit **skips execution** if weekly Claude usage is at or above 75%. This prevents audits from consuming quota needed for interactive work.

```
Weekly usage >= 75% → SKIP (logged as "SKIP | Weekly usage at X%")
Weekly usage < 75%  → RUN next repo in rotation
```

### State Tracking

| File | Purpose |
|------|---------|
| `\\wsl.localhost\Ubuntu\home\mcwiz\Projects\claude-audit-state.json` | Tracks last repo index and run time |

State file format:
```json
{
    "lastRepoIndex": 1,
    "lastRun": "2026-01-16 04:30:02",
    "lastRepo": "AssemblyZero"
}
```

### Output

| Output | Location |
|--------|----------|
| **Audit results** | `{project}/docs/audit-results/YYYY-MM-DD.md` |
| **Execution log** | `\\wsl.localhost\Ubuntu\home\mcwiz\Projects\claude-daily-audit.log` |

Log format:
```
YYYY-MM-DD HH:MM:SS | OK | RepoName | weekly:X% | input/output tokens | $cost
YYYY-MM-DD HH:MM:SS | SKIP | Weekly usage at X% (threshold: 75%)
YYYY-MM-DD HH:MM:SS | ERROR | RepoName | error details
```

---

## Claude-Heartbeat

### Configuration

| Property | Value |
|----------|-------|
| **Trigger** | Hourly (on the :01) |
| **Script** | `\\wsl.localhost\Ubuntu\home\mcwiz\Projects\claude-heartbeat.ps1` |
| **Model** | Sonnet |

### What It Tracks

| Metric | Source |
|--------|--------|
| Session usage % | `claude-usage-scraper.py` |
| Weekly usage % | `claude-usage-scraper.py` |
| Sonnet usage % | `claude-usage-scraper.py` |
| Claude availability | Minimal prompt test |
| Token cost | Claude API response |

### Output

| Output | Location |
|--------|----------|
| **Heartbeat log** | `\\wsl.localhost\Ubuntu\home\mcwiz\Projects\claude-heartbeat.log` |

Log format:
```
YYYY-MM-DD HH:MM:SS | session:X% | weekly:Y% | sonnet:Z% | heartbeat:OK | input/output tokens | $cost
```

Warnings appended when:
- Session usage >= 90%: `WARN:HIGH_USAGE`
- Scraper fails: `usage:ERROR(reason)`
- Heartbeat fails: `heartbeat:ERROR`

---

## Claude-UniversalClaudeMdBackup

Nightly versioned snapshot of the universal CLAUDE.md (`\\wsl.localhost\Ubuntu\home\mcwiz\Projects\CLAUDE.md`) into a canonical copy kept in a private repository. When the canonical copy on that repository's `main` has drifted from the live file, the task opens a PR and **merges it itself** once the checks pass and Cerberus approves (#4226).

### Configuration

| Property | Value |
|----------|-------|
| **Trigger** | Daily at 5:55 AM local (Central) |
| **Wrapper and script** | In a private repository, which also holds the task's registration script. |
| **Canonical destination** | That repository's canonical copy of the universal CLAUDE.md |

### Why 5:55 AM

Five minutes before the 6:00 AM `Claude-DependabotFleet` sweep. Any rule change to the universal CLAUDE.md lands before dependabot starts processing the day's PRs — relevant if a rule change affects PR handling.

### Why the PR merges itself

The operator does not review PRs, and a PR an agent or a scheduled task opens is merged by that agent or task. A snapshot is a record, not a gate. An earlier version of this task left its PRs open for review; one sat unmerged for 20 days, and the record went stale while every run reported success. The task never overwrites a change that only the canonical copy has: it refuses and reports instead.

### What gets committed

- Branch: `backup-universal-claude-md-YYYYMMDD`
- Commit: `chore: nightly backup of universal CLAUDE.md` with `No-Issue: scheduled nightly backup (tracking #1262)` (per pr-sentinel's exemption)
- Worktree-based to avoid disrupting the main working tree

### Output

| Output | Location |
|--------|----------|
| **Python script log (JSONL)** | `\\wsl.localhost\Ubuntu\home\mcwiz\Projects\.universal-claude-md-backup.jsonl` |
| **Wrapper log** | `\\wsl.localhost\Ubuntu\home\mcwiz\Projects\.universal-claude-md-backup-wrapper.log` |

Statuses logged include `no_drift`, `pr_opened`, `mergeable`, `pr_merged`, `merge_timeout`, `merge_failed` and `error`.

### Registration (operator runs)

The task is registered by a script in the same private repository, following this runbook's rules: current user, `-RunLevel Limited`, `-WindowStyle Hidden -NoProfile`, no elevation. Verify silence after registration:

```powershell
Start-ScheduledTask -TaskName 'Claude-UniversalClaudeMdBackup'
# Watch for any window flash. None should appear.
```

---

## Claude-AgyRulesNightly

Every night, for every repository of the owner that is neither a fork nor archived, the task compares `.agents/rules/repo-claude-md.md` on the default branch with what the fleet's agy rules tool generates from that branch's `CLAUDE.md`. For each repository where the file is missing or has drifted, it opens an issue (in the repository's issue home when that is elsewhere), commits the regenerated file through the GitHub API, opens a PR, and merges it once the checks pass. No local checkout is written. (#4226)

| Property | Value |
|----------|-------|
| **Trigger** | Daily at 5:45 AM local (Central), ten minutes before the universal CLAUDE.md backup |
| **Wrapper, script and registration script** | In a private repository |
| **Log (JSONL, one line per repository)** | `\\wsl.localhost\Ubuntu\home\mcwiz\Projects\.agy-rules-nightly.jsonl` |
| **Wrapper log** | `\\wsl.localhost\Ubuntu\home\mcwiz\Projects\.agy-rules-nightly-wrapper.log` |

Statuses logged: `ok`, `landed`, `skipped` (with the reason) and `error`. A failure on one repository is logged and the run continues to the next. Registration follows the same rules as above.

```powershell
Start-ScheduledTask -TaskName 'Claude-AgyRulesNightly'
# Watch for any window flash. None should appear.
```

---

## Verification Commands

### Check Task Status

```powershell
# List both Claude tasks
Get-ScheduledTask | Where-Object {$_.TaskName -like 'Claude-*'} | Format-Table TaskName,State

# Get detailed info for daily audit
Get-ScheduledTask -TaskName 'Claude-DailyAudit' | Get-ScheduledTaskInfo

# Get detailed info for heartbeat
Get-ScheduledTask -TaskName 'Claude-Heartbeat' | Get-ScheduledTaskInfo
```

### Check Task Configuration

```powershell
# View triggers (schedule)
Get-ScheduledTask -TaskName 'Claude-DailyAudit' | Select-Object -ExpandProperty Triggers

# View actions (what runs)
Get-ScheduledTask -TaskName 'Claude-DailyAudit' | Select-Object -ExpandProperty Actions
```

### View Recent Logs

```bash
# Last 20 daily audit entries
tail -20 /home/mcwiz/Projects/claude-daily-audit.log

# Last 20 heartbeat entries
tail -20 /home/mcwiz/Projects/claude-heartbeat.log
```

### Check Current State

```bash
cat /home/mcwiz/Projects/claude-audit-state.json
```

---

## Manual Execution

### Run Daily Audit Immediately

```powershell
# Run the task now (outside normal schedule)
Start-ScheduledTask -TaskName 'Claude-DailyAudit'

# Or run the script directly
powershell -ExecutionPolicy Bypass -File \\wsl.localhost\Ubuntu\home\mcwiz\Projects\claude-daily-audit.ps1
```

### Run Heartbeat Immediately

```powershell
Start-ScheduledTask -TaskName 'Claude-Heartbeat'
```

### Force Audit (Bypass Quota Gate)

Edit the script temporarily or run Claude directly:
```bash
cd /home/mcwiz/Projects/Aletheia
claude -p "Run /audit for this project. Save results to docs/audit-results/$(date +%Y-%m-%d).md"
```

---

## Troubleshooting

### "SKIP | Weekly usage at X%"

**Cause:** Weekly usage exceeded the 75% threshold.

**Solution:** This is expected behavior. The audit will run when usage resets or drops below threshold. To force an audit, run Claude manually (see above).

### "SKIP | Usage scraper failed"

**Cause:** The `claude-usage-scraper.py` tool couldn't retrieve usage data.

**Solution:**
1. Test the scraper manually:
   ```bash
   poetry run --directory /home/mcwiz/Projects/AssemblyZero python /home/mcwiz/Projects/AssemblyZero/tools/claude-usage-scraper.py
   ```
2. Check if Claude desktop app is running (scraper reads from app data)

### "ERROR | Repo path not found"

**Cause:** A project in the rotation list no longer exists at the expected path.

**Solution:** Edit `claude-daily-audit.ps1` to update or remove the repo from the `$repos` array.

### Task Not Running

**Diagnosis:**
```powershell
# Check task state
Get-ScheduledTask -TaskName 'Claude-DailyAudit' | Select-Object State

# Check last run result (0 = success)
Get-ScheduledTask -TaskName 'Claude-DailyAudit' | Get-ScheduledTaskInfo | Select-Object LastTaskResult
```

**Common causes:**
- Task disabled → Enable with `Enable-ScheduledTask -TaskName 'Claude-DailyAudit'`
- Computer asleep at trigger time → Check power settings
- User not logged in → Task may need "Run whether user is logged on or not"

---

## Modifying Tasks

### Change Schedule

```powershell
# Change daily audit to 5:00 AM
$trigger = New-ScheduledTaskTrigger -Daily -At 5:00AM
Set-ScheduledTask -TaskName 'Claude-DailyAudit' -Trigger $trigger
```

### Change Quota Threshold

Edit `\\wsl.localhost\Ubuntu\home\mcwiz\Projects\claude-daily-audit.ps1`:
```powershell
$quotaThreshold = 75  # Change this value
```

### Add/Remove Projects from Rotation

Edit the `$repos` array in `claude-daily-audit.ps1`:
```powershell
$repos = @(
    @{ Name = "Aletheia"; Path = "\\wsl.localhost\Ubuntu\home\mcwiz\Projects\Aletheia" },
    @{ Name = "AssemblyZero"; Path = "\\wsl.localhost\Ubuntu\home\mcwiz\Projects\AssemblyZero" },
    # Add or remove entries here
)
```

### Disable/Enable Tasks

```powershell
# Disable
Disable-ScheduledTask -TaskName 'Claude-DailyAudit'

# Enable
Enable-ScheduledTask -TaskName 'Claude-DailyAudit'
```

---

## Creating the Tasks (Reference)

For setting up on a new machine:

```powershell
# Daily Audit
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument '-WindowStyle Hidden -NoProfile -ExecutionPolicy Bypass -File \\wsl.localhost\Ubuntu\home\mcwiz\Projects\claude-daily-audit.ps1'
$trigger = New-ScheduledTaskTrigger -Daily -At 4:30AM
Register-ScheduledTask -TaskName 'Claude-DailyAudit' -Action $action -Trigger $trigger -Description 'Daily rotating audit of Claude projects'

# Heartbeat
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument '-WindowStyle Hidden -NoProfile -ExecutionPolicy Bypass -File \\wsl.localhost\Ubuntu\home\mcwiz\Projects\claude-heartbeat.ps1'
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Hours 1)
Register-ScheduledTask -TaskName 'Claude-Heartbeat' -Action $action -Trigger $trigger -Description 'Hourly Claude health and usage monitoring'
```

---

## Related Documents

- [0800 - Audit Index](../audits/0800-audit-index.md) - List of all audits
- [0902 - Nightly AssemblyZero Audit](0902-nightly-assemblyzero-audit.md) - Conceptual audit runbook
- [claude-usage-scraper.py](../../tools/claude-usage-scraper.py) - Usage data scraper

---

## Files Reference

| File | Purpose |
|------|---------|
| `\\wsl.localhost\Ubuntu\home\mcwiz\Projects\claude-daily-audit.ps1` | Daily audit script |
| `\\wsl.localhost\Ubuntu\home\mcwiz\Projects\claude-heartbeat.ps1` | Heartbeat script |
| `\\wsl.localhost\Ubuntu\home\mcwiz\Projects\claude-daily-audit.log` | Daily audit log |
| `\\wsl.localhost\Ubuntu\home\mcwiz\Projects\claude-heartbeat.log` | Heartbeat log |
| `\\wsl.localhost\Ubuntu\home\mcwiz\Projects\claude-audit-state.json` | Rotation state |

---

## Revision History

| Version | Date | Changes |
|---------|------|---------|
| 1.0 | 2026-01-17 | Initial version documenting existing scheduled tasks |
| 1.1 | 2026-05-10 | (#1099) Added Hard Rules section — no-admin requirement, mandatory `-WindowStyle Hidden -NoProfile`, subprocess-silence verification, current-user principal for credit attribution. Added Claude-Capture + Claude-DependabotFleet to the overview. |
| 1.2 | 2026-09-26 | (#4228) Hard Rules 5 and 6: runbook 0918's elevation claim is wrong, and the Defender flag on inline `WindowStyle Hidden` PowerShell. Both moved here from the universal instruction file, which now points at this runbook. |
