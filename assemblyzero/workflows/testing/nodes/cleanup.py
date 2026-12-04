"""N9 Cleanup Node for TDD Testing Workflow.

Issue #180: N9 Cleanup Node - Worktree Removal, Lineage Archival, and Learning Summary

Orchestrates three cleanup tasks:
1. Check PR merge status and remove worktree if merged
2. Generate learning summary in active lineage directory
3. Archive lineage from active/ to done/ ONLY if PR is merged

#3585 / #4308 (ADR 0236): every failure here writes an ERROR line to stderr
and returns ``{"error_message": ...}`` so the conditional edge routes to HALT,
which saves the halt state, recovery plan, and operator alert naming the cause.
"""

from __future__ import annotations

import logging
import subprocess
import sys
from pathlib import Path
from typing import Any

from assemblyzero.workflows.testing.nodes.cleanup_helpers import (
    LineageReadError,
    archive_lineage,
    build_learning_summary,
    check_pr_merged,
    delete_local_branch,
    get_worktree_branch,
    remove_worktree,
    render_learning_summary,
    write_learning_summary,
)

logger = logging.getLogger(__name__)


class CleanupError(RuntimeError):
    """Error type for N9 cleanup failures (retained for callers/imports)."""


def _loud(message: str) -> str:
    """Say the failure at ERROR on stderr and in the log; return the message."""
    logger.error("[N9] %s", message)
    print(f"ERROR [N9] {message}", file=sys.stderr, flush=True)
    return message


def _posix_path_str(path: Path) -> str:
    """Convert a Path to a forward-slash string for cross-platform consistency."""
    return path.as_posix()


def stop_after_document(state: dict[str, Any]) -> dict[str, str]:
    """The halt after N8 when no issue_number is present, or {} (#4308)."""
    issue_number = state.get("issue_number")
    if issue_number:
        return {}
    return {
        "error_message": (
            f"N8 finished with no issue_number in the state ({issue_number!r}), so "
            f"N9 cannot clean up the run's worktree or lineage"
        )
    }


def route_after_document(state: dict[str, Any]) -> str:
    """Conditional routing from N8 to N8.5/N9 or HALT (#4308).

    Returns "HALT" when error_message is set or issue_number is absent;
    otherwise returns "N9_cleanup".
    """
    if state.get("error_message"):
        return "HALT"
    halt = stop_after_document(state)
    if halt:
        logger.error("[N8] %s", halt["error_message"])
        print(f"ERROR [N8] {halt['error_message']}", file=sys.stderr, flush=True)
        return "HALT"
    issue_number = state.get("issue_number")
    logger.info("[N9] Routing to N9_cleanup (issue_number=%s)", issue_number)
    return "N9_cleanup"


def route_after_cleanup(state: dict[str, Any]) -> str:
    """Conditional routing from N9: HALT when error_message is set, else end (#4308)."""
    if state.get("error_message"):
        return "HALT"
    return "end"


