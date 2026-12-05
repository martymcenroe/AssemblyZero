#!/usr/bin/env python3
"""
tools/audit_schedule_check.py - Audit Schedule Compliance Check

Enforces audit schedule from the project's audit index (Section 5.1):
- Quarterly audits: Block if > 90 days overdue, warn at 67 days (75%)
- Monthly audits: Block if > 30 days overdue, warn at 22 days (75%)
- Weekly audits: Block if > 7 days overdue, warn at 5 days (75%)
- Per PR / On Event / Ultimate: Skip (handled separately)

Auto-detects project numbering prefix from the audit-index file,
so it works for both AssemblyZero (0xxx) and Aletheia (10xxx).

Reference: Issue #250, #407
"""

import argparse
import re
import sys
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from assemblyzero.core import alert

# Thresholds in days
THRESHOLDS = {
    "quarterly": {"block": 90, "warn": 67},  # 75% of 90
    "monthly": {"block": 30, "warn": 22},    # ~75% of 30
    "weekly": {"block": 7, "warn": 5},        # ~75% of 7
}

# Frequencies we enforce (everything else is skipped)
ENFORCED_FREQUENCIES = {"weekly", "monthly", "quarterly"}


def detect_audit_index(docs_dir: Path) -> tuple[Path | None, int | None, int | None]:
    """
    Find the audit index file and extract the base number.

    Returns (index_path, index_base, pad_length) or (None, None, None).
    Example: 0800-audit-index.md → (path, 800, 4)
             10800-audit-index.md → (path, 10800, 5)
    """
    audits_dir = docs_dir / "audits"
    if not audits_dir.exists():
        return None, None, None

    index_files = list(audits_dir.glob("*audit-index.md"))
    if not index_files:
        return None, None, None

    index_path = index_files[0]
    match = re.match(r"(\d+)-audit-index", index_path.stem)
    if not match:
        return None, None, None

    num_str = match.group(1)
    return index_path, int(num_str), len(num_str)


def parse_frequency_matrix(content: str) -> dict[str, str]:
    """
    Parse Section 5.1 "By Frequency" table from the audit index.

    Expected format:
    | Frequency | Audits |
    |-----------|--------|
    | **Weekly** | 0816, 0828, 0834 |
    | **Monthly** | 0804, 0809, ... |

    Returns dict mapping base audit number (str) to normalized frequency.
    Example: {"0816": "weekly", "0809": "monthly", ...}
    """
    result = {}

    for freq_raw, audit_nums in _matrix_rows(content):
        # Normalize frequency to our enforced categories
        if "weekly" in freq_raw:
            freq = "weekly"
        elif "monthly" in freq_raw:
            freq = "monthly"
        elif "quarterly" in freq_raw:
            freq = "quarterly"
        else:
            # Skip: per pr, continuous, on event, on demand, ultimate
            continue

        for audit_num in audit_nums:
            result[audit_num] = freq

    return result


def _matrix_rows(content: str) -> Iterator[tuple[str, list[str]]]:
    """
    Yield (frequency label, base audit numbers) for every parsed row of the
    Section 5.1 "By Frequency" table, whatever its frequency (#3122).

    The label is lower-cased and unnormalized; the header row yields
    ("frequency", []). A row the row pattern does not match yields nothing.
    """
    # Find Section 5.1 content
    section_match = re.search(r"### 5\.1\s+By Frequency", content)
    if not section_match:
        # Try without subsection numbering
        section_match = re.search(r"## 5\.\s*Frequency", content)
    if not section_match:
        return

    section_content = content[section_match.end():]

    # Stop at next section
    next_section = re.search(r"\n##[# ]", section_content)
    if next_section:
        section_content = section_content[:next_section.start()]

    # Parse table rows: | **Frequency** | audit_list |
    for line in section_content.split("\n"):
        if not line.strip().startswith("|"):
            continue
        if re.match(r"\|\s*-+", line):
            continue

        # Extract frequency name and audit list
        row_match = re.match(
            r"\|\s*\*?\*?([^*|]+?)\*?\*?\s*\|\s*([^|]+)\|",
            line,
        )
        if not row_match:
            continue

        freq_raw = row_match.group(1).strip().lower()
        audits_raw = row_match.group(2).strip()

        # Extract audit numbers (e.g., "0816, 0828*, 0834")
        audit_nums = [m.group(1) for m in re.finditer(r"(\d{3,5})\*?", audits_raw)]
        yield freq_raw, audit_nums


