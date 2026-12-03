"""Buffer sync CLI — flush local telemetry buffer to DynamoDB.

Usage:
    poetry run python -m assemblyzero.telemetry.sync
"""

from __future__ import annotations

import logging
import sys

from assemblyzero.core import alert as _alert
from assemblyzero.telemetry import emitter
from assemblyzero.telemetry.emitter import flush

logger = logging.getLogger(__name__)


def alert_operator(*args, **kwargs):
    return _alert.alert_operator(*args, **kwargs)


def _emit_error(message: str) -> None:
    logger.error("%s", message)
    print(f"ERROR: {message}", file=sys.stderr, flush=True)


def main() -> None:
    """Flush local buffer and report count; exit non-zero on failure."""
    if not emitter._is_enabled():
        msg = "Cannot sync telemetry buffer: telemetry is disabled (ASSEMBLYZERO_TELEMETRY=0)"
        _emit_error(msg)
        alert_operator(
            what="telemetry buffer sync refused (telemetry disabled)",
            where="assemblyzero.telemetry.sync:main",
            cause=msg,
            consequence="exiting non-zero without uploading buffered events",
        )
        raise SystemExit(1)

    if emitter._get_dynamo_client() is None:
        msg = "Cannot sync telemetry buffer: no DynamoDB client configured"
        _emit_error(msg)
        alert_operator(
            what="telemetry buffer sync failed (no DynamoDB client)",
            where="assemblyzero.telemetry.sync:main",
            cause=msg,
            consequence="exiting non-zero; buffered events remain unsynced",
        )
        raise SystemExit(1)

    try:
        count = flush()
    except Exception as exc:
        msg = f"Telemetry buffer sync failed: {type(exc).__name__}: {exc}"
        _emit_error(msg)
        alert_operator(
            what="telemetry buffer sync failed",
            where="assemblyzero.telemetry.sync:main",
            cause=f"{type(exc).__name__}: {exc}",
            consequence="exiting non-zero after flush error",
        )
        raise SystemExit(1) from exc

    remaining = (
        sorted(emitter._BUFFER_DIR.glob("*.jsonl"))
        if emitter._BUFFER_DIR.exists()
        else []
    )
    if remaining:
        msg = (
            f"Telemetry buffer sync incomplete: uploaded {count} event(s), "
            f"but {len(remaining)} buffer file(s) still contain unsynced events"
        )
        _emit_error(msg)
        alert_operator(
            what="telemetry buffer sync left unsynced events",
            where="assemblyzero.telemetry.sync:main",
            cause=msg,
            consequence="exiting non-zero so failed uploads are not mistaken for clean sync",
        )
        raise SystemExit(1)

    if count > 0:
        print(f"Synced {count} buffered event(s) to DynamoDB.")
    else:
        print("No buffered events to sync.")


if __name__ == "__main__":
    main()
