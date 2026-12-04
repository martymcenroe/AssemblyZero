#!/usr/bin/env python3
"""Live audit viewer for AssemblyZero governance log.

Usage:
    python tools/view_audit.py [--tail N] [--live|--follow]

Examples:
    python tools/view_audit.py              # Show last 10 entries
    python tools/view_audit.py --tail 20    # Show last 20 entries
    python tools/view_audit.py --live       # Watch for new entries in real-time
"""

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

# Add project root to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent))

from assemblyzero.core import alert
from assemblyzero.core.audit import ReviewAuditLog, ReviewLogEntry
from assemblyzero.core.config import DEFAULT_AUDIT_LOG_PATH


def format_timestamp(iso_timestamp: str) -> str:
    """Format ISO timestamp to human-readable format."""
    try:
        dt = datetime.fromisoformat(iso_timestamp)
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, TypeError):
        return iso_timestamp[:19] if iso_timestamp else "N/A"


def format_verdict(verdict: str) -> str:
    """Format verdict with visual indicator."""
    if verdict == "APPROVED":
        return "APPROVED"
    if verdict in ("BLOCK", "BLOCKED"):
        return "BLOCKED"
    return "UNKNOWN" if not verdict or verdict == "UNKNOWN" else f"UNKNOWN({verdict})"


def print_entry(entry: ReviewLogEntry, verbose: bool = False) -> None:
    """Print a single log entry in formatted table row."""
    timestamp = format_timestamp(entry.get("timestamp", ""))
    verdict = format_verdict(entry.get("verdict", "UNKNOWN"))
    issue_id = entry.get("issue_id", "?")
    node = entry.get("node", "?")
    credential = entry.get("credential_used", "N/A")
    rotated = "YES" if entry.get("rotation_occurred", False) else "no"
    attempts = entry.get("attempts", 0)
    duration = entry.get("duration_ms", 0)

    # Main row
    print(
        f"{timestamp} | #{issue_id:<4} | {node:<12} | {verdict:<8} | "
        f"{credential:<15} | rot:{rotated:<3} | att:{attempts} | {duration}ms"
    )

    if verbose:
        critique = entry.get("critique", "")
        if critique:
            # Truncate long critiques
            if len(critique) > 100:
                critique = critique[:100] + "..."
            print(f"    Critique: {critique}")

        tier_1 = entry.get("tier_1_issues", [])
        if tier_1:
            print(f"    Tier 1 Issues: {', '.join(tier_1[:3])}")


def print_header() -> None:
    """Print table header."""
    print("=" * 100)
    print(
        f"{'Timestamp':<19} | {'Issue':<5} | {'Node':<12} | {'Verdict':<8} | "
        f"{'Credential':<15} | {'Rot':<7} | {'Att':<4} | Duration"
    )
    print("-" * 100)


def print_table(entries: list[ReviewLogEntry], verbose: bool = False) -> None:
    """Print entries as formatted table."""
    if not entries:
        print("No governance log entries found.")
        return

    print_header()
    for entry in entries:
        print_entry(entry, verbose)
    print("=" * 100)
    print(f"Total: {len(entries)} entries")


def _line_number(log_path: Path, line_start: int) -> int:
    """The 1-based line number, counted from the start of the file, of the
    line that begins at byte offset ``line_start`` (#3280)."""
    with open(log_path, "rb") as f:
        return f.read(line_start).count(b"\n") + 1


def _parse_live_entry(line: bytes, log_path: Path, line_start: int) -> dict:
    """Parse one complete live JSONL line or raise ValueError loudly (#4128).

    ``line_start`` is the line's byte offset; the error names its line number
    counted from the start of the file, not from where the read began (#3280).
    """
    try:
        entry = json.loads(line)
    except ValueError as exc:
        line_no = _line_number(log_path, line_start)
        cause = f"unparseable JSON in {log_path} at line {line_no}: {exc}"
        print(f"ERROR: {cause}", file=sys.stderr)
        raise ValueError(cause) from exc
    if not isinstance(entry, dict):
        line_no = _line_number(log_path, line_start)
        cause = f"non-object JSON entry in {log_path} at line {line_no}: {type(entry).__name__}"
        print(f"ERROR: {cause}", file=sys.stderr)
        raise ValueError(cause)  # noqa: TRY004
    return entry


