"""Runbook template for N8 documentation node.

Issue #93: N8 Documentation Node

Generates operational runbooks for workflow features following AssemblyZero standards.
"""

import logging
import re
import sys
from datetime import datetime
from pathlib import Path

from assemblyzero.workflows.testing.templates.wiki_page import lld_link_target

logger = logging.getLogger(__name__)


def _loud(message: str) -> None:
    """One ERROR line on stderr and in the log (ADR 0236 property 1)."""
    logger.error("[RUNBOOK] %s", message)
    print(f"ERROR [RUNBOOK] {message}", file=sys.stderr, flush=True)


# Shared heading rule for LLD section lookups (#4305): matches 1-6 leading
# '#' markers and an optional section number of any digit width or dotted
# subsection depth (e.g., none, "2.", "10.", "2.2", "3.1.4").
_SECTION_HEADING_PREFIX = r"^#{1,6}\s+(?:\d+(?:\.\d+)*\.?\s+)?"


def _section_pattern(titles: str, *, suffix: str = r"[ \t]*") -> re.Pattern[str]:
    """Build the compiled regex for matching a markdown section and its body."""
    return re.compile(
        rf"{_SECTION_HEADING_PREFIX}(?:{titles}){suffix}\r?\n(.*?)(?=\r?\n#{{1,6}}\s+|\Z)",
        re.DOTALL | re.IGNORECASE | re.MULTILINE,
    )


def extract_procedure_from_lld(lld_content: str) -> list[str]:
    """Extract procedure steps from LLD content.

    Args:
        lld_content: Full LLD markdown content.

    Returns:
        List of procedure steps.
    """
    steps = []

    # Look for Implementation, Procedure, or Steps sections
    patterns = [
        _section_pattern(r"Implementation|Procedure|Steps|Workflow"),
        _section_pattern(r"Step\s+\d+", suffix=r"[^\n]*"),
    ]

    for pattern in patterns:
        matches = pattern.findall(lld_content)
        for match in matches:
            # Extract numbered items or bullet points
            items = re.findall(r"(?:^\d+\.|[-*])\s+(.+?)(?=\n\d+\.|\n[-*]|\n\n|$)", match, re.MULTILINE)
            steps.extend([item.strip() for item in items])

    return steps[:15]  # Limit to 15 steps


def extract_prerequisites_from_lld(lld_content: str) -> list[str]:
    """Extract prerequisites from LLD content.

    Args:
        lld_content: Full LLD markdown content.

    Returns:
        List of prerequisites.
    """
    prereqs = []

    # Look for Prerequisites, Requirements, or Dependencies sections
    pattern = _section_pattern(r"Prerequisites|Dependencies|Requirements")
    match = pattern.search(lld_content)
    if match:
        content = match.group(1)
        items = re.findall(r"[-*]\s+(.+?)(?=\n[-*]|\n\n|$)", content)
        prereqs.extend([item.strip() for item in items[:10]])

    return prereqs


def extract_verification_from_lld(lld_content: str) -> list[str]:
    """Extract verification steps from LLD content.

    Args:
        lld_content: Full LLD markdown content.

    Returns:
        List of verification steps.
    """
    verifications = []

    # Look for Verification, Testing, or Validation sections
    pattern = _section_pattern(r"Verification|Testing|Validation|Test Plan")
    match = pattern.search(lld_content)
    if match:
        content = match.group(1)
        items = re.findall(r"[-*]\s+(.+?)(?=\n[-*]|\n\n|$)", content)
        verifications.extend([item.strip() for item in items[:10]])

    return verifications


def get_next_runbook_number(runbooks_dir: Path) -> int:
    """Get next runbook number from existing files.

    Args:
        runbooks_dir: Path to runbooks directory.

    Returns:
        Next available runbook number.
    """
    if not runbooks_dir.exists():
        return 907  # Start after existing runbooks

    max_num = 906  # Default starting point
    for f in runbooks_dir.glob("*.md"):
        match = re.match(r"^(\d+)-", f.name)
        if match:
            num = int(match.group(1))
            max_num = max(max_num, num)

    return max_num + 1


