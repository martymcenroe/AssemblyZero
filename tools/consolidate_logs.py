#!/usr/bin/env python3
"""Consolidate session shards into review history.

This script is invoked by the post-commit git hook to merge all active
session shards into the permanent review_history.jsonl file.

Uses atomic write pattern: temp file + os.replace() for crash safety.

A malformed shard line (not valid UTF-8, not valid JSON, or not a JSON
object) is counted, not merged (#3144). The shard's good lines land in the
history, and the whole shard is moved aside to `<name>.bad` in
`logs/active/`, which the `*.jsonl` glob here and in
`assemblyzero/core/audit.py` no longer reads. The run prints `ERROR:` with
the counts, alerts once and exits 1. A malformed line in the history file
still refuses the whole run (#4036): rewriting the history without it would
destroy it.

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
    """Raised after logging and alerting when a merged shard cannot be deleted or moved aside."""


class _MalformedLinesKept(Exception):
    """Raised after the merge, the move aside, logging and alerting, when any shard line was malformed."""

    def __init__(self, message: str, *, shards: int, merged: int, skipped: int) -> None:
        super().__init__(message)
        self.shards = shards
        self.merged = merged
        self.skipped = skipped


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


def read_shard(path: Path) -> tuple[list[dict], list[int]]:
    """Read a session shard: its entries and the line numbers of malformed lines.

    A line that is not valid UTF-8, not valid JSON, or not a JSON object is
    malformed (#3144). A process killed mid-write leaves a truncated last
    line, sometimes cut inside a multibyte character; both
    ``json.JSONDecodeError`` and ``UnicodeDecodeError`` are ``ValueError``.
    Nothing is raised for a bad line: the caller counts it and keeps the
    whole shard aside.
    """
    entries: list[dict] = []
    malformed: list[int] = []
    with open(path, "rb") as f:
        for line_no, raw_line in enumerate(f, start=1):
            line = raw_line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                entry = None
            if isinstance(entry, dict):
                entries.append(entry)
            else:
                malformed.append(line_no)
    return entries, malformed


def _aside_path(shard: Path) -> Path:
    """``<shard>.bad``, else ``.bad2``, ``.bad3``, ...: the first that does not exist."""
    target = shard.with_name(shard.name + ".bad")
    suffix = 2
    while target.exists():
        target = shard.with_name(f"{shard.name}.bad{suffix}")
        suffix += 1
    return target


def _keep_bad_shards_aside(
    bad_shards: list[tuple[Path, list[int], int]],
    shard_count: int,
    merged: int,
) -> None:
    """Move each shard holding a malformed line aside, report it, alert once and raise.

    Runs after the history is written (or when nothing new parsed), so a
    failed write leaves every shard where it was. Returns only when no shard
    held a malformed line.
    """
    if not bad_shards:
        return

    kept: list[tuple[Path, list[int], int, Path]] = []
    for shard, malformed, good in bad_shards:
        target = _aside_path(shard)
        try:
            shard.rename(target)
        except OSError as exc:
            cause = f"failed moving shard {shard} aside to {target.name}: {exc}"
            print(f"ERROR: {cause}", file=sys.stderr)
            alert.alert_operator(
                what="consolidate_logs failed moving a malformed shard aside",
                where="tools/consolidate_logs.py:consolidate",
                cause=cause,
                consequence="shard with malformed lines remains and its good lines could duplicate history on next run",
            )
            raise _ShardDeleteError(cause) from exc
        kept.append((shard, malformed, good, target))

    reports: list[str] = []
    for shard, malformed, good, target in kept:
        numbers = ", ".join(str(n) for n in malformed)
        report = (
            f"{shard.name}: {len(malformed)} malformed line(s) (line {numbers}) not merged; "
            f"{good} good line(s) merged; the whole shard is kept as {target.name}"
        )
        print(f"ERROR: {report}", file=sys.stderr)
        reports.append(report)

    skipped = sum(len(malformed) for _, malformed, _, _ in kept)
    alert.alert_operator(
        what="consolidate_logs kept malformed shard lines aside",
        where="tools/consolidate_logs.py:consolidate",
        cause=f"{skipped} malformed shard line(s) skipped: " + "; ".join(reports),
        consequence="good lines merged; each such shard kept as .bad in logs/active/; consolidation exits 1",
    )
    raise _MalformedLinesKept(
        "; ".join(reports), shards=shard_count, merged=merged, skipped=skipped,
    )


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
        ValueError: If the history file holds a malformed line (#4036).
        _MalformedLinesKept: After the merge, when any shard line was
            malformed; each such shard is moved aside to ``<name>.bad``.
    """
    return _consolidate(repo_root)[0]


def _consolidate(repo_root: Path) -> tuple[int, int]:
    """``consolidate``'s work; returns (shards processed, entries merged)."""
    active_dir = repo_root / "logs" / "active"
    history_file = repo_root / DEFAULT_AUDIT_LOG_PATH

    # Find all shards (exclude .gitkeep)
    if not active_dir.exists():
        return 0, 0

    shards = sorted(active_dir.glob("*.jsonl"))
    if len(shards) == 0:
        return 0, 0

    # Read existing history
    existing_entries = read_jsonl(history_file)

    # Read all shards; a shard holding a malformed line is kept apart (#3144)
    new_entries: list[dict] = []
    clean_shards: list[Path] = []
    bad_shards: list[tuple[Path, list[int], int]] = []
    for shard in shards:
        entries, malformed = read_shard(shard)
        new_entries.extend(entries)
        if malformed:
            bad_shards.append((shard, malformed, len(entries)))
        else:
            clean_shards.append(shard)

    if len(new_entries) == 0:
        # Shards exist but hold no good line - clean up the empty ones
        for shard in clean_shards:
            shard.unlink()
        _keep_bad_shards_aside(bad_shards, len(shards), 0)
        return len(shards), 0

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
    for shard in clean_shards:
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

    # Then move each shard holding a malformed line aside (#3144)
    _keep_bad_shards_aside(bad_shards, len(shards), len(new_entries))

    return len(shards), len(new_entries)


def main() -> int:
    """Entry point for hook invocation."""
    try:
        repo_root = detect_repo_root()
        count, merged = _consolidate(repo_root)
        if count > 0:
            print(
                f"Consolidated {count} audit shard(s): {merged} entries merged, "
                "0 malformed line(s) skipped"
            )
        return 0
    except _MalformedLinesKept as exc:
        # Already printed ERROR: lines and alerted in consolidate.
        print(
            f"Consolidated {exc.shards} audit shard(s): {exc.merged} entries merged, "
            f"{exc.skipped} malformed line(s) skipped"
        )
        return 1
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
