#!/usr/bin/env python3
"""Consolidate session shards into review history.

This script is invoked by the post-commit git hook to merge all active
session shards into the permanent review_history.jsonl file.

Uses atomic write pattern: temp file + os.replace() for crash safety.

Issue #57: Distributed Session-Sharded Logging Architecture
"""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from assemblyzero.core import alert
from assemblyzero.core.config import DEFAULT_AUDIT_LOG_PATH


class _ShardDeleteError(OSError):
    """Raised after logging and alerting when a merged shard cannot be deleted."""


def read_jsonl(path: Path) -> list[dict]:
    """Read all entries from a JSONL file.

    Raises ValueError naming the file and line on malformed JSON so shards
    are never silently dropped or deleted (#4036).
    """
    entries: list[dict] = []

    if not path.exists():
        return entries

    with open(path, encoding="utf-8") as f:
        for line_no, raw_line in enumerate(f, start=1):
            line = raw_line.strip()
            if line:
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError as exc:
                    raise ValueError(
                        f"malformed JSONL in {path} at line {line_no}: {exc}"
                    ) from exc

    return entries


def detect_repo_root() -> Path:
    """Detect repository root via git rev-parse.

    Returns:
        Path to repository root.

    Raises:
        RuntimeError: If not in a git repository.
    """
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("git not found") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("git rev-parse timed out") from exc

    if result.returncode != 0:
        raise RuntimeError(f"Not in a git repository: {result.stderr.strip()}")

    return Path(result.stdout.strip())


def consolidate(repo_root: Path) -> int:
    """Merge all shards into history using atomic write pattern.

    Pattern: Read history + shards -> Write to temp -> os.replace()

    Args:
        repo_root: Repository root path.

    Returns:
        Number of shards processed.

    Raises:
        OSError: If atomic write fails.
    """
    active_dir = repo_root / "logs" / "active"
    history_file = repo_root / DEFAULT_AUDIT_LOG_PATH

    # Find all shards (exclude .gitkeep)
    if not active_dir.exists():
        return 0

    shards = sorted(active_dir.glob("*.jsonl"))
    if len(shards) == 0:
        return 0

    # Read existing history
    existing_entries = read_jsonl(history_file)

    # Read all shards
    new_entries: list[dict] = []
    for shard in shards:
        new_entries.extend(read_jsonl(shard))

    if len(new_entries) == 0:
        # Shards exist but are empty - clean them up
        for shard in shards:
            shard.unlink()
        return len(shards)

    # Merge and sort by timestamp
    all_entries = existing_entries + new_entries
    all_entries.sort(key=lambda e: e.get("timestamp", ""))

    # Ensure logs directory exists
    history_file.parent.mkdir(parents=True, exist_ok=True)

    # Atomic write: temp file + os.replace()
    # TODO: For history files >50MB, consider log rotation (Gemini review G1.1)
    fd = None
    temp_path = None
    try:
        fd, temp_path = tempfile.mkstemp(
            dir=history_file.parent,
            prefix=".history_",
            suffix=".tmp",
        )

        # Write all entries to temp file
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = None  # Prevent double close
            for entry in all_entries:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")

        # Atomic rename (cross-platform via os.replace)
        os.replace(temp_path, history_file)
        temp_path = None  # Prevent cleanup

    finally:
        # Cleanup on failure
        if fd is not None:
            try:
                os.close(fd)
            except OSError as exc:
                cause = f"failed closing temp fd {fd} during cleanup: {exc}"
                print(f"ERROR: {cause}", file=sys.stderr)
                alert.alert_operator(
                    what="consolidate_logs failed closing temp fd during cleanup",
                    where="tools/consolidate_logs.py:consolidate",
                    cause=cause,
                    consequence="original consolidation error still propagating",
                )
        if temp_path is not None:
            try:
                os.unlink(temp_path)
            except OSError as exc:
                cause = f"failed removing stray temp file {temp_path}: {exc}"
                print(f"ERROR: {cause}", file=sys.stderr)
                alert.alert_operator(
                    what="consolidate_logs failed removing stray temp file",
                    where="tools/consolidate_logs.py:consolidate",
                    cause=cause,
                    consequence="stray temp file left in logs directory",
                )

    # Delete processed shards only after successful atomic write
    for shard in shards:
        try:
            shard.unlink()
        except OSError as exc:
            cause = f"failed deleting merged shard {shard}: {exc}"
            print(f"ERROR: {cause}", file=sys.stderr)
            alert.alert_operator(
                what="consolidate_logs failed deleting merged shard",
                where="tools/consolidate_logs.py:consolidate",
                cause=cause,
                consequence="merged shard remains and could duplicate history on next run",
            )
            raise _ShardDeleteError(cause) from exc

    return len(shards)


def main() -> int:
    """Entry point for hook invocation."""
    try:
        repo_root = detect_repo_root()
        count = consolidate(repo_root)
        if count > 0:
            print(f"Consolidated {count} audit shard(s)")
        return 0
    except _ShardDeleteError:
        return 1
    except Exception as e:  # noqa: BLE001
        cause = f"{type(e).__name__}: {e}"
        print(f"ERROR: Log consolidation failed: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="audit log consolidation failed",
            where="tools/consolidate_logs.py:main",
            cause=cause,
            consequence="consolidation exited 1",
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
