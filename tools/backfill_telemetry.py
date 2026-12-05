#!/usr/bin/env python3
"""One-time backfill of historical logs into telemetry DynamoDB table.

Parses:
- ~/.unleashed-usage.log → session.start events
- unleashed/logs/friction-*.jsonl → approval.permission events
- AssemblyZero/logs/active/*.jsonl → workflow.* events

Usage:
    poetry run python tools/backfill_telemetry.py          # preview only (the default)
    poetry run python tools/backfill_telemetry.py --apply  # write the events to DynamoDB
"""

import argparse
import hashlib
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from assemblyzero.core import alert
from assemblyzero.core.projects_root import locate_repo, projects_roots, repositories
from assemblyzero.telemetry.emitter import _build_event, _get_dynamo_client


class _AlertedTelemetryBackfillError(RuntimeError):
    """Error already logged to stderr and alerted to the operator (#4665)."""


def _stable_sk(timestamp: str, source: str, file_name: str, lineno: int, line: str) -> str:
    """Sort key derived from the source record, so a re-run overwrites each item (#3127)."""
    digest = hashlib.sha256(
        "\n".join([source, file_name, str(lineno), line]).encode("utf-8")
    ).hexdigest()[:12]
    return f"EVENT#{timestamp}#{digest}"


def parse_usage_log(path: Path) -> list[dict]:
    """Parse usage log into session.start events; raises on missing file or bad lines (#4665)."""
    events = []
    if not path.exists():
        raise FileNotFoundError(f"usage log not found: {path}")

    with open(path, encoding="utf-8") as f:
        for lineno, raw_line in enumerate(f, 1):
            line = raw_line.strip()
            if not line:
                continue
            parts = line.split("\t")
            if len(parts) < 4:
                raise ValueError(
                    f"malformed usage log line {path}:{lineno}: expected >=4 tab fields, got {len(parts)}"
                )

            ts_str, _mode, cwd, version = parts[0], parts[1], parts[2], parts[3]
            repo = os.path.basename(cwd) if cwd else "unknown"

            event = _build_event("session.start", repo=repo, metadata={
                "version": version,
                "source": "backfill:usage-log",
            })
            # Override timestamp with historical one
            try:
                dt = datetime.fromisoformat(ts_str)
            except ValueError as exc:
                raise ValueError(
                    f"invalid timestamp {ts_str!r} in {path}:{lineno}: {exc}"
                ) from exc
            event["timestamp"] = dt.astimezone(UTC).isoformat()
            event["sk"] = _stable_sk(
                event["timestamp"], event["metadata"]["source"], path.name, lineno, line
            )
            event["gsi1sk"] = event["timestamp"]
            event["gsi2sk"] = event["timestamp"]
            date_str = dt.strftime("%Y-%m-%d")
            event["gsi3pk"] = f"DATE#{date_str}"
            event["gsi3sk"] = f"REPO#{repo}#EVENT#{event['timestamp']}"
            event["ttl"] = int(dt.timestamp()) + (90 * 86400)

            events.append(event)

    print(f"  Parsed {len(events)} session.start events from usage log")
    return events


def parse_friction_logs(logs_dir: Path) -> list[dict]:
    """Parse friction-*.jsonl files into approval.permission events; raises on errors (#4665)."""
    events = []
    if not logs_dir.exists():
        raise FileNotFoundError(f"friction logs directory not found: {logs_dir}")

    for jsonl_file in sorted(logs_dir.glob("friction-*.jsonl")):
        with open(jsonl_file, encoding="utf-8") as f:
            for lineno, raw_line in enumerate(f, 1):
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise ValueError(
                        f"corrupt JSON in friction log {jsonl_file}:{lineno}: {exc}"
                    ) from exc

                event = _build_event("approval.permission", metadata={
                    "event_type": record.get("type", "permission_prompt"),
                    "pattern_matched": record.get("pattern_matched", ""),
                    "prompt_number": record.get("prompt_number", 0),
                    "elapsed_s": record.get("elapsed_s", 0),
                    "source": "backfill:friction-log",
                })

                ts_str = record.get("ts", "")
                if ts_str:
                    try:
                        dt = datetime.fromisoformat(ts_str)
                    except ValueError as exc:
                        raise ValueError(
                            f"invalid timestamp {ts_str!r} in friction log {jsonl_file}:{lineno}: {exc}"
                        ) from exc
                    event["timestamp"] = dt.isoformat()
                    event["sk"] = _stable_sk(
                        event["timestamp"], event["metadata"]["source"], jsonl_file.name, lineno, line
                    )
                    event["gsi1sk"] = event["timestamp"]
                    event["gsi2sk"] = event["timestamp"]
                    date_str = dt.strftime("%Y-%m-%d")
                    event["gsi3pk"] = f"DATE#{date_str}"
                    event["gsi3sk"] = f"REPO#unknown#EVENT#{event['timestamp']}"
                    event["ttl"] = int(dt.timestamp()) + (90 * 86400)
                else:
                    raise ValueError(f"missing timestamp in friction log {jsonl_file}:{lineno}")

                event["actor"] = "claude"
                event["gsi1pk"] = "ACTOR#claude"
                events.append(event)

    print(f"  Parsed {len(events)} approval.permission events from {len(list(logs_dir.glob('friction-*.jsonl')))} friction files")
    return events


