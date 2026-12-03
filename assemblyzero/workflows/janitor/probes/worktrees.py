"""Stale and detached git worktree detection probe.

Issue #94: Lu-Tze: The Janitor
"""

from __future__ import annotations

import logging
import sys
from datetime import UTC, datetime

from assemblyzero.utils.git import parse_branch_names
from assemblyzero.utils.shell import run_command
from assemblyzero.workflows.janitor.state import Finding, ProbeResult

logger = logging.getLogger(__name__)

# Worktrees with no commits in this many days AND branch merged are considered stale
STALE_DAYS_THRESHOLD = 14


def probe_worktrees(repo_root: str) -> ProbeResult:
    """Detect stale and detached git worktrees.

    A worktree is considered stale if:
    - No commits on its branch in 14+ days AND branch is merged to main, OR
    - The branch has been deleted (detached HEAD with no branch)
    """
    worktrees = list_worktrees(repo_root)
    findings: list[Finding] = []

    for wt in worktrees:
        # Skip bare worktrees
        if wt.get("bare"):
            continue

        branch = wt.get("branch")
        wt_path = wt["path"]

        # Skip main worktree (the repo root itself)
        if branch and branch.endswith("/main"):
            continue

        if wt.get("detached"):
            # Detached HEAD — branch deleted
            findings.append(
                Finding(
                    probe="worktrees",
                    category="stale_worktree",
                    message=f"Detached worktree at {wt_path}: branch deleted",
                    severity="warning",
                    fixable=True,
                    file_path=wt_path,
                    line_number=None,
                    fix_data={"worktree_path": wt_path, "branch": None},
                )
            )
            continue

        if not branch:
            continue

        # Extract short branch name from refs/heads/...
        short_branch = branch.replace("refs/heads/", "")

        last_commit = get_branch_last_commit_date(repo_root, short_branch)

        now = datetime.now(UTC)
        age_days = (now - last_commit).days

        if age_days >= STALE_DAYS_THRESHOLD and is_branch_merged(
            repo_root, short_branch
        ):
            findings.append(
                Finding(
                    probe="worktrees",
                    category="stale_worktree",
                    message=(
                        f"Stale worktree at {wt_path}: branch {short_branch} "
                        f"merged to main, last commit {age_days} days ago"
                    ),
                    severity="warning",
                    fixable=True,
                    file_path=wt_path,
                    line_number=None,
                    fix_data={
                        "worktree_path": wt_path,
                        "branch": short_branch,
                    },
                )
            )

    if findings:
        return ProbeResult(probe="worktrees", status="findings", findings=findings)
    return ProbeResult(probe="worktrees", status="ok")


def list_worktrees(repo_root: str) -> list[dict]:
    """Parse output of `git worktree list --porcelain`.

    Returns list of dicts with keys: path, HEAD, branch, bare, detached.
    """
    result = run_command(
        ["git", "worktree", "list", "--porcelain"],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        stderr = (result.stderr or "").strip()
        cause = (
            f"git worktree list --porcelain failed in {repo_root} "
            f"(rc={result.returncode}): {stderr or 'no stderr'}"
        )
        logger.error("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        raise RuntimeError(cause)

    worktrees: list[dict] = []
    current: dict = {}

    for line in result.stdout.splitlines():
        line = line.strip()
        if not line:
            if current:
                current.setdefault("bare", False)
                current.setdefault("detached", False)
                worktrees.append(current)
                current = {}
            continue

        if line.startswith("worktree "):
            current["path"] = line[len("worktree "):]
        elif line.startswith("HEAD "):
            current["HEAD"] = line[len("HEAD "):]
        elif line.startswith("branch "):
            current["branch"] = line[len("branch "):]
        elif line == "bare":
            current["bare"] = True
        elif line == "detached":
            current["detached"] = True

    # Don't forget the last entry
    if current:
        current.setdefault("bare", False)
        current.setdefault("detached", False)
        worktrees.append(current)

    return worktrees


def get_branch_last_commit_date(
    repo_root: str, branch: str
) -> datetime:
    """Get the date of the most recent commit on a branch.

    Raises RuntimeError on git log failure and ValueError if the commit date
    is empty or invalid ISO 8601.
    """
    result = run_command(
        ["git", "log", "-1", "--format=%aI", branch],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        stderr = (result.stderr or "").strip()
        cause = (
            f"git log failed for branch {branch!r} in {repo_root} "
            f"(rc={result.returncode}): {stderr or 'no stderr'}"
        )
        logger.error("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        raise RuntimeError(cause)

    date_str = result.stdout.strip()
    if not date_str:
        cause = f"git log returned empty commit date for branch {branch!r} in {repo_root}"
        logger.error("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        raise ValueError(cause)

    try:
        return datetime.fromisoformat(date_str)
    except ValueError as exc:
        cause = f"Invalid ISO 8601 commit date {date_str!r} for branch {branch!r}"
        logger.exception("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        raise ValueError(cause) from exc


def is_branch_merged(
    repo_root: str, branch: str, target: str = "main"
) -> bool:
    """Check if branch has been merged into target branch."""
    # `--format` emits bare refnames (#1937). This function's `branch in
    # merged_branches` is an EXACT-name comparison, so the old
    # `lstrip("* ")` — which strips `*` and spaces but not the `+` git puts
    # on a worktree-checked-out branch — made any such branch read as
    # unmerged. That is a silent wrong answer, not a cosmetic one.
    result = run_command(
        ["git", "branch", "--merged", target, "--format=%(refname:short)"],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        stderr = (result.stderr or "").strip()
        cause = (
            f"git branch --merged {target!r} failed in {repo_root} "
            f"(rc={result.returncode}): {stderr or 'no stderr'}"
        )
        logger.error("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        raise RuntimeError(cause)

    return branch in parse_branch_names(result.stdout)
