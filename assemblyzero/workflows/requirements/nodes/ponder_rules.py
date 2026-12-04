"""Auto-fix rules for Ponder Stibbons node.

Issue #307: Mechanical auto-fix rules that correct common LLD formatting
issues without requiring an LLM round-trip.

Each rule is a function that takes (draft, context) and returns
(fixed_draft, list_of_fixes_applied). Rules are deterministic — no LLM calls.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from assemblyzero.core.verdict_schema import is_none_placeholder


@dataclass
class AutoFix:
    """Record of a single auto-fix applied to a draft."""

    rule: str
    description: str
    section: str


def fix_title_issue_number(
    draft: str, ctx: dict[str, Any]
) -> tuple[str, list[AutoFix]]:
    """Fix incorrect issue number in the H1 title.

    Example: `# 199 - Feature Name` -> `# 99 - Feature Name`
    when issue_number=99.
    """
    issue_number = ctx.get("issue_number")
    if issue_number is None:
        return draft, []

    # Match H1 with a number that doesn't match
    pattern = r"^(#\s+)(\d+)(\s*[-—:])"
    match = re.search(pattern, draft, re.MULTILINE)
    if not match:
        return draft, []

    found_number = int(match.group(2))
    if found_number == issue_number:
        return draft, []

    fixed = re.sub(
        pattern,
        rf"\g<1>{issue_number}\3",
        draft,
        count=1,
        flags=re.MULTILINE,
    )
    return fixed, [
        AutoFix(
            rule="title_issue_number",
            description=f"Fixed title issue number: {found_number} -> {issue_number}",
            section="Title",
        )
    ]


def fix_section_heading_format(
    draft: str, ctx: dict[str, Any]
) -> tuple[str, list[AutoFix]]:
    """Normalize section headings to ## N. format.

    Fixes:
    - `### 11` -> `## 11.`
    - `## 11` -> `## 11.` (missing trailing dot)
    - `### 2.1` -> `## 2.1` (wrong heading level for numbered sections)
    """
    fixes: list[AutoFix] = []

    def _fix_heading(m: re.Match) -> str:
        hashes = m.group(1)
        num = m.group(2)

        needs_fix = False
        new_hashes = hashes

        # Subsection like 2.1 should be ###, top-level like 2 should be ##
        is_subsection = "." in num
        expected_hashes = "###" if is_subsection else "##"

        if hashes != expected_hashes:
            new_hashes = expected_hashes
            needs_fix = True

        # Add trailing dot if missing (only for top-level sections)
        trailing = m.group(3)
        if not is_subsection and not trailing.startswith("."):
            trailing = "." + trailing
            needs_fix = True

        if needs_fix:
            fixes.append(
                AutoFix(
                    rule="section_heading_format",
                    description=f"Normalized heading: '{m.group(0).strip()}' -> '{new_hashes} {num}{trailing}'.strip()",
                    section=num,
                )
            )

        return f"{new_hashes} {num}{trailing}"

    # Match section headings like ## N or ### N.N
    fixed = re.sub(
        r"^(#{2,3})\s+(\d+(?:\.\d+)?)(\.?\s)",
        _fix_heading,
        draft,
        flags=re.MULTILINE,
    )

    return fixed, fixes


def fix_trailing_whitespace(
    draft: str, ctx: dict[str, Any]
) -> tuple[str, list[AutoFix]]:
    """Strip trailing whitespace from all lines."""
    lines = draft.split("\n")
    fixed_count = 0
    for i, line in enumerate(lines):
        stripped = line.rstrip()
        if stripped != line:
            lines[i] = stripped
            fixed_count += 1

    if fixed_count == 0:
        return draft, []

    return "\n".join(lines), [
        AutoFix(
            rule="trailing_whitespace",
            description=f"Stripped trailing whitespace from {fixed_count} lines",
            section="*",
        )
    ]


def fix_missing_blank_before_heading(
    draft: str, ctx: dict[str, Any]
) -> tuple[str, list[AutoFix]]:
    """Insert blank line before headings when missing.

    Markdown best practice: headings should have a blank line before them.
    """
    fixes: list[AutoFix] = []
    lines = draft.split("\n")
    result: list[str] = []

    for i, line in enumerate(lines):
        if i > 0 and line.startswith("#") and result and result[-1].strip():
            result.append("")
            fixes.append(
                AutoFix(
                    rule="blank_before_heading",
                    description=f"Inserted blank line before heading at line {i + 1}",
                    section="*",
                )
            )
        result.append(line)

    if not fixes:
        return draft, []

    return "\n".join(result), fixes


def fix_directory_ordering(
    draft: str, ctx: dict[str, Any]
) -> tuple[str, list[AutoFix]]:
    """Sort directory entries before file entries in Section 2.1 table.

    Issue #566: LLD Section 2.1 (Proposed Changes) tables should list
    directory entries before file entries so the structure reads top-down.
    Only applies to LLD workflows.
    """
    if ctx.get("workflow_type") != "lld":
        return draft, []

    # Find Section 2.1. Issue #2990: bounded by real headings, so this rule,
    # which rewrites what it captures, never reaches past the section.
    from assemblyzero.workflows.requirements.nodes.validate_mechanical import (
        section_bounds,
    )

    bounds = section_bounds(draft, "2.1", 3)
    if bounds is None:
        return draft, []

    _heading_start, start, end = bounds
    body = draft[start:end]

    # Parse table rows (skip header row and separator)
    lines = body.split("\n")
    table_header_lines: list[str] = []
    data_rows: list[str] = []
    post_table: list[str] = []
    in_table = False
    past_table = False

    for line in lines:
        if past_table:
            post_table.append(line)
        elif line.strip().startswith("|") and not in_table:
            in_table = True
            table_header_lines.append(line)
        elif in_table and line.strip().startswith("|"):
            # Check if separator row
            if re.match(r"^\s*\|[-| :]+\|\s*$", line):
                table_header_lines.append(line)
            else:
                data_rows.append(line)
        elif in_table and not line.strip().startswith("|"):
            past_table = True
            post_table.append(line)
        else:
            table_header_lines.append(line)

    if not data_rows:
        return draft, []

    # Detect directory rows by checking the change type column
    def _is_directory_row(row: str) -> bool:
        cells = [c.strip() for c in row.split("|")]
        # cells[0] is empty (before first |), cells[-1] is empty (after last |)
        for cell in cells:
            if "directory" in cell.lower():
                return True
        return False

    has_directory = any(_is_directory_row(r) for r in data_rows)
    if not has_directory:
        return draft, []

    # Check if any directory appears after a file
    seen_file = False
    needs_sort = False
    for row in data_rows:
        if _is_directory_row(row):
            if seen_file:
                needs_sort = True
                break
        else:
            seen_file = True

    if not needs_sort:
        return draft, []

    # Stable sort: directories first
    dir_rows = [r for r in data_rows if _is_directory_row(r)]
    file_rows = [r for r in data_rows if not _is_directory_row(r)]
    sorted_rows = dir_rows + file_rows

    # Reconstruct section body
    new_body = "\n".join(table_header_lines + sorted_rows + post_table)

    # Replace in draft
    fixed = draft[:start] + new_body + draft[end:]

    return fixed, [
        AutoFix(
            rule="directory_ordering",
            description=f"Moved {len(dir_rows)} directory entries before {len(file_rows)} file entries in Section 2.1",
            section="2.1",
        )
    ]


_OPEN_QUESTIONS_SECTION = re.compile(
    r"(?:^##?#?[ \t]*Open Questions[ \t]*\n)(.*?)(?=^##|\Z)",
    re.MULTILINE | re.DOTALL,
)
_UNCHECKED_ITEM = re.compile(r"^- \[ \] ?(.*)$", re.MULTILINE)


def fix_none_open_questions(
    draft: str, ctx: dict[str, Any]
) -> tuple[str, list[AutoFix]]:
    """Normalize a "no open questions" checkbox to plain text (#2232).

    The template scaffolds Open Questions as an unchecked box, so a drafter
    with nothing to ask writes ``- [ ] None``. The reviewer reads the meaning
    and approves; finalize reads the form and blocks. In run-issue7-234943 an
    APPROVED draft that had passed mechanical validation and test-plan
    validation at 22/22 was discarded at the last node in the graph over that
    one checkbox.

    Repair happens here, at the earliest mechanical point, in one place. The
    strictness stays in finalize: this rule never checks a box, it removes a
    placeholder that was never a question. A section holding even one real
    question is left completely alone, because "None" beside a real question
    is not an empty state.
    """
    match = _OPEN_QUESTIONS_SECTION.search(draft)
    if not match:
        return draft, []

    section = match.group(1)
    items = _UNCHECKED_ITEM.findall(section)
    if not items:
        return draft, []
    if not all(is_none_placeholder(item) for item in items):
        # At least one real question. Not an empty state; leave it.
        return draft, []

    repaired = _UNCHECKED_ITEM.sub("None.", section, count=1)
    repaired = _UNCHECKED_ITEM.sub("", repaired)
    # Collapse the blank lines the removals leave behind.
    repaired = re.sub(r"\n{3,}", "\n\n", repaired)

    fixed = draft[: match.start(1)] + repaired + draft[match.end(1) :]
    return fixed, [
        AutoFix(
            rule="none_open_questions",
            description=(
                f"Normalized {len(items)} placeholder open-question "
                f"checkbox(es) to plain 'None.'"
            ),
            section="Open Questions",
        )
    ]


# Registry of all auto-fix rules, applied in order
PONDER_RULES = [
    fix_title_issue_number,
    fix_section_heading_format,
    fix_none_open_questions,
    fix_trailing_whitespace,
    fix_missing_blank_before_heading,
    fix_directory_ordering,
]


def apply_all_rules(
    draft: str, ctx: dict[str, Any]
) -> tuple[str, list[AutoFix]]:
    """Apply all Ponder rules in sequence.

    Args:
        draft: The LLD markdown content.
        ctx: Context dict with keys like 'issue_number'.

    Returns:
        Tuple of (fixed_draft, all_fixes_applied).
    """
    all_fixes: list[AutoFix] = []
    current = draft

    for rule in PONDER_RULES:
        current, fixes = rule(current, ctx)
        all_fixes.extend(fixes)

    return current, all_fixes
