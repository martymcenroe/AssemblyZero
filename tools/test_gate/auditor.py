"""Audit block detection and validation.

Issue #225: Hard gate wrapper for skipped test enforcement.
"""

from __future__ import annotations

import fnmatch
import re
import sys
from datetime import date, datetime
from pathlib import Path

from assemblyzero.core import alert
from tools.test_gate.models import AuditBlock, AuditEntry, SkippedTest

# Sentinel markers for audit blocks
_AUDIT_START = "<!-- SKIPPED TEST AUDIT -->"
_AUDIT_END = "<!-- END SKIPPED TEST AUDIT -->"

# The documented Status values, and the two that pass a critical skip (#4924)
STATUSES = ("VERIFIED", "UNVERIFIED", "EXPECTED")
VERDICTS = ("VERIFIED", "EXPECTED")

# Regex for parsing a markdown table row (pipe-delimited)
_TABLE_ROW = re.compile(
    r"^\|\s*(.+?)\s*\|\s*(.+?)\s*\|\s*(.+?)\s*\|\s*(.+?)\s*\|\s*(.*?)\s*\|$"
)


def find_audit_block(
    output: str, audit_file: Path | None = None
) -> AuditBlock | None:
    """Locate and parse SKIPPED TEST AUDIT block from file or output.

    Search order:
    1. audit_file parameter (if provided and exists)
    2. .skip-audit.md in current directory
    3. stdout output

    Returns None if no audit block found anywhere.
    """
    # 1. Explicit audit file
    if audit_file is not None:
        if not audit_file.is_file():
            msg = f"ERROR: explicit audit file does not exist: {audit_file}"
            print(msg, file=sys.stderr)
            alert.alert_operator(
                what="Explicit test-gate audit file not found",
                where="tools/test_gate/auditor.py:find_audit_block",
                cause=msg,
                consequence="refused to fall through to default audit sources; raised FileNotFoundError",
            )
            raise FileNotFoundError(msg)
        content = audit_file.read_text(encoding="utf-8")
        block = _extract_audit_text(content)
        if block is not None:
            return parse_audit_block(block, source="file")
        return None

    # 2. Default .skip-audit.md
    default_path = Path(".skip-audit.md")
    if default_path.is_file():
        content = default_path.read_text(encoding="utf-8")
        block = _extract_audit_text(content)
        if block is not None:
            return parse_audit_block(block, source="file")

    # 3. stdout
    block = _extract_audit_text(output)
    if block is not None:
        return parse_audit_block(block, source="stdout")

    return None


def _extract_audit_text(text: str) -> str | None:
    """Extract raw audit block text between sentinel markers.

    Returns None if markers not found or block is malformed.
    """
    start_idx = text.find(_AUDIT_START)
    if start_idx == -1:
        return None

    end_idx = text.find(_AUDIT_END, start_idx)
    if end_idx == -1:
        msg = "ERROR: Found SKIPPED TEST AUDIT start marker but no end marker."
        print(msg, file=sys.stderr)
        alert.alert_operator(
            what="Malformed SKIPPED TEST AUDIT block (missing end marker)",
            where="tools/test_gate/auditor.py:_extract_audit_text",
            cause=msg,
            consequence="audit block rejected; skipped tests will fail closed as unaudited",
        )
        return None

    return text[start_idx : end_idx + len(_AUDIT_END)]