def _read_new_lines(log_path: Path, last_position: int, verbose: bool) -> int:
    """Print the JSONL entries appended after byte offset ``last_position``.

    Returns the byte offset just past the last complete line consumed. A last
    line with no newline yet is a write still in progress: it is left unread
    and its start is returned, so the next read retries it from there rather
    than failing on it or passing it by (#3280). A complete line that does not
    parse raises.
    """
    if not log_path.exists():
        return last_position
    position = last_position
    with open(log_path, "rb") as f:
        f.seek(last_position)
        for raw_line in f:
            if not raw_line.endswith(b"\n"):
                break
            stripped = raw_line.strip()
            if stripped:
                entry = _parse_live_entry(stripped, log_path, position)
                print_entry(entry, verbose)
            position += len(raw_line)
    return position


def watch_live(log_path: Path, verbose: bool = False) -> None:
    """Watch log file and print new entries as they appear.

    Uses watchdog for efficient file monitoring when available,
    falls back to polling otherwise.
    """
    print(f"Watching {log_path} for new entries... (Ctrl+C to stop)")
    print_header()

    try:
        from watchdog.events import FileSystemEventHandler
        from watchdog.observers import Observer

        class LogHandler(FileSystemEventHandler):
            def __init__(self):
                self.last_position = 0
                self.error: Exception | None = None
                if log_path.exists():
                    self.last_position = log_path.stat().st_size

            def on_modified(self, event):
                if event.src_path == str(log_path):
                    self._read_new_entries()

            def _read_new_entries(self):
                try:
                    self.last_position = _read_new_lines(
                        log_path, self.last_position, verbose,
                    )
                except Exception as exc:  # noqa: BLE001
                    self.error = exc

        handler = LogHandler()
        observer = Observer()
        observer.schedule(handler, str(log_path.parent), recursive=False)
        observer.start()

        try:
            while handler.error is None:
                time.sleep(0.5)
        except KeyboardInterrupt:
            observer.stop()
        else:
            observer.stop()
        observer.join()
        if handler.error is not None:
            raise handler.error

    except ImportError:
        # Fallback to polling
        print("(watchdog not available, using polling)")
        last_position = 0
        if log_path.exists():
            last_position = log_path.stat().st_size

        try:
            while True:
                if log_path.exists():
                    current_size = log_path.stat().st_size
                    if current_size > last_position:
                        last_position = _read_new_lines(
                            log_path, last_position, verbose,
                        )
                time.sleep(0.5)
        except KeyboardInterrupt:
            pass

    print("\nStopped watching.")


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for audit viewer."""
    parser = argparse.ArgumentParser(
        description="View AssemblyZero governance audit log",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python tools/view_audit.py              # Show last 10 entries
  python tools/view_audit.py --tail 20    # Show last 20 entries
  python tools/view_audit.py --live       # Watch for new entries
  python tools/view_audit.py -v           # Verbose mode with critiques
""",
    )

    parser.add_argument(
        "--tail",
        "-n",
        type=int,
        default=10,
        help="Number of recent entries to show (default: 10)",
    )
    parser.add_argument(
        "--live",
        "--follow",
        "-f",
        action="store_true",
        help="Watch for new entries in real-time",
    )
    parser.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        help="Show critique and tier 1 issues",
    )
    parser.add_argument(
        "--log-path",
        type=Path,
        default=DEFAULT_AUDIT_LOG_PATH,
        help=f"Path to audit log file (default: {DEFAULT_AUDIT_LOG_PATH})",
    )

    args = parser.parse_args(argv)

    if not args.log_path.is_file():
        cause = f"governance audit log missing or not a file: {args.log_path}"
        print(f"ERROR: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="governance audit log missing",
            where="tools/view_audit.py:main",
            cause=cause,
            consequence="audit viewer aborted with exit 1",
        )
        return 1

    try:
        audit_log = ReviewAuditLog(log_path=args.log_path)

        if args.live:
            # Show recent entries first, then watch
            entries = audit_log.tail(args.tail)
            if entries:
                print(f"Recent {len(entries)} entries:")
                print_table(entries, args.verbose)
                print()
            watch_live(args.log_path, args.verbose)
        else:
            entries = audit_log.tail(args.tail)
            print_table(entries, args.verbose)
        return 0
    except Exception as exc:  # noqa: BLE001
        cause = f"{type(exc).__name__}: {exc}"
        print(f"ERROR: audit viewer failed: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="governance audit viewer failed",
            where="tools/view_audit.py:main",
            cause=cause,
            consequence="audit viewer aborted with exit 1",
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