def parse_workflow_logs(active_dir: Path) -> list[dict]:
    """Parse AssemblyZero/logs/active/*.jsonl -> workflow.* events; raises on errors (#4665)."""
    events = []
    if not active_dir.exists():
        raise FileNotFoundError(f"workflow logs directory not found: {active_dir}")

    for jsonl_file in sorted(active_dir.glob("*.jsonl")):
        with open(jsonl_file, encoding="utf-8", errors="replace") as f:
            for lineno, raw_line in enumerate(f, 1):
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise ValueError(
                        f"corrupt JSON in workflow log {jsonl_file}:{lineno}: {exc}"
                    ) from exc

                verdict = record.get("verdict", "")
                if verdict in ("APPROVED", "DRAFTED"):
                    event_type = "workflow.complete"
                elif verdict == "BLOCK":
                    event_type = "workflow.error"
                else:
                    event_type = "workflow.complete"

                event = _build_event(event_type, repo="AssemblyZero", metadata={
                    "node": record.get("node", ""),
                    "model": record.get("model", ""),
                    "issue_id": record.get("issue_id", 0),
                    "verdict": verdict,
                    "duration_ms": record.get("duration_ms", 0),
                    "source": "backfill:workflow-log",
                })

                ts_str = record.get("timestamp", "")
                if ts_str:
                    try:
                        dt = datetime.fromisoformat(ts_str)
                    except ValueError as exc:
                        raise ValueError(
                            f"invalid timestamp {ts_str!r} in workflow log {jsonl_file}:{lineno}: {exc}"
                        ) from exc
                    event["timestamp"] = dt.isoformat()
                    event["sk"] = _stable_sk(
                        event["timestamp"], event["metadata"]["source"], jsonl_file.name, lineno, line
                    )
                    event["gsi1sk"] = event["timestamp"]
                    event["gsi2sk"] = event["timestamp"]
                    date_str = dt.strftime("%Y-%m-%d")
                    event["gsi3pk"] = f"DATE#{date_str}"
                    event["gsi3sk"] = f"REPO#AssemblyZero#EVENT#{event['timestamp']}"
                    event["ttl"] = int(dt.timestamp()) + (90 * 86400)
                else:
                    raise ValueError(f"missing timestamp in workflow log {jsonl_file}:{lineno}")

                events.append(event)

    print(f"  Parsed {len(events)} workflow events from {len(list(active_dir.glob('*.jsonl')))} active files")
    return events


def resolve_friction_logs_dir(
    roots: list[Path] | None = None,
    *,
    repo_name: str | None = None,
) -> Path:
    """Resolve the friction-logs directory across all configured Projects roots (#4774).

    When ``repo_name`` is given, resolves ``<repo>/logs`` via ``locate_repo`` (refusing
    if that repo appears under more than one root or if any root is missing).
    Otherwise scans primary repositories across all roots for a ``logs/`` directory
    carrying ``friction-*.jsonl`` files, refusing duplicates.
    """
    effective = projects_roots() if roots is None else list(roots)
    if repo_name is not None:
        return locate_repo(repo_name, roots=effective) / "logs"

    found, twice = repositories(effective)
    matches = [
        repo / "logs"
        for repo in found
        if (repo / "logs").is_dir() and any((repo / "logs").glob("friction-*.jsonl"))
    ]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        joined = ", ".join(str(m) for m in matches)
        raise RuntimeError(
            f"friction logs found in multiple repositories ({joined}); pass --friction-logs or --friction-repo"
        )
    for name, dup_roots in sorted(twice.items()):
        if any(
            (r / name / "logs").is_dir()
            and any((r / name / "logs").glob("friction-*.jsonl"))
            for r in dup_roots
        ):
            copies = ", ".join(str(r / name) for r in dup_roots)
            raise RuntimeError(
                f"the repository {name} carrying friction logs is under more than one Projects root: "
                f"{copies}; no tool judges it until one copy is removed"
            )
    return effective[0] / "logs"


