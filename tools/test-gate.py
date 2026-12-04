#!/usr/bin/env python3
"""Pytest wrapper that enforces skipped test auditing.

Issue #225: Hard gate wrapper for skipped test enforcement.

Usage:
    python tools/test-gate.py [pytest-args...] [--audit-file PATH] [--skip-gate-bypass "reason"] [--timeout SECONDS]

Every argument the gate does not name is passed to pytest unchanged, so
pytest's own flags (``--strict``, ``--strict-markers``) reach pytest (#3263).

Examples:
    python tools/test-gate.py tests/unit/ -v --tb=short
    python tools/test-gate.py tests/ --audit-file .skip-audit.md
    python tools/test-gate.py tests/ --skip-gate-bypass "Emergency hotfix for #500"
"""

from __future__ import annotations

import re
import sys
from datetime import UTC, datetime
from pathlib import Path

# Ensure the project root is on sys.path so `tools.test_gate` resolves
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from assemblyzero.core import alert
from tools.test_gate.auditor import find_audit_block, validate_audit
from tools.test_gate.parser import (
    DEFAULT_PYTEST_TIMEOUT,
    detect_critical_tests,
    ensure_verbose_flag,
    parse_skipped_tests,
    run_pytest,
)

_PYTEST_SUMMARY_RE = re.compile(
    r"={2,}\s+.*(?:passed|failed|error|errors|skipped|xfailed|xpassed|deselected|no tests ran)",
    re.IGNORECASE,
)


def _bad_arg(cause: str) -> None:
    print(f"ERROR: {cause}", file=sys.stderr)
    alert.alert_operator(
        what="test-gate rejected invalid CLI argument",
        where="tools/test-gate.py:_parse_gate_args",
        cause=cause,
        consequence="test gate aborted with exit 2",
    )
    sys.exit(2)


def _parse_timeout_value(raw: str) -> int:
    try:
        value = int(raw)
    except ValueError:
        _bad_arg(f"--timeout must be a non-negative integer, got {raw!r}")
    if value < 0:
        _bad_arg(f"--timeout must be >= 0 (0 disables timeout), got {value}")
    return value


def _parse_gate_args(
    args: list[str],
) -> tuple[list[str], Path | None, str | None, int]:
    """Separate gate-specific flags from pytest args.

    Returns (pytest_args, audit_file, bypass_reason, timeout). The gate has no
    ``--strict`` of its own: bare ``--strict`` is pytest's flag and is
    forwarded with the other pytest args (#3263).
    """
    pytest_args: list[str] = []
    audit_file: Path | None = None
    bypass_reason: str | None = None
    timeout: int = DEFAULT_PYTEST_TIMEOUT

    i = 0
    while i < len(args):
        arg = args[i]

        if arg == "--audit-file":
            if i + 1 < len(args):
                audit_file = Path(args[i + 1])
                i += 2
                continue
            _bad_arg("--audit-file requires a path argument")

        elif arg == "--skip-gate-bypass":
            if i + 1 < len(args):
                bypass_reason = args[i + 1]
                i += 2
                continue
            _bad_arg("--skip-gate-bypass requires a justification string")

        elif arg == "--timeout":
            if i + 1 < len(args):
                timeout = _parse_timeout_value(args[i + 1])
                i += 2
                continue
            _bad_arg("--timeout requires a non-negative integer (seconds)")

        elif arg.startswith("--timeout="):
            timeout = _parse_timeout_value(arg.split("=", 1)[1])
            i += 1
            continue

        pytest_args.append(arg)
        i += 1

    return (pytest_args, audit_file, bypass_reason, timeout)