def matrix_audit_numbers(content: str) -> set[str]:
    """Every base audit number in every parsed row of the frequency matrix, enforced or not (#3122)."""
    return {num for _freq, audit_nums in _matrix_rows(content) for num in audit_nums}


def linked_audit_numbers(content: str, index_number: str) -> set[str]:
    """
    The audit numbers the index links to as files in its own folder (#3122).

    A Markdown link target (the text between "](" and the next ")") counts
    when it holds no "/", ends ".md" and its part before the first "-" is all
    digits; that number is kept unless it is the index's own.
    """
    found: set[str] = set()
    pos = content.find("](")
    while pos != -1:
        start = pos + 2
        end = content.find(")", start)
        if end == -1:
            break
        target = content[start:end]
        number = target.split("-", 1)[0]
        if (
            "/" not in target
            and target.endswith(".md")
            and number.isascii()
            and number.isdigit()
            and number != index_number
        ):
            found.add(number)
        pos = content.find("](", end + 1)
    return found


def to_project_number(base_num: str, index_base: int, pad_len: int) -> str:
    """
    Convert a base audit number to a project-specific file number.

    For AssemblyZero (index_base=800, pad=4):
      0809 → offset 9 → 800+9=809 → "0809"
    For Aletheia (index_base=10800, pad=5):
      0809 → offset 9 → 10800+9=10809 → "10809"
    """
    # The base in the frequency table is always 08xx format
    offset = int(base_num) - 800
    return str(index_base + offset).zfill(pad_len)


def get_latest_audit_date(content: str, *, source_name: str = "<string>") -> datetime | None:
    """
    Extract the most recent audit date from the audit record table.

    Expected format:
    | Date | Auditor | Findings Summary | Issues Created |
    |------|---------|------------------|----------------|
    | 2026-01-10 | Claude Opus 4.5 | PASS: ... | None |
    """
    audit_record_match = re.search(r"## \d+\.\s*Audit Record", content)
    if not audit_record_match:
        return None

    section_content = content[audit_record_match.end():]

    next_section = re.search(r"\n## ", section_content)
    if next_section:
        section_content = section_content[:next_section.start()]

    dates = []
    in_table = False

    for line in section_content.strip().split("\n"):
        if not line.strip().startswith("|"):
            continue

        if re.match(r"\|\s*-+", line):
            in_table = True
            continue

        if not in_table:
            continue

        cells = [c.strip() for c in line.split("|")]
        cells = [c for c in cells if c]

        if len(cells) >= 1:
            try:
                date = datetime.strptime(cells[0], "%Y-%m-%d")
                dates.append(date)
            except ValueError as exc:
                raise ValueError(
                    f"unparseable audit date {cells[0]!r} in {source_name} row: {line.strip()}"
                ) from exc

    return max(dates) if dates else None