def resolve_workflow_logs_dir(
    roots: list[Path] | None = None,
    *,
    repo_name: str = "AssemblyZero",
) -> Path:
    """Resolve ``<repo>/logs/active`` across all configured Projects roots (#4774)."""
    return locate_repo(repo_name, roots=roots) / "logs" / "active"


def _run_backfill(args: argparse.Namespace) -> None:

    print("Backfill: Parsing historical logs...")

    all_events: list[dict] = []

    # 1. Usage log → session.start
    print("\n1. Usage log (session.start):")
    all_events.extend(parse_usage_log(Path.home() / ".unleashed-usage.log"))

    # 2. Friction logs → approval.permission
    print("\n2. Friction logs (approval.permission):")
    friction_logs = (
        args.friction_logs
        if getattr(args, "friction_logs", None)
        else resolve_friction_logs_dir(repo_name=getattr(args, "friction_repo", None))
    )
    all_events.extend(parse_friction_logs(friction_logs))

    # 3. Workflow logs → workflow.*
    print("\n3. Workflow logs (workflow.*):")
    active_dir = (
        args.workflow_logs
        if getattr(args, "workflow_logs", None)
        else resolve_workflow_logs_dir()
    )
    all_events.extend(parse_workflow_logs(active_dir))

    print(f"\nTotal events to backfill: {len(all_events)}")

    if not args.apply:
        print("\n[DRY RUN] Would write to DynamoDB. Sample events:")
        for event in all_events[:3]:
            print(f"  {event['event_type']} @ {event['timestamp'][:19]} repo={event['repo']}")
        print("Nothing written. Re-run with --apply to write the events to DynamoDB.")
        return

    # Write to DynamoDB
    client = _get_dynamo_client()
    if client is None:
        cause = "Could not initialize DynamoDB client (_get_dynamo_client returned None)"
        print(f"ERROR: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="backfill_telemetry DynamoDB client unavailable",
            where="tools/backfill_telemetry.py:_run_backfill",
            cause=cause,
            consequence="telemetry backfill aborted with exit 1",
        )
        raise _AlertedTelemetryBackfillError(cause)

    written = 0
    for idx, event in enumerate(all_events, 1):
        try:
            client.put_item(Item=event)
        except Exception as exc:
            cause = (
                f"DynamoDB put_item failed at event {idx}/{len(all_events)} "
                f"({event.get('event_type', '?')}): {type(exc).__name__}: {exc}"
            )
            print(f"ERROR: {cause}", file=sys.stderr)
            alert.alert_operator(
                what="backfill_telemetry DynamoDB write failed",
                where="tools/backfill_telemetry.py:_run_backfill",
                cause=cause,
                consequence=f"telemetry backfill stopped after {written} written",
            )
            raise _AlertedTelemetryBackfillError(cause) from exc
        written += 1

    print(f"\nBackfill complete: {written} written, 0 errors")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Backfill historical logs into telemetry DynamoDB")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--apply", action="store_true", help="Write the events to DynamoDB (default: preview only)"
    )
    mode.add_argument(
        "--dry-run", action="store_true", help="Preview only, don't write to DynamoDB (the default)"
    )
    parser.add_argument(
        "--friction-repo",
        default=None,
        help="Repository name carrying logs/friction-*.jsonl (located across configured Projects roots)",
    )
    parser.add_argument(
        "--friction-logs",
        type=Path,
        default=None,
        help="Explicit directory containing friction-*.jsonl logs",
    )
    parser.add_argument(
        "--workflow-logs",
        type=Path,
        default=None,
        help="Explicit directory containing workflow active *.jsonl logs",
    )
    args = parser.parse_args(argv)
    try:
        _run_backfill(args)
        return 0
    except _AlertedTelemetryBackfillError:
        return 1
    except Exception as exc:  # noqa: BLE001
        cause = f"{type(exc).__name__}: {exc}"
        print(f"ERROR: backfill_telemetry failed: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="backfill_telemetry failed",
            where="tools/backfill_telemetry.py:main",
            cause=cause,
            consequence="telemetry backfill aborted with exit 1",
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
