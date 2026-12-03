"""Resume-from-stage logic and state persistence.

Issue #305: End-to-End Orchestration Workflow (Issue → Code)
"""

from __future__ import annotations

import json
import logging
import os
import platform
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path

import psutil

from assemblyzero.core.alert import alert_operator
from assemblyzero.workflows.orchestrator.state import (
    STAGE_ORDER,
    OrchestrationState,
)

logger = logging.getLogger(__name__)

STATE_DIR = Path(".assemblyzero/orchestrator/state")
LOCK_DIR = Path(".assemblyzero/orchestrator/locks")


def save_orchestration_state(state: OrchestrationState) -> Path:
    """Persist state to disk as JSON for resume capability.

    Creates backup of existing state file before overwriting.
    Returns path to saved state file.
    """
    STATE_DIR.mkdir(parents=True, exist_ok=True)

    issue_number = state["issue_number"]
    state_path = STATE_DIR / f"{issue_number}.json"

    # Backup existing state file
    if state_path.exists():
        backup_path = STATE_DIR / f"{issue_number}.json.bak"
        shutil.copy2(state_path, backup_path)

    state_path.write_text(
        json.dumps(dict(state), indent=2, default=str),
        encoding="utf-8",
    )
    return state_path


def load_orchestration_state(issue_number: int) -> OrchestrationState | None:
    """Load persisted state for an issue, if it exists.

    Returns None ONLY if no state file exists. Raises loudly and alerts
    operator if the state file is unreadable, corrupt JSON, missing required
    keys, or mismatched on issue_number.
    """
    state_path = STATE_DIR / f"{issue_number}.json"
    if not state_path.is_file():
        return None

    try:
        raw = state_path.read_text(encoding="utf-8")
    except OSError as exc:
        cause = f"Could not read orchestration state file {state_path}: {exc}"
        logger.exception("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what="read persisted orchestration state file",
            where="assemblyzero/workflows/orchestrator/resume.py load_orchestration_state",
            cause=cause,
            consequence="refusing to treat unreadable state file as absent",
        )
        raise OSError(cause) from exc

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        cause = f"Corrupt JSON in orchestration state file {state_path}: {exc}"
        logger.exception("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what="parse persisted orchestration state file",
            where="assemblyzero/workflows/orchestrator/resume.py load_orchestration_state",
            cause=cause,
            consequence="refusing to treat corrupt state file as absent",
        )
        raise ValueError(cause) from exc

    if not isinstance(data, dict):
        cause = (
            f"Orchestration state file {state_path} expected JSON object, "
            f"got {type(data).__name__}"
        )
        logger.error("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what="validate persisted orchestration state structure",
            where="assemblyzero/workflows/orchestrator/resume.py load_orchestration_state",
            cause=cause,
            consequence="refusing to treat malformed state file as absent",
        )
        raise TypeError(cause)

    # Basic validation
    required_keys = {"issue_number", "current_stage"}
    if not required_keys.issubset(data.keys()):
        missing = sorted(required_keys - data.keys())
        cause = (
            f"Orchestration state file {state_path} missing required key(s): "
            f"{', '.join(missing)}"
        )
        logger.error("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what="validate required keys in orchestration state file",
            where="assemblyzero/workflows/orchestrator/resume.py load_orchestration_state",
            cause=cause,
            consequence="refusing to resume from incomplete state file",
        )
        raise ValueError(cause)

    if data.get("issue_number") != issue_number:
        cause = (
            f"Orchestration state file {state_path} issue_number mismatch: "
            f"expected {issue_number}, got {data.get('issue_number')!r}"
        )
        logger.error("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what="verify issue_number in orchestration state file",
            where="assemblyzero/workflows/orchestrator/resume.py load_orchestration_state",
            cause=cause,
            consequence="refusing to resume from mismatched state file",
        )
        raise ValueError(cause)

    return OrchestrationState(**data)


def determine_resume_stage(
    state: OrchestrationState,
    resume_from: str | None,
) -> str:
    """Determine which stage to resume from.

    If resume_from is specified, validates it's a valid stage.
    If not specified, returns current_stage from state.
    """
    if resume_from is None:
        return state.get("current_stage", "triage")

    if resume_from not in STAGE_ORDER:
        msg = (
            f"Invalid stage: '{resume_from}'. "
            f"Valid stages: {', '.join(STAGE_ORDER)}"
        )
        raise ValueError(msg)

    return resume_from


