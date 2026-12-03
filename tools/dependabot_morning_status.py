#!/usr/bin/env python3
"""Morning status: what happened in last night's dependabot fleet run?

Four checks in one place:

1. Scheduled-task log: did the wrapper actually run and complete?
2. Open dependabot PRs across the fleet: count and titles.
3. Review-credit count: total unique PRs reviewed by the user
   (the GitHub "Code Review" profile-stat metric).
4. Dependabot PRs closed today: merged or otherwise.

Stdlib only -- no third-party imports. Runs from anywhere; uses the
local `gh` CLI for GitHub queries and reads the fixed log file path
written by the scheduled-run wrapper (in the fleet's private
orchestration repo since #2156).

Usage:
    poetry run python tools/dependabot_morning_status.py
    poetry run python tools/dependabot_morning_status.py --date 2026-05-13
"""

from __future__ import annotations

import argparse
import datetime
import json
import subprocess
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from assemblyzero.core import alert

GITHUB_USER = "martymcenroe"
LOG_FILE = Path(__file__).resolve().parents[2] / "dependabot-fleet.log"  # #3536: derived from the checkout, never spelled
LOG_TAIL_LINES = 10
TITLE_TRUNC = 80


def _gh(*args: str) -> subprocess.CompletedProcess:
    """Run a gh CLI invocation; UTF-8 decoded, error-tolerant."""
    return subprocess.run(
        ["gh", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _section(title: str) -> None:
    print()
    print("=" * 60)
    print(title)
    print("=" * 60)


def check_log_tail() -> bool:
    _section("1. SCHEDULED-TASK LOG")
    if not LOG_FILE.exists():
        msg = f"log file not found: {LOG_FILE}"
        print(f"  {msg}")
        print("  -> the Windows scheduled task may never have fired")
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what="inspect dependabot nightly scheduled-task log",
            where="tools/dependabot_morning_status.py check_log_tail",
            cause=msg,
            consequence="nightly run status could not be verified; exiting non-zero",
        )
        return False

    text = LOG_FILE.read_text(encoding="utf-8", errors="replace")
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        msg = f"log file is empty: {LOG_FILE}"
        print(f"  {msg}")
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what="inspect dependabot nightly scheduled-task log",
            where="tools/dependabot_morning_status.py check_log_tail",
            cause=msg,
            consequence="nightly run status could not be verified; exiting non-zero",
        )
        return False

    for line in lines[-LOG_TAIL_LINES:]:
        print(f"  {line}")

    print()
    last = lines[-1].strip()
    if "| OK |" in last:
        print("  Verdict: task completed cleanly")
        return True
    if "| EXIT " in last:
        msg = f"task exited non-zero -- {last}"
        print(f"  Verdict: {msg}")
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what="verify dependabot nightly scheduled-task completion",
            where="tools/dependabot_morning_status.py check_log_tail",
            cause=msg,
            consequence="nightly dependabot run failed; exiting non-zero",
        )
        return False
    if "| ERROR |" in last:
        msg = f"wrapper-level error -- {last}"
        print(f"  Verdict: {msg}")
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what="verify dependabot nightly scheduled-task completion",
            where="tools/dependabot_morning_status.py check_log_tail",
            cause=msg,
            consequence="nightly dependabot wrapper errored; exiting non-zero",
        )
        return False
    if "| START |" in last:
        print("  Verdict: task started but never logged a completion line "
              "(still running, or crashed silently)")
        return True
    print(f"  Verdict: log ends on an unexpected line -- {last}")
    return True


def check_open_prs() -> bool:
    _section("2. OPEN DEPENDABOT PRs")
    result = _gh(
        "search", "prs",
        "--author", "app/dependabot",
        "--state", "open",
        "--owner", GITHUB_USER,
        "--limit", "100",
        "--json", "repository,number,title",
    )
    if result.returncode != 0:
        msg = f"gh search failed: {result.stderr.strip()}"
        print(f"  {msg}")
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what="query open dependabot PRs via gh search",
            where="tools/dependabot_morning_status.py check_open_prs",
            cause=msg,
            consequence="open dependabot PR section failed; exiting non-zero",
        )
        return False
    if not (result.stdout or "").strip():
        cause = "gh search prs (open) returned empty stdout"
        print(f"ERROR: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="parse open dependabot PRs from gh search",
            where="tools/dependabot_morning_status.py check_open_prs",
            cause=cause,
            consequence="refusing to report empty stdout as zero open PRs",
        )
        raise RuntimeError(cause)
    prs = json.loads(result.stdout)
    print(f"  count: {len(prs)}")
    for pr in prs:
        repo = pr["repository"]["name"]
        num = pr["number"]
        title = pr["title"]
        if len(title) > TITLE_TRUNC:
            title = title[: TITLE_TRUNC - 1] + "..."
        print(f"  - {repo}#{num}: {title}")
    return True


