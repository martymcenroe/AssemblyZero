"""Pytest output parsing utilities.

Issue #225: Hard gate wrapper for skipped test enforcement.
"""

from __future__ import annotations

import os
import re
import signal
import subprocess
import sys

from assemblyzero.core import alert
from tools.test_gate.models import SkippedTest

# Keywords that indicate a critical test when found in the test name (case-insensitive)
CRITICAL_KEYWORDS: list[str] = ["security", "auth", "payment", "critical"]

# Default per-run timeout in seconds (#4758) and minimum tail lines kept on timeout (#4759)
DEFAULT_PYTEST_TIMEOUT: int = 1800
TIMEOUT_TAIL_LINES: int = 50

# Regex matching a pytest verbose node id (e.g. "tests/foo/test_bar.py::test_baz")
_PATTERN_TEST_ID = re.compile(r"([\w/\\.\-]+\.py::[^\s]+)")

# Regex patterns for pytest verbose skip output formats
# Format 1: "tests/test_foo.py::test_bar SKIPPED (reason)"
_PATTERN_INLINE = re.compile(
    r"^([\w/\\.\-]+\.py::[\w\[\]\-]+)\s+SKIPPED\s+\((.+?)\)\s*$",
    re.MULTILINE,
)
# Format 2: "SKIPPED [N] path/file.py:line: reason"
_PATTERN_BLOCK = re.compile(
    r"^SKIPPED\s+\[\d+\]\s+([\w/\\.\-]+\.py):(\d+):\s+(.+?)\s*$",
    re.MULTILINE,
)


def _to_text(chunk: str | bytes | None) -> str:
    if chunk is None:
        return ""
    if isinstance(chunk, bytes):
        return chunk.decode("utf-8", errors="replace")
    return chunk


def extract_last_started_test(output: str) -> str | None:
    """Return the last pytest node id seen in `output`, if any (#4759)."""
    last: str | None = None
    for line in output.splitlines():
        stripped = line.strip()
        if not stripped or "::" not in stripped:
            continue
        m = _PATTERN_TEST_ID.search(stripped)
        if m:
            last = m.group(1)
    return last


def tail_lines(output: str, max_lines: int = TIMEOUT_TAIL_LINES) -> str:
    """Return the last `max_lines` lines of `output` (preserving trailing newline when non-empty)."""
    if not output:
        return ""
    lines = output.splitlines()
    kept = lines[-max_lines:]
    return "\n".join(kept) + "\n"


def run_pytest(args: list[str], timeout: int | None = DEFAULT_PYTEST_TIMEOUT) -> tuple[int, str, str]:
    """Execute pytest with given args, return (exit_code, stdout, stderr).

    Forwards SIGINT to the subprocess for clean Ctrl+C handling.
    Uses subprocess with list args (no shell=True) to prevent injection.

    ``timeout`` (#4758): cap in seconds; ``0`` or ``None`` disables the cap.
    On timeout (#4759), returns the tail of what pytest wrote before the kill
    (at least 50 lines) and names the last started test in stderr.
    """
    cmd = [sys.executable, "-m", "pytest"] + args
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    effective_timeout: int | None = None if (timeout is None or timeout == 0) else timeout

    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )

        # Forward SIGINT to subprocess on Unix systems
        original_handler = None
        if hasattr(signal, "SIGINT"):
            def _forward_sigint(signum: int, frame: object) -> None:
                if proc.poll() is None:
                    proc.send_signal(signal.SIGINT)

            original_handler = signal.signal(signal.SIGINT, _forward_sigint)

        try:
            stdout, stderr = proc.communicate(timeout=effective_timeout)
        except subprocess.TimeoutExpired as exc:
            pre_out = _to_text(exc.output)
            pre_err = _to_text(exc.stderr)
            proc.kill()
            post_out, post_err = proc.communicate()
            captured_out = pre_out + _to_text(post_out)
            captured_err = pre_err + _to_text(post_err)
            out_tail = tail_lines(captured_out, TIMEOUT_TAIL_LINES)
            last_test = extract_last_started_test(captured_out)
            err_parts = [f"ERROR: pytest timed out after {effective_timeout} seconds"]
            if last_test:
                err_parts.append(f"Last test started: {last_test}")
            if captured_err.strip():
                err_parts.append(tail_lines(captured_err, TIMEOUT_TAIL_LINES).rstrip("\n"))
            err_msg = "\n".join(err_parts) + "\n"
            alert.alert_operator(
                what="pytest subprocess timed out in test-gate",
                where="tools/test_gate/parser.py:run_pytest",
                cause=err_msg.strip(),
                consequence="killed pytest subprocess and returned exit 1",
            )
            return (1, out_tail, err_msg)
        finally:
            if original_handler is not None:
                signal.signal(signal.SIGINT, original_handler)

        return (proc.returncode, stdout, stderr)

    except FileNotFoundError as exc:
        msg = f"ERROR: pytest not found: {exc}"
        print(msg, file=sys.stderr)
        alert.alert_operator(
            what="pytest executable not found in test-gate",
            where="tools/test_gate/parser.py:run_pytest",
            cause=msg,
            consequence="test-gate returned exit 1",
        )
        return (1, "", msg)


def ensure_verbose_flag(args: list[str]) -> list[str]:
    """Ensure -v flag is present in args for skip detection.

    Returns a new list (does not mutate input). If any verbose flag
    (-v, -vv, -vvv, --verbose) is already present, returns a copy unchanged.
    """
    new_args = list(args)

    for arg in new_args:
        # Check for --verbose long form
        if arg == "--verbose":
            return new_args
        # Check for -v, -vv, -vvv, etc.
        if re.match(r"^-v+$", arg):
            return new_args

    new_args.append("-v")
    return new_args


def parse_skipped_tests(output: str) -> list[SkippedTest]:
    """Parse pytest verbose output for skipped test information.

    Handles two common pytest verbose output formats:
    1. "tests/test_foo.py::test_bar SKIPPED (reason)"
    2. "SKIPPED [N] tests/test_foo.py:line: reason"
    """
    results: list[SkippedTest] = []

    # Pattern 1: inline SKIPPED
    for match in _PATTERN_INLINE.finditer(output):
        test_name = match.group(1)
        reason = match.group(2)
        # Extract file path from test name (before ::)
        file_path = test_name.split("::")[0] if "::" in test_name else test_name
        results.append(
            SkippedTest(
                name=test_name,
                reason=reason,
                line_number=0,
                file_path=file_path,
                is_critical=False,
            )
        )

    # Pattern 2: block SKIPPED
    for match in _PATTERN_BLOCK.finditer(output):
        file_path = match.group(1)
        line_number = int(match.group(2))
        reason = match.group(3)
        test_name = f"{file_path}:{line_number}"
        results.append(
            SkippedTest(
                name=test_name,
                reason=reason,
                line_number=line_number,
                file_path=file_path,
                is_critical=False,
            )
        )

    return results


def detect_critical_tests(tests: list[SkippedTest]) -> list[SkippedTest]:
    """Return new list with is_critical set based on naming conventions.

    A test is marked critical if any CRITICAL_KEYWORDS appear in the
    test name (case-insensitive). Does not mutate input list.
    Tests already marked critical remain critical.
    """
    results: list[SkippedTest] = []
    for test in tests:
        name_lower = test["name"].lower()
        is_critical = test["is_critical"] or any(
            kw in name_lower for kw in CRITICAL_KEYWORDS
        )
        results.append(
            SkippedTest(
                name=test["name"],
                reason=test["reason"],
                line_number=test["line_number"],
                file_path=test["file_path"],
                is_critical=is_critical,
            )
        )
    return results