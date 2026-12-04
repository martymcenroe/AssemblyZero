"""Auto-fix implementations for broken links and stale worktrees.

Issue #94: Lu-Tze: The Janitor
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from collections import defaultdict

from assemblyzero.core.alert import alert_operator
from assemblyzero.utils.shell import run_command
from assemblyzero.workflows.janitor.state import Finding, FixAction

logger = logging.getLogger(__name__)

# Deterministic commit message templates — no LLM usage
COMMIT_TEMPLATES: dict[str, str] = {
    "broken_link": "chore: fix {count} broken markdown link(s) (ref #94)",
    "stale_worktree": "chore: prune {count} stale worktree(s) (ref #94)",
}


def fix_broken_links(
    findings: list[Finding], repo_root: str, dry_run: bool
) -> list[FixAction]:
    """Fix broken markdown links by updating references.

    Groups fixes by source file. In dry-run mode, reads files but
    does not write changes.
    """
    actions: list[FixAction] = []

    # Group findings by file
    by_file: dict[str, list[Finding]] = defaultdict(list)
    for f in findings:
        if (
            f.file_path
            and f.fix_data
            and "old_link" in f.fix_data
            and "new_link" in f.fix_data
        ):
            by_file[f.file_path].append(f)

    files_modified: list[str] = []

    for rel_path, file_findings in by_file.items():
        abs_path = os.path.join(repo_root, rel_path)
        try:
            with open(abs_path, encoding="utf-8") as fh:
                content = fh.read()
        except OSError as exc:
            logger.exception("Failed to read %s while fixing broken links", abs_path)
            print(f"ERROR: Failed to read {abs_path}: {exc}", file=sys.stderr)
            alert_operator(
                what="read markdown file to fix broken links",
                where="assemblyzero/workflows/janitor/fixers.py fix_broken_links",
                cause=f"OSError reading {abs_path}: {exc}",
                consequence="broken link auto-fix aborted",
            )
            raise

        original_content = content
        for finding in file_findings:
            old_link = finding.fix_data["old_link"]  # type: ignore[index]
            new_link = finding.fix_data["new_link"]  # type: ignore[index]
            content = content.replace(f"]({old_link})", f"]({new_link})")

        if content != original_content:
            if not dry_run:
                with open(abs_path, "w", encoding="utf-8") as fh:
                    fh.write(content)
            files_modified.append(rel_path)

            for finding in file_findings:
                old_link = finding.fix_data["old_link"]  # type: ignore[index]
                new_link = finding.fix_data["new_link"]  # type: ignore[index]
                actions.append(
                    FixAction(
                        category="broken_link",
                        description=f"Fixed broken link in {rel_path}: {old_link} \u2192 {new_link}",
                        files_modified=[rel_path],
                        commit_message=generate_commit_message(
                            "broken_link", len(file_findings), [rel_path]
                        ),
                        applied=not dry_run,
                    )
                )

    return actions


def fix_stale_worktrees(
    findings: list[Finding], repo_root: str, dry_run: bool
) -> list[FixAction]:
    """Prune stale git worktrees.

    Runs `git worktree remove <path>` for each stale worktree.
    In dry-run mode, returns actions without executing.
    """
    actions: list[FixAction] = []

    for finding in findings:
        if not finding.fix_data or "worktree_path" not in finding.fix_data:
            continue

        wt_path = finding.fix_data["worktree_path"]
        branch = finding.fix_data.get("branch", "unknown")

        if not dry_run:
            result = run_command(
                ["git", "worktree", "remove", wt_path],
                cwd=repo_root,
                capture_output=True,
                text=True,
            )
            if result.returncode != 0:
                stderr = (result.stderr or "").strip()
                cause = (
                    f"git worktree remove {wt_path} failed "
                    f"(rc={result.returncode}): {stderr or 'no stderr'}"
                )
                logger.error("%s", cause)
                print(f"ERROR: {cause}", file=sys.stderr)
                alert_operator(
                    what="remove stale git worktree",
                    where="assemblyzero/workflows/janitor/fixers.py fix_stale_worktrees",
                    cause=cause,
                    consequence="stale worktree auto-fix aborted",
                )
                raise RuntimeError(cause)

        actions.append(
            FixAction(
                category="stale_worktree",
                description=(
                    f"{'Pruned' if not dry_run else 'Would prune'} stale worktree "
                    f"at {wt_path} (branch: {branch})"
                ),
                files_modified=[],
                commit_message=generate_commit_message(
                    "stale_worktree", 1, [wt_path]
                ),
                applied=not dry_run,
            )
        )

    return actions


def create_fix_commit(
    repo_root: str, category: str, files: list[str], message: str
) -> None:
    """Stage modified files and create a git commit.

    Uses `git add` for specific files and `git commit -m`.
    Does nothing if no files are provided (idempotent).
    """
    if not files:
        return

    try:
        run_command(["git", "add"] + files, cwd=repo_root, check=True)
    except (subprocess.CalledProcessError, OSError) as exc:
        cause = f"git add failed in {repo_root} for {files}: {exc}"
        logger.exception("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what="stage janitor auto-fix files with git add",
            where="assemblyzero/workflows/janitor/fixers.py create_fix_commit",
            cause=cause,
            consequence="janitor fix commit aborted",
        )
        raise

    result = run_command(
        ["git", "commit", "-m", message],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    # Tolerate "nothing to commit" as a legitimate idempotent state
    if result.returncode != 0 and "nothing to commit" not in result.stdout:
        detail = (result.stderr or result.stdout or "").strip()
        cause = (
            f"git commit failed in {repo_root} for category={category} "
            f"(rc={result.returncode}): {detail or 'no output'}"
        )
        logger.error("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what="commit janitor auto-fix changes",
            where="assemblyzero/workflows/janitor/fixers.py create_fix_commit",
            cause=cause,
            consequence="janitor fix commit aborted",
        )
        result.check_returncode()


def generate_commit_message(
    category: str, count: int, details: list[str]
) -> str:
    """Generate a deterministic commit message from templates.

    No LLM usage — pure string formatting.
    """
    template = COMMIT_TEMPLATES.get(
        category, "chore: janitor fix {count} {category} issue(s) (ref #94)"
    )
    return template.format(count=count, category=category)


def create_fix_pr(
    repo_root: str,
    branch_name: str,
    commit_message: str,
    files: list[str] | tuple[str, ...] = (),
) -> str:
    """Create a PR carrying the fixed files.

    Creates a new branch, commits `files` on it with `commit_message`, pushes,
    and uses `gh pr create`. The commit is what puts the fixes in the pull
    request (#4935); with no files the branch carries no change.
    Raises loudly and alerts operator if any step fails.
    """
    try:
        run_command(
            ["git", "checkout", "-b", branch_name],
            cwd=repo_root,
            check=True,
            capture_output=True,
            text=True,
        )
        if files:
            run_command(
                ["git", "add", "--", *files],
                cwd=repo_root,
                check=True,
                capture_output=True,
                text=True,
            )
            run_command(
                ["git", "commit", "-m", commit_message],
                cwd=repo_root,
                check=True,
                capture_output=True,
                text=True,
            )
        run_command(
            ["git", "push", "-u", "origin", branch_name],
            cwd=repo_root,
            check=True,
            capture_output=True,
            text=True,
        )
        result = run_command(
            [
                "gh",
                "pr",
                "create",
                "--title",
                commit_message,
                "--body",
                "Automated janitor fixes. See commit history for details.",
                "--label",
                "maintenance",
            ],
            cwd=repo_root,
            capture_output=True,
            text=True,
        )
    except Exception as exc:
        cause = f"Failed to create janitor fix PR for branch {branch_name}: {exc}"
        logger.exception("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what="create janitor auto-fix PR",
            where="assemblyzero/workflows/janitor/fixers.py create_fix_pr",
            cause=cause,
            consequence="janitor auto-fix PR not created",
        )
        raise

    if result.returncode != 0:
        stderr = (result.stderr or "").strip()
        cause = (
            f"gh pr create failed for branch {branch_name} "
            f"(rc={result.returncode}): {stderr or 'no stderr'}"
        )
        logger.error("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what="create janitor auto-fix PR via gh pr create",
            where="assemblyzero/workflows/janitor/fixers.py create_fix_pr",
            cause=cause,
            consequence="janitor auto-fix PR not created",
        )
        raise RuntimeError(cause)

    pr_url = (result.stdout or "").strip()
    if not pr_url:
        cause = f"gh pr create succeeded but returned empty PR URL for branch {branch_name}"
        logger.error("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what="verify janitor auto-fix PR URL",
            where="assemblyzero/workflows/janitor/fixers.py create_fix_pr",
            cause=cause,
            consequence="janitor auto-fix PR URL unavailable",
        )
        raise RuntimeError(cause)

    return pr_url