def cleanup(state: dict[str, Any]) -> dict[str, Any]:
    """N9: Post-implementation cleanup node.

    Orchestrates three cleanup tasks:
    1. Check PR merge status and remove worktree if merged
    2. Generate learning summary in active lineage directory
    3. Archive lineage from active/ to done/ ONLY if PR is merged

    If PR is not merged, the learning summary is written into active/
    so developers can inspect it during iteration.

    Returns updated state fields: pr_merged, learning_summary_path,
    cleanup_skipped_reason (why the worktree was left: no PR, or a PR not
    yet merged). On any failure, logs ERROR to stderr and returns
    ``{"error_message": ...}`` so the graph routes to HALT (#4308).
    """
    logger.info("[N9] Starting cleanup node")

    # Extract state. #3585 (ledger 0908 lines 72 and 81): refuse when any
    # declared key N9 needs is absent, returning error_message for HALT (#4308).
    for key in (
        "repo_root",
        "issue_number",
        "coverage_achieved",
        "coverage_target",
        "workflow_status",
    ):
        value = state.get(key)
        if value is None or value == "":
            return {
                "error_message": _loud(
                    f"the state has no {key}, which N9 needs for the learning summary"
                )
            }

    pr_url = state.get("pr_url", "")
    worktree_path = state.get("worktree_path", "")
    repo_root = Path(state["repo_root"])
    issue_number = state["issue_number"]
    final_coverage = state["coverage_achieved"]
    target_coverage = state["coverage_target"]
    workflow_status = state["workflow_status"]
    outcome = "SUCCESS" if workflow_status == "completed" else "FAILURE"

    # Initialize return fields
    pr_merged = False
    learning_summary_path = ""
    cleanup_skipped_reason = ""

    # === 1. WORKTREE CLEANUP ===
    if pr_url:
        try:
            pr_merged = check_pr_merged(pr_url)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, ValueError) as exc:
            return {
                "error_message": _loud(
                    f"the merge check of {pr_url} failed, so the worktree's fate is "
                    f"unknown: {type(exc).__name__}: {exc}"
                )
            }
        logger.info("[N9] PR merge status: %s", "MERGED" if pr_merged else "NOT MERGED")

        if pr_merged and worktree_path:
            try:
                branch = get_worktree_branch(repo_root, worktree_path)
                remove_worktree(repo_root, worktree_path)
                if branch:
                    delete_local_branch(repo_root, branch)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
                stderr = getattr(exc, "stderr", "") or ""
                return {
                    "error_message": _loud(
                        f"the worktree {worktree_path} or its branch could not be "
                        f"removed after {pr_url} merged: {type(exc).__name__}: {exc} "
                        f"{stderr.strip()}".rstrip()
                    )
                }
            logger.info("[N9] Worktree and branch cleaned up")
        elif not pr_merged:
            cleanup_skipped_reason = "PR not yet merged"
            logger.info("[N9] Skipping worktree removal — PR not merged")
        else:
            logger.info("[N9] PR merged but no worktree_path in state")
    else:
        cleanup_skipped_reason = "No PR URL in state"
        logger.info("[N9] No PR URL — skipping worktree cleanup")

    # === 2. LEARNING SUMMARY (generated where the lineage is) ===
    active_dir = (
        repo_root / "docs" / "lineage" / "active" / f"{issue_number}-testing"
    )
    # #4526: N7 has normally moved the lineage to done/ already, and the state
    # names where. Only a lineage still in active/ is left for step 3.
    lineage_dir = (
        active_dir if active_dir.exists()
        else Path(state.get("audit_dir") or active_dir)
    )

    if lineage_dir.exists():
        try:
            summary_data = build_learning_summary(
                lineage_dir, issue_number, outcome, final_coverage, target_coverage
            )
            markdown = render_learning_summary(summary_data)
            write_learning_summary(lineage_dir, markdown)
        except (OSError, LineageReadError) as exc:
            return {
                "error_message": _loud(
                    f"the learning summary in {lineage_dir} could not be built or "
                    f"written: {type(exc).__name__}: {exc}"
                )
            }
        logger.info("[N9] Learning summary written to %s", lineage_dir)
    else:
        logger.info("[N9] No lineage directory found — skipping summary generation")

    # === 3. LINEAGE ARCHIVAL (only if PR merged) ===
    moved: dict[str, str] = {}
    if active_dir.exists() and pr_merged:
        try:
            done_dir = archive_lineage(repo_root, issue_number)
        except OSError as exc:
            return {
                "error_message": _loud(
                    f"the lineage {active_dir} could not be archived to done/: "
                    f"{type(exc).__name__}: {exc}"
                )
            }
        if not done_dir:
            return {
                "error_message": _loud(
                    f"archiving the lineage {active_dir} moved nothing: it was "
                    f"there a moment before and is not now"
                )
            }
        learning_summary_path = _posix_path_str(done_dir / "learning-summary.md")
        moved["audit_dir"] = str(done_dir)  # #4526: the state follows the move
        logger.info("[N9] Lineage archived to done/")
    elif active_dir.exists() and not pr_merged:
        learning_summary_path = _posix_path_str(
            active_dir / "learning-summary.md"
        )
        logger.info(
            "[N9] Lineage kept in active/ (PR not merged) — summary available for inspection"
        )
    elif lineage_dir.exists():
        learning_summary_path = _posix_path_str(lineage_dir / "learning-summary.md")
        logger.info("[N9] Lineage already archived by N7: %s", lineage_dir)
    else:
        logger.info("[N9] No lineage directory available — skipping archival")

    logger.info("[N9] Cleanup complete")

    return {
        **moved,
        "pr_merged": pr_merged,
        "learning_summary_path": learning_summary_path,
        "cleanup_skipped_reason": cleanup_skipped_reason,
        "error_message": "",
    }