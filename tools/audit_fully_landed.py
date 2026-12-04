#!/usr/bin/env python3
"""Fully Landed Audit Report across sibling Projects checkouts (#4655)."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from assemblyzero.core import alert
from assemblyzero.core.projects_root import projects_roots, repositories


def run_cmd(cmd: list[str], cwd: str | Path) -> str:
    """Run a git/gh command and return stdout; raise RuntimeError on timeout or non-zero exit."""
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        result = subprocess.run(
            cmd,
            cwd=cwd,
            env=env,
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"command timed out in {cwd}: {' '.join(cmd)}") from exc
    except OSError as exc:
        raise RuntimeError(f"command failed to start in {cwd}: {' '.join(cmd)}: {exc}") from exc
    if result.returncode != 0:
        raise RuntimeError(
            f"command failed in {cwd} (exit {result.returncode}): "
            f"{' '.join(cmd)}: {result.stderr.strip()}"
        )
    return result.stdout.strip()


def audit_repo(repo_path: Path, *, throttle_s: float = 2.0) -> dict:
    """Audit one repository checkout; raises on any git/gh/JSON failure (#4655)."""
    if throttle_s > 0:
        time.sleep(throttle_s)

    # 1. Working Directory Clean
    status_out = run_cmd(["git", "status", "--porcelain"], repo_path)
    clean = len(status_out) == 0

    # 2. No Dangling Worktrees
    wt_out = run_cmd(["git", "worktree", "list"], repo_path)
    wt_lines = [line for line in wt_out.split("\n") if line.strip()]
    dangling_wts = len(wt_lines) > 1

    # 3. No Local Stashes
    stash_out = run_cmd(["git", "stash", "list"], repo_path)
    stashes = [line for line in stash_out.split("\n") if line.strip()]
    has_stashes = len(stashes) > 0

    if throttle_s > 0:
        time.sleep(throttle_s)

    # 4. No Open Pull Requests
    pr_out = run_cmd(["gh", "pr", "list", "--json", "number"], repo_path)
    try:
        prs = json.loads(pr_out or "[]")
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"gh pr list output in {repo_path} is not valid JSON: {exc}"
        ) from exc
    if not isinstance(prs, list):
        raise TypeError(
            f"gh pr list output in {repo_path} is not a JSON list: {type(prs).__name__}"
        )
    open_prs = len(prs)

    if throttle_s > 0:
        time.sleep(throttle_s)

    # 5. Main Branch Synced
    run_cmd(["git", "fetch", "origin"], repo_path)
    branch_out = run_cmd(["git", "branch", "--show-current"], repo_path)
    if branch_out == "main":
        sync_out = run_cmd(["git", "status", "-sb"], repo_path)
        synced = "behind" not in sync_out and "ahead" not in sync_out
    else:
        sync_out = run_cmd(["git", "rev-list", "--left-right", "--count", "main...origin/main"], repo_path)
        parts = sync_out.split()
        if len(parts) != 2:
            raise RuntimeError(
                f"unexpected git rev-list output in {repo_path}: {sync_out!r}"
            )
        synced = parts == ["0", "0"]

    is_fully_landed = clean and not dangling_wts and not has_stashes and open_prs == 0 and synced
    return {
        "repo": repo_path.name,
        "clean": clean,
        "dirty_count": len(status_out.splitlines()),
        "dangling_wts": dangling_wts,
        "wt_count": len(wt_lines),
        "has_stashes": has_stashes,
        "stash_count": len(stashes),
        "open_prs": open_prs,
        "synced": synced,
        "is_fully_landed": is_fully_landed,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Audit Projects checkouts for fully landed state.")
    parser.add_argument(
        "--root",
        type=Path,
        action="append",
        default=None,
        help="Projects root to scan (repeatable; default from projects_roots())",
    )
    parser.add_argument("--no-throttle", action="store_true")
    args = parser.parse_args(argv)

    try:
        roots = [r.resolve() for r in args.root] if args.root else projects_roots()
        found, twice = repositories(roots)

        roots_label = ", ".join(f"`{r}`" for r in roots)
        print(f"# Fully Landed Audit Report\n\nGenerated for {roots_label}.\n")

        worktrees: list[str] = []
        unknown: list[str] = []
        for root in roots:
            for path in sorted(root.iterdir()):
                if not path.is_dir():
                    continue
                if (path / ".git").is_file():
                    worktrees.append(str(path) if len(roots) > 1 else path.name)
                elif not (path / ".git").is_dir():
                    unknown.append(str(path) if len(roots) > 1 else path.name)

        if twice:
            print(
                "ERROR: duplicate repository name(s) under multiple Projects roots (not judged):",
                file=sys.stderr,
            )
            for name, dup_roots in sorted(twice.items()):
                copies = ", ".join(str(r / name) for r in dup_roots)
                print(f"  {name}: {copies}", file=sys.stderr)

        print("## Executive Summary")
        print(f"- Total Main Repositories: {len(found)}")
        if twice:
            print(f"- Duplicate Repository Names (Not Judged): {len(twice)}")
        print(f"- Orphaned / Active Worktree Directories: {len(worktrees)}")
        print(f"- Unknown / Non-Git Directories: {len(unknown)}")
        print("\n---\n")
        print("## Repository Audit\n")

        throttle_s = 0.0 if args.no_throttle else 2.0
        for repo_path in found:
            print(f"### {repo_path.name}")
            row = audit_repo(repo_path, throttle_s=throttle_s)
            status_str = "✅ **FULLY LANDED**" if row["is_fully_landed"] else "❌ **ACTION REQUIRED**"
            print(status_str)
            print("- [x] Directory Clean" if row["clean"] else f"- [ ] Directory Clean (`{row['dirty_count']}` files modified/untracked)")
            print("- [x] No Dangling Worktrees" if not row["dangling_wts"] else f"- [ ] No Dangling Worktrees (`{row['wt_count']}` total worktrees found)")
            print("- [x] No Local Stashes" if not row["has_stashes"] else f"- [ ] No Local Stashes (`{row['stash_count']}` stashes found)")
            print("- [x] No Open Pull Requests" if row["open_prs"] == 0 else f"- [ ] No Open Pull Requests (`{row['open_prs']}` open PRs)")
            print("- [x] Main Branch Synced" if row["synced"] else "- [ ] Main Branch Synced (Ahead/Behind origin/main)")
            print()

        print("## Worktree Directory Audit")
        if not worktrees:
            print("No orphaned or active worktree directories found.")
        else:
            for wt in worktrees:
                print(f"- `{wt}`")
        return 1 if twice else 0
    except Exception as exc:  # noqa: BLE001
        cause = f"{type(exc).__name__}: {exc}"
        print(f"ERROR: fully-landed audit failed: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="fully-landed audit failed",
            where="tools/audit_fully_landed.py:main",
            cause=cause,
            consequence="audit aborted with exit 1",
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