def check_review_count() -> bool:
    _section("3. CODE-REVIEW COUNT")
    result = _gh(
        "api",
        f"search/issues?q=reviewed-by:{GITHUB_USER}+type:pr",
        "--jq", ".total_count",
    )
    if result.returncode != 0:
        msg = f"gh api failed: {result.stderr.strip()}"
        print(f"  {msg}")
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what="query code-review count via gh api",
            where="tools/dependabot_morning_status.py check_review_count",
            cause=msg,
            consequence="code-review count section failed; exiting non-zero",
        )
        return False
    count = (result.stdout or "").strip()
    if not count:
        cause = "gh api review-count query returned empty stdout"
        print(f"ERROR: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="parse code-review count from gh api",
            where="tools/dependabot_morning_status.py check_review_count",
            cause=cause,
            consequence="refusing to print placeholder '?' for missing review count",
        )
        raise RuntimeError(cause)
    print(f"  unique PRs reviewed (all-time): {count}")
    return True


def check_closed_today(date_str: str) -> bool:
    _section(f"4. DEPENDABOT PRs CLOSED ON {date_str}")
    result = _gh(
        "search", "prs",
        "--author", "app/dependabot",
        "--owner", GITHUB_USER,
        "--closed", f"{date_str}..{date_str}",
        "--limit", "100",
        "--json", "repository,number,title,state",
    )
    if result.returncode != 0:
        msg = f"gh search failed: {result.stderr.strip()}"
        print(f"  {msg}")
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"query dependabot PRs closed on {date_str}",
            where="tools/dependabot_morning_status.py check_closed_today",
            cause=msg,
            consequence="closed dependabot PR section failed; exiting non-zero",
        )
        return False
    if not (result.stdout or "").strip():
        cause = f"gh search prs (closed {date_str}) returned empty stdout"
        print(f"ERROR: {cause}", file=sys.stderr)
        alert.alert_operator(
            what=f"parse dependabot PRs closed on {date_str}",
            where="tools/dependabot_morning_status.py check_closed_today",
            cause=cause,
            consequence="refusing to treat empty stdout as zero closed PRs",
        )
        raise RuntimeError(cause)
    prs = json.loads(result.stdout)
    if not prs:
        print(f"  no dependabot PRs closed on {date_str}")
        return True

    merged = [pr for pr in prs if pr["state"].upper() == "MERGED"]
    closed = [pr for pr in prs if pr["state"].upper() != "MERGED"]

    if merged:
        print(f"  MERGED: {len(merged)}")
        for pr in merged:
            title = pr["title"]
            if len(title) > TITLE_TRUNC:
                title = title[: TITLE_TRUNC - 1] + "..."
            print(f"    - {pr['repository']['name']}#{pr['number']}: {title}")
    if closed:
        print(f"  CLOSED (not merged): {len(closed)}")
        for pr in closed:
            title = pr["title"]
            if len(title) > TITLE_TRUNC:
                title = title[: TITLE_TRUNC - 1] + "..."
            print(f"    - {pr['repository']['name']}#{pr['number']}: {title}")
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__.strip().split("\n")[0],
    )
    parser.add_argument(
        "--date",
        default=datetime.date.today().isoformat(),
        help="Date to check for closed PRs (default: today, format YYYY-MM-DD)",
    )
    args = parser.parse_args(argv)

    failed_sections: list[str] = []
    if not check_log_tail():
        failed_sections.append("scheduled-task log")
    if not check_open_prs():
        failed_sections.append("open dependabot PRs")
    if not check_review_count():
        failed_sections.append("code-review count")
    if not check_closed_today(args.date):
        failed_sections.append("closed dependabot PRs")

    if failed_sections:
        msg = f"morning status failed in section(s): {', '.join(failed_sections)}"
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what="complete dependabot morning status report",
            where="tools/dependabot_morning_status.py main",
            cause=msg,
            consequence="one or more status sections failed; exiting 1",
        )
        return 1

    return 0


def _cli_entry(argv: list[str] | None = None) -> int:
    """Entry-point wrapper that alerts the operator on unhandled exceptions."""
    try:
        return main(argv)
    except Exception as exc:  # noqa: BLE001
        print(
            f"ERROR: Unhandled exception in dependabot_morning_status: "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        alert.alert_operator(
            what="run dependabot_morning_status CLI",
            where="tools/dependabot_morning_status.py _cli_entry",
            cause=f"{type(exc).__name__}: {exc}",
            consequence="morning status aborted with exit code 1",
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(_cli_entry())