def parse_audit_block(raw_block: str, source: str = "unknown") -> AuditBlock:
    """Parse raw audit block text into structured AuditBlock.

    Expects markdown table format:
    | Test | Status | Justification | Owner | Expires |
    |------|--------|---------------|-------|---------|
    | pattern | VERIFIED | reason | owner | date |
    """
    entries: list[AuditEntry] = []

    lines = raw_block.strip().splitlines()
    header_seen = False
    separator_seen = False

    for line in lines:
        stripped = line.strip()

        # Skip sentinel markers
        if stripped.startswith("<!--"):
            continue

        # Skip empty lines
        if not stripped:
            continue

        # Detect header row (contains "Test" and "Status")
        if not header_seen and "Test" in stripped and "Status" in stripped:
            header_seen = True
            continue

        # Detect separator row (all dashes and pipes)
        if header_seen and not separator_seen and re.match(r"^[\|\s\-:]+$", stripped):
            separator_seen = True
            continue

        # Parse data rows
        if header_seen and separator_seen:
            match = _TABLE_ROW.match(stripped)
            if not match:
                msg = f"ERROR: malformed SKIPPED TEST AUDIT table row: {stripped!r}"
                print(msg, file=sys.stderr)
                alert.alert_operator(
                    what="Malformed table row in SKIPPED TEST AUDIT block",
                    where="tools/test_gate/auditor.py:parse_audit_block",
                    cause=msg,
                    consequence="refused to drop malformed audit row; raised ValueError",
                )
                raise ValueError(msg)
            test_pattern = match.group(1).strip()
            status = match.group(2).strip().upper()
            justification = match.group(3).strip()
            owner = match.group(4).strip()
            expires_raw = match.group(5).strip()
            expires = expires_raw if expires_raw else None
            if expires is not None:
                # #3251: a date the gate cannot read is not evidence the entry is current.
                try:
                    date.fromisoformat(expires)
                except ValueError as exc:
                    msg = (
                        f"ERROR: SKIPPED TEST AUDIT entry {test_pattern!r} has an "
                        f"Expires value that is not an ISO date (YYYY-MM-DD): {expires!r}"
                    )
                    print(msg, file=sys.stderr)
                    alert.alert_operator(
                        what="Unreadable Expires date in SKIPPED TEST AUDIT block",
                        where="tools/test_gate/auditor.py:parse_audit_block",
                        cause=msg,
                        consequence="refused the audit block; raised ValueError",
                    )
                    raise ValueError(msg) from exc

            entries.append(
                AuditEntry(
                    test_pattern=test_pattern,
                    status=status,
                    justification=justification,
                    owner=owner,
                    expires=expires,
                )
            )

    return AuditBlock(
        entries=entries,
        raw_text=raw_block,
        source=source,
    )


def entry_lapsed(entry: AuditEntry, today: date) -> bool:
    """Whether an audit entry's Expires date has passed (#3251).

    The date is the last day the justification is accepted. An entry with no
    date does not lapse. A date that is not ISO raises ValueError.
    """
    expires = entry["expires"]
    if expires is None:
        return False
    return date.fromisoformat(expires) < today


def validate_audit(
    skipped: list[SkippedTest],
    audit: AuditBlock | None,
    today: date | None = None,
) -> tuple[list[SkippedTest], list[SkippedTest]]:
    """Validate skipped tests against audit block.

    Returns (unaudited_tests, unverified_critical_tests).
    - unaudited: skipped tests with no matching audit entry, or whose matching
      entry's Expires date has passed (#3251); each lapse is named on stderr
    - unverified_critical: critical tests whose matched entry's Status is not
      a verdict (VERIFIED or EXPECTED); a Status outside STATUSES is named on
      stderr (#4924)

    ``today`` defaults to the local date.
    """
    if audit is None:
        return (list(skipped), [])

    if today is None:
        today = datetime.now().astimezone().date()

    unaudited: list[SkippedTest] = []
    unverified_critical: list[SkippedTest] = []

    for test in skipped:
        matched_entry: AuditEntry | None = None
        for entry in audit["entries"]:
            if match_test_to_audit(test, entry):
                matched_entry = entry
                break

        if matched_entry is None:
            unaudited.append(test)
        elif entry_lapsed(matched_entry, today):
            print(
                f"ERROR: audit entry {matched_entry['test_pattern']!r} for "
                f"{test['name']} expired on {matched_entry['expires']}; "
                f"the skip counts as unaudited until the entry is reviewed",
                file=sys.stderr,
            )
            unaudited.append(test)
        elif test["is_critical"] and matched_entry["status"] not in VERDICTS:
            # #4924: only a verdict passes a critical skip; TODO, a typo, a
            # blank cell or any other word counts as unverified, and is named.
            if matched_entry["status"] not in STATUSES:
                print(
                    f"ERROR: audit entry {matched_entry['test_pattern']!r} for "
                    f"{test['name']} has Status {matched_entry['status']!r}, "
                    f"which is not one of {', '.join(STATUSES)}; the critical "
                    f"skip counts as unverified",
                    file=sys.stderr,
                )
            unverified_critical.append(test)

    return (unaudited, unverified_critical)


def match_test_to_audit(test: SkippedTest, entry: AuditEntry) -> bool:
    """Check if a test matches an audit entry pattern.

    Supports:
    - Exact match: "tests/test_foo.py::test_bar"
    - Glob patterns with fnmatch: "tests/test_foo.py::test_*"
    - Directory patterns: "tests/unit/*"
    """
    pattern = entry["test_pattern"]
    test_name = test["name"]

    if not pattern:
        return False

    # Exact match first (fast path)
    if test_name == pattern:
        return True

    # Glob match
    return fnmatch.fnmatch(test_name, pattern)