def orchestration_lock_path(issue_number: int, root: Path | None = None) -> Path:
    """Where the lock for this issue lives (#4217).

    `LOCK_DIR` is relative, so the lock sits under the orchestrator's working
    directory, which `speedrun_roll.py` sets to the AssemblyZero root and not
    to the target repository. The writer calls this with no `root` and gets
    the cwd-relative path it always used; a reader that runs from somewhere
    else (`speedrun_reset.py`) passes the AssemblyZero root and gets the file
    the writer made. Both go through this function, so the layout is defined
    once and the two cannot drift.
    """
    lock_dir = LOCK_DIR if root is None else Path(root) / LOCK_DIR
    return lock_dir / f"{issue_number}.lock"


def _is_pid_alive_windows(pid: int) -> bool:
    """Query the process table without ``os.kill`` (which sends CTRL_C_EVENT on Windows, #4740, #4838)."""
    if pid <= 0:
        return False
    return pid in psutil.pids()


def _is_pid_alive(pid: int) -> bool:
    """Check if a process with given PID is alive."""
    if os.name == "nt":
        return _is_pid_alive_windows(pid)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def acquire_orchestration_lock(issue_number: int) -> bool:
    """Acquire lock file to prevent concurrent runs.

    Creates .assemblyzero/orchestrator/locks/{issue_number}.lock
    Lock file contains PID and timestamp.

    Returns True if lock acquired, False if already locked by live process.
    """
    lock_path = orchestration_lock_path(issue_number)
    lock_path.parent.mkdir(parents=True, exist_ok=True)

    if lock_path.exists():
        # Check if lock is stale
        try:
            lock_data = json.loads(lock_path.read_text(encoding="utf-8"))
            if not isinstance(lock_data, dict) or "pid" not in lock_data:
                raise ValueError(f"lock file {lock_path} missing 'pid' field")
            pid = int(lock_data["pid"])
        except (json.JSONDecodeError, OSError, KeyError, TypeError, ValueError) as exc:
            cause = f"Corrupt or unreadable orchestration lock file {lock_path}: {exc}"
            logger.exception("%s", cause)
            print(f"ERROR: {cause}", file=sys.stderr)
            alert_operator(
                what="inspect existing orchestration lock file",
                where="assemblyzero/workflows/orchestrator/resume.py acquire_orchestration_lock",
                cause=cause,
                consequence="refusing to silently delete an unreadable orchestration lock",
            )
            raise RuntimeError(cause) from exc

        if _is_pid_alive(pid):
            return False
        # Stale lock — remove it
        print(f"[ORCHESTRATOR] Removing stale lock for issue {issue_number} (PID {pid} is dead)")
        lock_path.unlink()

    # Write new lock
    lock_data = {
        "pid": os.getpid(),
        "started_at": datetime.now(tz=UTC).isoformat(),
        "hostname": platform.node(),
    }
    lock_path.write_text(
        json.dumps(lock_data, indent=2),
        encoding="utf-8",
    )
    return True


def release_orchestration_lock(issue_number: int) -> None:
    """Release lock file for an issue. No-op if lock doesn't exist."""
    lock_path = orchestration_lock_path(issue_number)
    lock_path.unlink(missing_ok=True)


def live_orchestrator_pid(issue_number: int, root: Path | None = None) -> int | None:
    """The pid of an orchestrator currently holding this issue's lock, or None.

    A missing or stale lock returns None -- there is no live run to protect.
    A lock naming a live pid returns that pid, and the caller refuses.
    An unreadable or corrupt lock raises loudly and alerts so destructive
    callers refuse instead of proceeding blind (#4601).
    """
    lock_path = orchestration_lock_path(issue_number, root)
    if not lock_path.exists():
        return None
    try:
        raw = lock_path.read_text(encoding="utf-8")
        data = json.loads(raw)
        if not isinstance(data, dict) or "pid" not in data:
            raise ValueError(f"lock file {lock_path} missing 'pid' field")
        pid = int(data["pid"])
    except (json.JSONDecodeError, OSError, KeyError, TypeError, ValueError) as exc:
        cause = f"Unreadable or corrupt orchestration lock file {lock_path}: {exc}"
        logger.exception("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what="read orchestration lock file before destructive action",
            where="assemblyzero/workflows/orchestrator/resume.py live_orchestrator_pid",
            cause=cause,
            consequence="refusing to assume no live orchestrator is running",
        )
        raise RuntimeError(cause) from exc
    return pid if _is_pid_alive(pid) else None