def main(args: list[str] | None = None) -> int:
    """Main entry point - wraps pytest and enforces skip audit gate."""
    if args is None:
        args = sys.argv[1:]

    pytest_args, audit_file, bypass_reason, timeout = _parse_gate_args(list(args))

    # Validate bypass reason if provided
    if bypass_reason is not None and not bypass_reason.strip():
        cause = "--skip-gate-bypass requires a non-empty justification string"
        print(f"ERROR: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="test-gate rejected empty bypass reason",
            where="tools/test-gate.py:main",
            cause=cause,
            consequence="test gate aborted with exit 2",
        )
        return 2

    # Ensure verbose flag for skip detection
    pytest_args = ensure_verbose_flag(pytest_args)

    # Run pytest
    exit_code, stdout, stderr = run_pytest(pytest_args, timeout=timeout)

    # Print pytest output through
    if stdout:
        print(stdout, end="")
    if stderr:
        print(stderr, end="", file=sys.stderr)

    # Parse skipped tests
    skipped = parse_skipped_tests(stdout)
    skipped = detect_critical_tests(skipped)

    # If no skips, confirm pytest actually emitted a summary line before passing (#4112)
    if not skipped:
        if exit_code == 0 and not _PYTEST_SUMMARY_RE.search(stdout or ""):
            cause = "pytest exited 0 without a recognizable summary line; skip parser cannot confirm zero skips"
            print(f"ERROR: {cause}", file=sys.stderr)
            alert.alert_operator(
                what="test-gate saw pytest output without summary line",
                where="tools/test-gate.py:main",
                cause=cause,
                consequence="test gate refused to pass and returned exit 1",
            )
            return 1
        return exit_code

    # Handle bypass (#4112: log at ERROR and alert on every bypass)
    if bypass_reason is not None:
        timestamp = datetime.now(UTC).isoformat()
        cause = f"Test gate bypassed at {timestamp}: {bypass_reason} ({len(skipped)} skipped test(s) NOT audited)"
        print(f"\nERROR: Test gate bypassed at {timestamp}", file=sys.stderr)
        print(f"ERROR: Bypass reason: {bypass_reason}", file=sys.stderr)
        print(f"ERROR: {len(skipped)} skipped test(s) were NOT audited", file=sys.stderr)
        alert.alert_operator(
            what="test-gate skip audit bypassed",
            where="tools/test-gate.py:main",
            cause=cause,
            consequence=f"skip audit bypassed; returning pytest exit {exit_code}",
        )
        return exit_code

    # Find audit block
    audit = find_audit_block(stdout, audit_file=audit_file)

    if audit is None:
        print("\n" + "=" * 60, file=sys.stderr)
        print("TEST GATE FAILED: No SKIPPED TEST AUDIT block found", file=sys.stderr)
        print("=" * 60, file=sys.stderr)
        print(
            f"\n{len(skipped)} skipped test(s) require an audit block.",
            file=sys.stderr,
        )
        print(
            "\nCreate a .skip-audit.md file with the following format.",
            file=sys.stderr,
        )
        # #3264: every Status is printed UNVERIFIED, the value the gate refuses
        # for a critical skip. A pasted block passes only once a person has
        # reviewed each skip and written VERIFIED or EXPECTED.
        print(
            "Review each skip, then set its Status to VERIFIED or EXPECTED and "
            "fill in Justification and Owner:",
            file=sys.stderr,
        )
        print(file=sys.stderr)
        print("  <!-- SKIPPED TEST AUDIT -->", file=sys.stderr)
        print(
            "  | Test | Status | Justification | Owner | Expires |",
            file=sys.stderr,
        )
        print(
            "  |------|--------|---------------|-------|---------|",
            file=sys.stderr,
        )
        for test in skipped:
            print(
                f"  | {test['name']} | UNVERIFIED | TODO | TODO | |",
                file=sys.stderr,
            )
        print("  <!-- END SKIPPED TEST AUDIT -->", file=sys.stderr)
        print(
            "\nOr use --skip-gate-bypass \"reason\" for emergencies.",
            file=sys.stderr,
        )
        alert.alert_operator(
            what="test-gate failed: no SKIPPED TEST AUDIT block found",
            where="tools/test-gate.py:main",
            cause=f"{len(skipped)} skipped test(s) with no audit block",
            consequence="test gate exited 1",
        )
        return 1

    # Validate audit
    unaudited, unverified = validate_audit(skipped, audit)

    if unaudited:
        print("\n" + "=" * 60, file=sys.stderr)
        print("TEST GATE FAILED: Unaudited skipped tests", file=sys.stderr)
        print("=" * 60, file=sys.stderr)
        print(
            f"\n{len(unaudited)} skipped test(s) have no matching audit entry:\n",
            file=sys.stderr,
        )
        for test in unaudited:
            critical_tag = " [CRITICAL]" if test["is_critical"] else ""
            print(
                f"  ✗ {test['name']}{critical_tag}",
                file=sys.stderr,
            )
            print(f"    Reason: {test['reason']}", file=sys.stderr)
        print(
            "\nAdd entries to your audit block for these tests.",
            file=sys.stderr,
        )
        alert.alert_operator(
            what="test-gate failed: unaudited skipped tests",
            where="tools/test-gate.py:main",
            cause=", ".join(t["name"] for t in unaudited[:10]),
            consequence="test gate exited 1",
        )
        return 1

    if unverified:
        print("\n" + "=" * 60, file=sys.stderr)
        print(
            "TEST GATE FAILED: Unverified critical skipped tests",
            file=sys.stderr,
        )
        print("=" * 60, file=sys.stderr)
        print(
            f"\n{len(unverified)} critical test(s) have a Status that is not "
            f"VERIFIED or EXPECTED:\n",
            file=sys.stderr,
        )
        for test in unverified:
            print(f"  ✗ {test['name']} [CRITICAL]", file=sys.stderr)
            print(f"    Reason: {test['reason']}", file=sys.stderr)
        print(
            "\nChange status to VERIFIED or EXPECTED after review.",
            file=sys.stderr,
        )
        alert.alert_operator(
            what="test-gate failed: unverified critical skipped tests",
            where="tools/test-gate.py:main",
            cause=", ".join(t["name"] for t in unverified[:10]),
            consequence="test gate exited 1",
        )
        return 1

    # Gate passed
    print(f"\n✓ Test gate passed: {len(skipped)} skip(s) audited", file=sys.stderr)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())