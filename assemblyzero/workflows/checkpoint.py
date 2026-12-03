"""Checkpoint database path management for AssemblyZero workflows.

This module provides functions to determine the checkpoint database location,
supporting per-repo isolation for safe concurrent workflow execution.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

from assemblyzero.core.alert import alert_operator
from assemblyzero.utils.shell import run_command

logger = logging.getLogger(__name__)


def get_repo_root() -> Path | None:
    """Get the root directory of the current git repository.

    Returns:
        Path to the git repository root, or None if not in a git repo.

    Raises:
        FileNotFoundError: If the ``git`` executable is not installed.
    """
    try:
        result = run_command(
            ["git", "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0:
            return Path(result.stdout.strip())
        return None
    except FileNotFoundError as exc:
        logger.exception("git executable not found while resolving repository root")
        print(
            f"ERROR: git executable not found while resolving repository root: "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        raise


def get_checkpoint_db_path() -> Path:
    """Determine the checkpoint database path.

    Priority:
    1. ASSEMBLYZERO_WORKFLOW_DB environment variable (if set and non-empty)
    2. Per-repo: {repo_root}/.assemblyzero/issue_workflow.db
    3. Fail closed with descriptive error if outside git repo

    Returns:
        Path to the checkpoint database file.

    Raises:
        SystemExit: If not in a git repo and no env var set (fail closed).
    """
    # Priority 1: Environment variable override
    env_path = os.environ.get("ASSEMBLYZERO_WORKFLOW_DB", "")
    if env_path:  # Non-empty string
        # Expand ~ to home directory
        expanded_path = os.path.expanduser(env_path)
        db_path = Path(expanded_path)
        # Ensure parent directory exists
        db_path.parent.mkdir(parents=True, exist_ok=True)
        return db_path

    # Priority 2: Per-repo path
    repo_root = get_repo_root()
    if repo_root is not None:
        assemblyzero_dir = repo_root / ".assemblyzero"
        assemblyzero_dir.mkdir(parents=True, exist_ok=True)
        return assemblyzero_dir / "issue_workflow.db"

    # Priority 3: Fail closed
    msg = (
        "Not in a git repository and ASSEMBLYZERO_WORKFLOW_DB environment "
        "variable is not set."
    )
    logger.error("%s", msg)
    print(
        f"ERROR: {msg}\n"
        "Please either:\n"
        "  1. Run from within a git repository, or\n"
        "  2. Set ASSEMBLYZERO_WORKFLOW_DB to a custom database path",
        file=sys.stderr,
    )
    alert_operator(
        what="resolve checkpoint database path",
        where="assemblyzero.workflows.checkpoint:get_checkpoint_db_path",
        cause=msg,
        consequence="workflow aborted with exit code 1",
    )
    sys.exit(1)