def generate_runbook(
    feature_name: str,
    lld_content: str,
    issue_number: int,
    repo_root: Path,
    implementation_files: list[str] | None = None,
    lld_path: str = "",
) -> Path:
    """Generate a runbook from LLD content.

    Args:
        feature_name: Name of the feature.
        lld_content: Full LLD markdown content.
        issue_number: GitHub issue number.
        repo_root: Repository root path.
        implementation_files: List of implementation file paths.
        lld_path: The run's LLD, absolute or relative to ``repo_root``
            (#3068). Linked from Related Documents; empty, or outside
            ``repo_root``, writes no LLD line.

    Returns:
        Path to generated runbook.

    Raises:
        ValueError: naming the feature, the issue and every section the LLD
            lacks -- prerequisites, procedure, verification -- after an ERROR
            line, before anything is written (ADR 0236). The template used to
            write invented ones in their place, and the runbook read as
            written from the LLD.
    """
    # Extract content from LLD
    prereqs = extract_prerequisites_from_lld(lld_content)
    steps = extract_procedure_from_lld(lld_content)
    verifications = extract_verification_from_lld(lld_content)
    missing = [
        section for section, found in (
            ("prerequisites", prereqs), ("procedure", steps), ("verification", verifications),
        ) if not found
    ]
    if missing:
        message = (
            f"the runbook for {feature_name} (issue #{issue_number}) cannot be "
            f"written from its LLD: the LLD lists no {', no '.join(missing)} "
            f"(sections searched: Prerequisites/Dependencies/Requirements, "
            f"Implementation/Procedure/Steps/Workflow, "
            f"Verification/Testing/Validation/Test Plan)"
        )
        _loud(message)
        raise ValueError(message)

    runbooks_dir = repo_root / "docs" / "runbooks"
    runbooks_dir.mkdir(parents=True, exist_ok=True)

    # Get next runbook number
    runbook_num = get_next_runbook_number(runbooks_dir)

    # Sanitize feature name for filename
    filename = feature_name.lower().replace(" ", "-").replace("/", "-")
    filename = re.sub(r"[^a-z0-9-]", "", filename)
    # #5015, the wiki page's rule from #3069: collapse runs of hyphens and
    # strip them from the ends; a name with nothing left (a non-Latin or
    # punctuation title) takes extract_feature_name's own fallback,
    # lower-cased like every runbook stem, never "NNNN-.md".
    filename = re.sub(r"-{2,}", "-", filename).strip("-") or f"feature-{issue_number}"
    runbook_path = runbooks_dir / f"{runbook_num:04d}-{filename}.md"

    # Get mermaid diagram if present
    diagram_pattern = r"```mermaid\n(.*?)```"
    diagram_match = re.search(diagram_pattern, lld_content, re.DOTALL)
    diagram = f"```mermaid\n{diagram_match.group(1)}```" if diagram_match else None

    # Build runbook content
    content_parts = [
        f"# {runbook_num:04d} - {feature_name}",
        "",
        "**Category:** Runbook / Operational Procedure",
        "**Version:** 1.0",
        f"**Last Updated:** {datetime.now().strftime('%Y-%m-%d')}",
        "",
        "---",
        "",
        "## Purpose",
        "",
        f"Operational runbook for {feature_name} (Issue #{issue_number}).",
        "",
        "---",
        "",
        "## Prerequisites",
        "",
    ]

    # #3071: the LLD gives no check, so the cell is left empty under a line
    # saying so; it held `verify`, a placeholder written as a command.
    content_parts.append(
        "*The LLD gives no check for these prerequisites; fill in each Check cell.*"
    )
    content_parts.append("")
    content_parts.append("| Requirement | Check |")
    content_parts.append("|-------------|-------|")
    for prereq in prereqs:
        content_parts.append(f"| {prereq} |  |")

    content_parts.extend(["", "---", ""])

    if diagram:
        content_parts.extend([
            "## Architecture",
            "",
            diagram,
            "",
            "---",
            "",
        ])

    content_parts.extend([
        "## Procedure",
        "",
    ])

    for i, step in enumerate(steps, 1):
        content_parts.append(f"### Step {i}: {step[:50]}{'...' if len(step) > 50 else ''}")
        content_parts.append("")
        content_parts.append(step)
        content_parts.append("")

    content_parts.extend(["---", ""])

    content_parts.extend([
        "## Verification",
        "",
    ])

    # #3071: the LLD gives no command or expected result, so both cells are
    # left empty under a line saying so (they held `verify` and Pass), and a
    # check is cut at 60 with "..." only when it was cut (it was cut at 30
    # with "..." always).
    content_parts.append(
        "*The LLD gives no command or expected result for these checks; "
        "fill in each Command and Expected cell.*"
    )
    content_parts.append("")
    content_parts.append("| Check | Command | Expected |")
    content_parts.append("|-------|---------|----------|")
    for verif in verifications:
        text = verif if len(verif) <= 60 else verif[:60] + "..."
        content_parts.append(f"| {text} |  |  |")

    content_parts.extend(["", "---", ""])

    content_parts.extend([
        "## Troubleshooting",
        "",
        "### Common Issues",
        "",
        "*Document common issues and resolutions here.*",
        "",
        "---",
        "",
        "## Related Documents",
        "",
        f"- [Issue #{issue_number}](https://github.com/issues/{issue_number})",
    ])
    lld_target = lld_link_target(lld_path, repo_root, runbooks_dir)
    if lld_target:
        content_parts.append(f"- [LLD-{issue_number:03d}]({lld_target})")
    content_parts.append("")

    if implementation_files:
        content_parts.extend([
            "## Implementation Files",
            "",
        ])
        for f in implementation_files:
            content_parts.append(f"- `{f}`")
        content_parts.append("")

    content_parts.extend([
        "---",
        "",
        "## Revision History",
        "",
        "| Version | Date | Changes |",
        "|---------|------|---------|",
        f"| 1.0 | {datetime.now().strftime('%Y-%m-%d')} | Initial version (auto-generated) |",
        "",
    ])

    runbook_path.write_text("\n".join(content_parts), encoding="utf-8")
    return runbook_path
