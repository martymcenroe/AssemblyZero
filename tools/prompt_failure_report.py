#!/usr/bin/env python3
"""Count drafter validation failures by fingerprint, model and week (#2074).

Each failure used to print to a run log, the retry re-rolled, and the failure
mode evaporated -- while the prompts producing the failure rate stayed static.
This reads the records and turns them into a rate.

    poetry run python tools/prompt_failure_report.py --repo /c/.../boostgauge
    poetry run python tools/prompt_failure_report.py --repo <path> --since 2026-08-01
    poetry run python tools/prompt_failure_report.py --repo <path> --group-by model

Output is deterministic: identical input produces byte-identical output, so a
report can be diffed across days to see what changed rather than re-read.

Exit codes: 0 when the telemetry file exists (including an empty file -- no
failures recorded is a fact about the pipeline), 1 when the telemetry file is
missing or unreadable.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# #2367: before anything prints. Failure rows quote model output verbatim.
from assemblyzero.core.utf8_console import install as _install_utf8_console

_install_utf8_console()

from assemblyzero.core import alert
from assemblyzero.speedrun.prompt_telemetry import (
    read_failures,
    render_report,
    telemetry_path,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Count drafter validation failures by fingerprint, model and week."
    )
    parser.add_argument("--repo", required=True, help="repository whose telemetry to read")
    parser.add_argument("--since", default="", help="local date or timestamp lower bound, e.g. 2026-08-01")
    parser.add_argument(
        "--group-by", default="fingerprint",
        choices=("fingerprint", "model", "week"),
        help="primary grouping for the summary table",
    )
    args = parser.parse_args(argv)

    repo = Path(args.repo)
    path = telemetry_path(repo)
    if not path.exists():
        print(f"ERROR: No telemetry file at {path}", file=sys.stderr, flush=True)
        alert.alert_operator(
            what="read prompt-failure telemetry report",
            where="tools/prompt_failure_report.py main",
            cause=f"telemetry file not found: {path}",
            consequence="report aborted with exit code 1 rather than treating a missing file as zero failures",
            repo=str(repo),
        )
        return 1

    rows = read_failures(repo, since=args.since)
    print(render_report(rows, args.group_by), end="", flush=True)
    return 0


def _cli_entry(argv: list[str] | None = None) -> int:
    """Entry-point wrapper that alerts the operator on unhandled exceptions."""
    try:
        return main(argv)
    except Exception as exc:  # noqa: BLE001
        print(
            f"ERROR: Unhandled exception in prompt_failure_report: "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        alert.alert_operator(
            what="run prompt-failure report CLI",
            where="tools/prompt_failure_report.py _cli_entry",
            cause=f"{type(exc).__name__}: {exc}",
            consequence="prompt-failure report aborted with exit code 1",
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(_cli_entry())