def check_audit_schedule(
    project_num: str,
    frequency: str,
    file_path: Path,
    today: datetime,
) -> dict:
    """
    Check if an audit is overdue.

    Returns dict with:
    - status: "ok", "warn", "block"
    - days_since: days since last audit
    - threshold: applicable threshold
    - frequency: weekly/monthly/quarterly
    """
    try:
        content = file_path.read_text(encoding="utf-8")
    except OSError as exc:
        reason = f"cannot read file {file_path}: {type(exc).__name__}: {exc}"
        print(f"ERROR: {reason}", file=sys.stderr)
        alert.alert_operator(
            what=f"audit schedule file unreadable ({project_num})",
            where="tools/audit_schedule_check.py:check_audit_schedule",
            cause=reason,
            consequence="audit marked blocked",
        )
        return {"status": "block", "reason": reason, "alerted": True}

    last_audit = get_latest_audit_date(content, source_name=str(file_path))
    if not last_audit:
        reason = f"no parseable audit date in {file_path}"
        print(f"ERROR: {reason}", file=sys.stderr)
        alert.alert_operator(
            what=f"audit file has no parseable audit date ({project_num})",
            where="tools/audit_schedule_check.py:check_audit_schedule",
            cause=reason,
            consequence="audit marked blocked",
        )
        return {
            "status": "block",
            "reason": reason,
            "frequency": frequency,
            "days_since": None,
            "alerted": True,
        }

    days_since = (today - last_audit).days
    thresholds = THRESHOLDS[frequency]

    if days_since > thresholds["block"]:
        return {
            "status": "block",
            "days_since": days_since,
            "threshold": thresholds["block"],
            "frequency": frequency,
            "last_audit": last_audit.strftime("%Y-%m-%d"),
        }
    elif days_since > thresholds["warn"]:
        return {
            "status": "warn",
            "days_since": days_since,
            "threshold": thresholds["block"],
            "frequency": frequency,
            "last_audit": last_audit.strftime("%Y-%m-%d"),
        }
    else:
        return {
            "status": "ok",
            "days_since": days_since,
            "frequency": frequency,
            "last_audit": last_audit.strftime("%Y-%m-%d"),
        }


def main(argv: list[str] | None = None) -> int:
    """Run audit schedule compliance check."""
    parser = argparse.ArgumentParser(description="Audit schedule compliance check")
    parser.add_argument("--root", type=Path, default=Path.cwd(),
                        help="Repository root holding docs/ (default: the working directory)")
    args = parser.parse_args([] if argv is None else argv)
    root = args.root.absolute()

    print("=== Audit Schedule Compliance Check ===")

    try:
        docs_dir = root / "docs"
        if not docs_dir.exists():
            cause = f"docs/ directory missing in {root}"
            print(f"ERROR: {cause}", file=sys.stderr)
            alert.alert_operator(
                what="audit schedule check missing docs/ directory",
                where="tools/audit_schedule_check.py:main",
                cause=cause,
                consequence="schedule check failed with exit 1",
            )
            return 1

        # Auto-detect project numbering
        index_path, index_base, pad_len = detect_audit_index(docs_dir)
        if not index_path or index_base is None or pad_len is None:
            cause = f"audit index file missing or misnamed under {docs_dir / 'audits'}"
            print(f"ERROR: {cause}", file=sys.stderr)
            alert.alert_operator(
                what="audit schedule check missing audit index",
                where="tools/audit_schedule_check.py:main",
                cause=cause,
                consequence="schedule check failed with exit 1",
            )
            return 1

        print(f"  Index: {index_path.name} (base: {index_base})")

        # Parse frequency mapping from the index
        content = index_path.read_text(encoding="utf-8")
        freq_map = parse_frequency_matrix(content)

        if not freq_map:
            cause = f"frequency matrix missing or unparseable in {index_path}"
            print(f"ERROR: {cause}", file=sys.stderr)
            alert.alert_operator(
                what="audit schedule check missing frequency matrix",
                where="tools/audit_schedule_check.py:main",
                cause=cause,
                consequence="schedule check failed with exit 1",
            )
            return 1

        # #3122: the matrix's audits, every row enforced or not, must be the
        # audit files the index links to, so a row the parse drops fails here
        # instead of leaving its audits unchecked.
        matrix_nums = {
            to_project_number(n, index_base, pad_len) for n in matrix_audit_numbers(content)
        }
        linked_nums = linked_audit_numbers(content, index_path.stem.split("-")[0])
        if matrix_nums != linked_nums:
            only_matrix = ", ".join(sorted(matrix_nums - linked_nums)) or "none"
            only_linked = ", ".join(sorted(linked_nums - matrix_nums)) or "none"
            cause = (
                f"frequency matrix and audit links disagree in {index_path}: "
                f"{len(matrix_nums)} audit(s) in the matrix, {len(linked_nums)} linked; "
                f"in the matrix only: {only_matrix}; linked only: {only_linked}"
            )
            print(f"ERROR: {cause}", file=sys.stderr)
            alert.alert_operator(
                what="audit schedule check matrix and index links disagree",
                where="tools/audit_schedule_check.py:main",
                cause=cause,
                consequence="schedule check did not run; exited 1",
            )
            return 1

        print(f"  Matrix audits: {len(matrix_nums)} (all linked from the index)")
        print(f"  Scheduled audits: {len(freq_map)}")

        today = datetime.now()
        blocks = []
        warns = []
        oks = []

        audits_dir = docs_dir / "audits"

        for base_num, frequency in sorted(freq_map.items()):
            project_num = to_project_number(base_num, index_base, pad_len)

            # Find the audit file
            pattern = f"{project_num}-audit-*.md"
            matches = list(audits_dir.glob(pattern))

            if not matches:
                # Try alternate patterns (e.g., horizon scanning, meta-audit)
                alt_pattern = f"{project_num}-*.md"
                matches = list(audits_dir.glob(alt_pattern))

            if not matches:
                reason = f"audit file not found (pattern: {pattern})"
                print(f"ERROR: {project_num}: {reason}", file=sys.stderr)
                blocks.append({
                    "audit": project_num,
                    "base": base_num,
                    "status": "block",
                    "reason": reason,
                })
                continue

            file_path = matches[0]
            result = check_audit_schedule(project_num, frequency, file_path, today)
            result["audit"] = project_num
            result["base"] = base_num
            result["file"] = file_path.name

            if result["status"] == "block":
                blocks.append(result)
            elif result["status"] == "warn":
                warns.append(result)
            elif result["status"] == "ok":
                oks.append(result)

        # Print results
        print(f"\n  Today: {today.strftime('%Y-%m-%d')}")
        print(f"  Checked: {len(freq_map)} scheduled audits\n")

        if oks:
            print("  OK:")
            for item in oks:
                print(f"    {item['audit']} ({item['frequency']}): "
                      f"last run {item['last_audit']} ({item['days_since']}d ago)")

        if warns:
            print("\n  WARNING (approaching deadline or needs attention):")
            for item in warns:
                if item.get("days_since") is not None:
                    days_left = item["threshold"] - item["days_since"]
                    print(f"    {item['audit']} ({item['frequency']}): "
                          f"last run {item['last_audit']} ({item['days_since']}d ago) - "
                          f"{days_left}d until overdue")
                else:
                    print(f"    {item['audit']} ({item['frequency']}): "
                          f"{item.get('reason', 'needs attention')}")

        if blocks:
            print("\n  BLOCKED (overdue or missing):", file=sys.stderr)
            for item in blocks:
                days_since_val = item.get("days_since")
                threshold_val = item.get("threshold")
                if isinstance(days_since_val, int) and isinstance(threshold_val, int):
                    overdue = days_since_val - threshold_val
                    print(f"    {item['audit']} ({item['frequency']}): "
                          f"last run {item['last_audit']} ({days_since_val}d ago) - "
                          f"{overdue}d OVERDUE", file=sys.stderr)
                else:
                    print(f"    {item['audit']}: {item.get('reason', 'unknown error')}", file=sys.stderr)

        print()

        if blocks:
            summary = f"{len(blocks)} audit(s) blocked/overdue"
            print(f"ERROR: FAILED: {summary}. Run these audits before merging.", file=sys.stderr)
            print("See audit index Section 5 for audit schedule requirements.", file=sys.stderr)
            unalerted = [b for b in blocks if not b.get("alerted")]
            if unalerted:
                alert.alert_operator(
                    what="audit schedule check failed",
                    where="tools/audit_schedule_check.py:main",
                    cause=", ".join(f"{b['audit']}: {b.get('reason', 'overdue')}" for b in unalerted),
                    consequence="schedule check exited 1",
                )
            return 1

        if warns:
            print(f"PASSED with {len(warns)} warning(s). Consider running these audits soon.")
        else:
            print("=== AUDIT SCHEDULE CHECK PASSED ===")

        return 0
    except Exception as exc:  # noqa: BLE001
        cause = f"{type(exc).__name__}: {exc}"
        print(f"ERROR: audit schedule check failed: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="audit schedule check failed",
            where="tools/audit_schedule_check.py:main",
            cause=cause,
            consequence="schedule check aborted with exit 1",
        )
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
