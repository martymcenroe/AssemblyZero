#!/usr/bin/env python3
"""
assemblyzero-harvest.py - Cross-Project Pattern Discovery

Scans registered child projects to find patterns that should potentially
be promoted to AssemblyZero. Part of the bidirectional sync architecture (ADR 0206).

Usage:
    poetry run python tools/assemblyzero-harvest.py [--project NAME] [--format json|markdown] [--verbose]

Examples:
    poetry run python tools/assemblyzero-harvest.py                    # Scan all projects
    poetry run python tools/assemblyzero-harvest.py --project Talos    # Scan only Talos
    poetry run python tools/assemblyzero-harvest.py --format json      # Output as JSON

Exit status:
    0  the scan completed, whether or not it found candidates
    1  the scan could not run; the ERROR line on stderr says why
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
_TOOLS_DIR = Path(__file__).resolve().parent
for _p in (str(_REPO_ROOT), str(_TOOLS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from assemblyzero.core import alert
from assemblyzero.core.projects_root import locate_repo, projects_roots, spellings
from assemblyzero.utils.shell import run_command


class _AlertedHarvestError(RuntimeError):
    """Harvest failure that has already logged ERROR and alerted the operator (#4645)."""


# AssemblyZero root (where this script lives)
ASSEMBLYZERO_ROOT = Path(__file__).parent.parent.resolve()
REGISTRY_PATH = ASSEMBLYZERO_ROOT / ".claude" / "project-registry.json"


@dataclass
class PromotionCandidate:
    """A pattern found in a child project that may warrant promotion to AssemblyZero."""
    category: str           # commands, tools, templates, permissions, claude_md
    name: str               # File or pattern name
    project: str            # Which project it was found in
    path: str               # Full path to the artifact
    reason: str             # Why this is a promotion candidate
    priority: str = "medium"  # low, medium, high
    already_in_assemblyzero: bool = False
    convergent: bool = False  # Found in multiple projects


@dataclass
class HarvestReport:
    """Full harvest report for one or more projects."""
    timestamp: str
    assemblyzero_commit: str
    projects_scanned: list
    candidates: list = field(default_factory=list)
    summary: dict = field(default_factory=dict)


def load_registry() -> dict:
    """Load the project registry."""
    if not REGISTRY_PATH.exists():
        cause = f"Project registry not found at {REGISTRY_PATH}"
        print(f"ERROR: {cause}", file=sys.stderr)
        print("Create it first or run: assemblyzero-generate.py --init-registry", file=sys.stderr)
        alert.alert_operator(
            what="assemblyzero-harvest missing project registry",
            where="tools/assemblyzero-harvest.py:load_registry",
            cause=cause,
            consequence="harvest aborted with exit 1",
        )
        sys.exit(1)

    try:
        with open(REGISTRY_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError) as exc:
        cause = f"Invalid or unreadable project registry {REGISTRY_PATH}: {type(exc).__name__}: {exc}"
        print(f"ERROR: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="assemblyzero-harvest invalid project registry",
            where="tools/assemblyzero-harvest.py:load_registry",
            cause=cause,
            consequence="harvest aborted with exit 1",
        )
        sys.exit(1)


def get_assemblyzero_commands() -> set:
    """Get set of command names in AssemblyZero."""
    commands_dir = ASSEMBLYZERO_ROOT / ".claude" / "commands"
    if not commands_dir.exists():
        raise FileNotFoundError(f"AssemblyZero commands baseline directory missing: {commands_dir}")
    return {f.stem for f in commands_dir.glob("*.md")}


def get_assemblyzero_tools() -> set:
    """Get set of tool names in AssemblyZero."""
    tools_dir = ASSEMBLYZERO_ROOT / ".claude" / "tools"
    if not tools_dir.exists():
        raise FileNotFoundError(f"AssemblyZero tools baseline directory missing: {tools_dir}")
    # Include both shell scripts and other tools
    tools = set()
    for pattern in ["*.sh", "*.py", "*.js"]:
        tools.update(f.name for f in tools_dir.glob(pattern))
    return tools


def get_assemblyzero_templates() -> set:
    """Get set of template directories/patterns in AssemblyZero."""
    templates_dir = ASSEMBLYZERO_ROOT / ".claude" / "templates"
    if not templates_dir.exists():
        raise FileNotFoundError(f"AssemblyZero templates baseline directory missing: {templates_dir}")
    # Get subdirectory names (e.g., gemini-prompts)
    return {d.name for d in templates_dir.iterdir() if d.is_dir()}


def read_assemblyzero_commit(root: Path) -> str:
    """Return the commit the AssemblyZero checkout at ``root`` stands on (#3106).

    The report stamps this so it says which AssemblyZero it compared against.
    Raises RuntimeError when git cannot read the commit.
    """
    result = run_command(["git", "-C", str(root), "rev-parse", "HEAD"], timeout=30)
    if result.returncode != 0:
        raise RuntimeError(
            f"cannot read the AssemblyZero commit at {root}: git rev-parse HEAD "
            f"exited {result.returncode}: {result.stderr.strip()}"
        )
    return result.stdout.strip()


def scan_project_commands(project_path: Path, project_name: str, assemblyzero_commands: set) -> list:
    """Find commands in project that don't exist in AssemblyZero."""
    candidates = []
    commands_dir = project_path / ".claude" / "commands"

    if not commands_dir.exists():
        return candidates

    for cmd_file in commands_dir.glob("*.md"):
        cmd_name = cmd_file.stem
        if cmd_name not in assemblyzero_commands:
            candidates.append(PromotionCandidate(
                category="commands",
                name=cmd_name,
                project=project_name,
                path=str(cmd_file),
                reason=f"Command '{cmd_name}' exists in {project_name} but not in AssemblyZero",
                priority="high"  # Commands are high value
            ))

    return candidates


def scan_project_tools(project_path: Path, project_name: str, assemblyzero_tools: set) -> list:
    """Find tools in project .claude/tools that don't exist in AssemblyZero."""
    candidates = []
    tools_dir = project_path / ".claude" / "tools"

    if not tools_dir.exists():
        return candidates

    for tool_file in tools_dir.iterdir():
        if tool_file.is_file():
            tool_name = tool_file.name
            if tool_name not in assemblyzero_tools:
                # Generic means the file names the project nowhere: a mention in a
                # comment or docstring still marks a project-specific tool (#3105)
                try:
                    content = tool_file.read_text(encoding="utf-8")
                except UnicodeDecodeError as exc:
                    raise ValueError(
                        f"undecodable UTF-8 bytes in tool file {tool_file}: {exc}"
                    ) from exc
                is_generic = project_name.lower() not in content.lower()

                priority = "high" if is_generic else "medium"
                reason = f"Tool '{tool_name}' exists in {project_name} but not in AssemblyZero"
                if not is_generic:
                    reason += f" (contains {project_name}-specific references)"

                candidates.append(PromotionCandidate(
                    category="tools",
                    name=tool_name,
                    project=project_name,
                    path=str(tool_file),
                    reason=reason,
                    priority=priority
                ))

    return candidates


def scan_project_templates(project_path: Path, project_name: str, assemblyzero_templates: set) -> list:
    """Find template directories/prompts in project that don't exist in AssemblyZero."""
    candidates = []
    claude_dir = project_path / ".claude"

    if not claude_dir.exists():
        return candidates

    # Look for directories that might be templates (e.g., gemini-prompts, hooks)
    skip_dirs = {"commands", "tools", "templates"}  # Standard dirs

    for item in claude_dir.iterdir():
        if item.is_dir() and item.name not in skip_dirs and item.name not in assemblyzero_templates:
            # Count files in directory
            files = list(item.glob("*"))
            file_count = len([f for f in files if f.is_file()])

            if file_count > 0:
                candidates.append(PromotionCandidate(
                    category="templates",
                    name=item.name,
                    project=project_name,
                    path=str(item),
                    reason=f"Template directory '{item.name}' ({file_count} files) exists in {project_name} but not in AssemblyZero",
                    priority="medium"
                ))

    return candidates


def scan_project_permissions(project_path: Path, project_name: str) -> list:
    """Find permission patterns in project that might be generic."""
    candidates = []
    settings_file = project_path / ".claude" / "settings.local.json"

    if not settings_file.exists():
        return candidates

    try:
        with open(settings_file, encoding="utf-8") as f:
            settings = json.load(f)
    except (json.JSONDecodeError, OSError) as exc:
        cause = f"{project_name}: unreadable settings {settings_file}: {type(exc).__name__}: {exc}"
        print(f"ERROR: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="assemblyzero-harvest unreadable project settings",
            where="tools/assemblyzero-harvest.py:scan_project_permissions",
            cause=cause,
            consequence="harvest aborted",
        )
        raise _AlertedHarvestError(cause) from exc

    # Check for allow patterns that look generic
    allow_patterns = settings.get("permissions", {}).get("allow", [])

    # Load AssemblyZero base permissions for comparison
    assemblyzero_settings = ASSEMBLYZERO_ROOT / ".claude" / "settings.local.json"
    assemblyzero_allow = set()
    if assemblyzero_settings.exists():
        try:
            with open(assemblyzero_settings, encoding="utf-8") as f:
                assemblyzero_data = json.load(f)
                assemblyzero_allow = set(assemblyzero_data.get("permissions", {}).get("allow", []))
        except (json.JSONDecodeError, OSError) as exc:
            raise RuntimeError(
                f"unreadable AssemblyZero baseline settings {assemblyzero_settings}: "
                f"{type(exc).__name__}: {exc}"
            ) from exc

    root_prefixes: set[str] = set()
    for root in projects_roots():
        sp = spellings(root)
        root_prefixes.update((sp["wsl"], sp["git_bash"], sp["windows"]))

    for pattern in allow_patterns:
        if pattern not in assemblyzero_allow:
            is_generic = project_name.lower() not in pattern.lower() and not any(
                prefix in pattern for prefix in root_prefixes
            )

            if is_generic:
                candidates.append(PromotionCandidate(
                    category="permissions",
                    name=pattern,
                    project=project_name,
                    path=str(settings_file),
                    reason=f"Permission pattern '{pattern}' may be generic enough for AssemblyZero",
                    priority="low"
                ))

    return candidates


def scan_claude_md(project_path: Path, project_name: str) -> list:
    """Check for CLAUDE.md sections that duplicate AssemblyZero content."""
    candidates = []
    project_claude = project_path / "CLAUDE.md"
    assemblyzero_claude = ASSEMBLYZERO_ROOT / "CLAUDE.md"

    if not project_claude.exists() or not assemblyzero_claude.exists():
        return candidates

    try:
        project_content = project_claude.read_text(encoding="utf-8")
        assemblyzero_content = assemblyzero_claude.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        cause = f"{project_name}: failed reading CLAUDE.md ({project_claude} / {assemblyzero_claude}): {type(exc).__name__}: {exc}"
        print(f"ERROR: {cause}", file=sys.stderr)
        raise RuntimeError(cause) from exc

    # Look for duplicate sections (simple line-based detection)
    # More sophisticated: parse markdown headers and compare sections
    project_lines = {
        line.strip()
        for line in project_content.split("\n")
        if line.strip() and not line.startswith("#")
    }
    assemblyzero_lines = {
        line.strip()
        for line in assemblyzero_content.split("\n")
        if line.strip() and not line.startswith("#")
    }

    # Find significant duplicates (lines > 50 chars that appear in both)
    duplicates = [line for line in project_lines & assemblyzero_lines if len(line) > 50]

    if len(duplicates) > 5:  # Threshold for "significant duplication"
        candidates.append(PromotionCandidate(
            category="claude_md",
            name="CLAUDE.md duplication",
            project=project_name,
            path=str(project_claude),
            reason=f"CLAUDE.md has {len(duplicates)} lines duplicating AssemblyZero content - consider trimming",
            priority="low"
        ))

    return candidates


def detect_convergent_evolution(all_candidates: list) -> list:
    """Find patterns that appear in multiple projects (convergent evolution)."""
    # Group by category + name
    pattern_projects = {}
    for c in all_candidates:
        key = (c.category, c.name)
        if key not in pattern_projects:
            pattern_projects[key] = []
        pattern_projects[key].append(c.project)

    # Mark convergent patterns
    for c in all_candidates:
        key = (c.category, c.name)
        if len(pattern_projects[key]) > 1:
            c.convergent = True
            c.priority = "high"  # Convergent patterns are high priority
            c.reason += f" [CONVERGENT: found in {', '.join(pattern_projects[key])}]"

    return all_candidates


def resolve_project_path(
    project: dict, *, roots: list[Path] | None = None
) -> Path:
    """Resolve a project-registry entry across all configured Projects roots (#4774).

    Sibling entries written as ``"../<name>"`` in ``.claude/project-registry.json``
    are located across every root via ``locate_repo`` so a repository moved to a
    second root is found there and a name held under two roots is refused.
    Explicit absolute or non-sibling paths resolve relative to ``ASSEMBLYZERO_ROOT``.
    """
    raw = str(project["path"]).replace("\\", "/")
    if raw.startswith("../") and "/" not in raw[3:]:
        sibling_name = raw[3:] or project["name"]
        return locate_repo(sibling_name, roots=roots).resolve()
    return (ASSEMBLYZERO_ROOT / project["path"]).resolve()


def harvest_project(
    project: dict, verbose: bool = False, *, roots: list[Path] | None = None
) -> list:
    """Harvest promotion candidates from a single project."""
    project_name = project["name"]
    project_path = resolve_project_path(project, roots=roots)

    if not project_path.exists():
        cause = f"registered active project {project_name} path does not exist: {project_path}"
        print(f"ERROR: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="assemblyzero-harvest missing active project path",
            where="tools/assemblyzero-harvest.py:harvest_project",
            cause=cause,
            consequence="harvest aborted with exit 1",
        )
        raise _AlertedHarvestError(cause)

    if verbose:
        print(f"  Scanning {project_name}...", file=sys.stderr)

    # Get AssemblyZero baselines
    assemblyzero_commands = get_assemblyzero_commands()
    assemblyzero_tools = get_assemblyzero_tools()
    assemblyzero_templates = get_assemblyzero_templates()

    candidates = []

    # Scan each category
    candidates.extend(scan_project_commands(project_path, project_name, assemblyzero_commands))
    candidates.extend(scan_project_tools(project_path, project_name, assemblyzero_tools))
    candidates.extend(scan_project_templates(project_path, project_name, assemblyzero_templates))
    candidates.extend(scan_project_permissions(project_path, project_name))
    candidates.extend(scan_claude_md(project_path, project_name))

    if verbose:
        print(f"    Found {len(candidates)} candidates", file=sys.stderr)

    return candidates


def format_markdown(report: HarvestReport, candidates: list) -> str:
    """Format report as markdown.

    Args:
        report: The harvest report (with dict candidates for JSON serialization)
        candidates: Original PromotionCandidate objects (for attribute access)
    """
    lines = [
        "# AssemblyZero Harvest Report",
        "",
        f"**Generated:** {report.timestamp}",
        f"**AssemblyZero Commit:** {report.assemblyzero_commit}",
        f"**Projects Scanned:** {', '.join(report.projects_scanned)}",
        "",
        "---",
        "",
        "## Summary",
        "",
        "| Category | Count | High Priority |",
        "|----------|-------|---------------|",
    ]

    for cat, stats in report.summary.items():
        lines.append(f"| {cat} | {stats['total']} | {stats['high']} |")

    lines.extend(["", "---", ""])

    # Group candidates by priority
    high = [c for c in candidates if c.priority == "high"]
    medium = [c for c in candidates if c.priority == "medium"]
    low = [c for c in candidates if c.priority == "low"]

    if high:
        lines.extend([
            "## High Priority (Recommend Promotion)",
            "",
        ])
        for c in high:
            convergent_marker = " **[CONVERGENT]**" if c.convergent else ""
            lines.append(f"### {c.category}: `{c.name}`{convergent_marker}")
            lines.append(f"- **Project:** {c.project}")
            lines.append(f"- **Path:** `{c.path}`")
            lines.append(f"- **Reason:** {c.reason}")
            lines.append("")

    if medium:
        lines.extend([
            "## Medium Priority (Consider Promotion)",
            "",
        ])
        for c in medium:
            lines.append(f"- **{c.category}:** `{c.name}` ({c.project}) - {c.reason}")
        lines.append("")

    if low:
        lines.extend([
            "## Low Priority (Review Later)",
            "",
        ])
        for c in low:
            lines.append(f"- **{c.category}:** `{c.name}` ({c.project})")
        lines.append("")

    if not candidates:
        lines.extend([
            "## No Promotion Candidates Found",
            "",
            "All child projects are aligned with AssemblyZero.",
        ])

    lines.extend([
        "---",
        "",
        "*Generated by `assemblyzero-harvest.py` - see ADR 0206 for architecture*",
    ])

    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(
        description="Harvest promotion candidates from child projects",
        epilog=(
            "Exit status:\n"
            "    0  the scan completed, whether or not it found candidates\n"
            "    1  the scan could not run; the ERROR line on stderr says why"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--project", "-p",
        help="Scan only this project (default: all registered projects)"
    )
    parser.add_argument(
        "--format", "-f",
        choices=["json", "markdown"],
        default="markdown",
        help="Output format (default: markdown)"
    )
    parser.add_argument(
        "--verbose", "-v",
        action="store_true",
        help="Verbose output"
    )
    parser.add_argument(
        "--output", "-o",
        help="Output file (default: stdout)"
    )

    args = parser.parse_args()

    try:
        # Load registry
        registry = load_registry()
        projects = registry.get("children", [])

        if not projects:
            cause = "No projects registered in project-registry.json"
            print(f"ERROR: {cause}", file=sys.stderr)
            alert.alert_operator(
                what="assemblyzero-harvest empty project registry",
                where="tools/assemblyzero-harvest.py:main",
                cause=cause,
                consequence="harvest aborted with exit 1",
            )
            sys.exit(1)

        # Filter to specific project if requested
        if args.project:
            projects = [p for p in projects if p["name"].lower() == args.project.lower()]
            if not projects:
                cause = f"Project '{args.project}' not found in registry"
                print(f"ERROR: {cause}", file=sys.stderr)
                alert.alert_operator(
                    what="assemblyzero-harvest unknown project",
                    where="tools/assemblyzero-harvest.py:main",
                    cause=cause,
                    consequence="harvest aborted with exit 1",
                )
                sys.exit(1)

        if args.verbose:
            print(f"Harvesting {len(projects)} project(s)...", file=sys.stderr)

        # Harvest all projects
        all_candidates = []
        scanned_projects = []

        for project in projects:
            if project.get("status") != "active":
                if args.verbose:
                    print(f"  SKIP: {project['name']} - status is {project.get('status', 'unknown')}", file=sys.stderr)
                continue

            candidates = harvest_project(project, args.verbose)
            all_candidates.extend(candidates)
            scanned_projects.append(project["name"])

        # Detect convergent evolution
        all_candidates = detect_convergent_evolution(all_candidates)

        # Build summary
        summary = {}
        for c in all_candidates:
            if c.category not in summary:
                summary[c.category] = {"total": 0, "high": 0}
            summary[c.category]["total"] += 1
            if c.priority == "high":
                summary[c.category]["high"] += 1

        # Build report
        report = HarvestReport(
            timestamp=datetime.now(UTC).isoformat(),
            assemblyzero_commit=read_assemblyzero_commit(ASSEMBLYZERO_ROOT),
            projects_scanned=scanned_projects,
            candidates=[asdict(c) for c in all_candidates],
            summary=summary
        )

        # Format output
        if args.format == "json":
            output = json.dumps(asdict(report), indent=2)
        else:
            output = format_markdown(report, all_candidates)

        # Write output
        if args.output:
            with open(args.output, "w", encoding="utf-8") as f:
                f.write(output)
            if args.verbose:
                print(f"Report written to {args.output}", file=sys.stderr)
        else:
            print(output)

        # A completed scan exits 0 whether or not it found candidates (#3107);
        # a scan that could not run exits 1 on the paths above and below.
        sys.exit(0)
    except _AlertedHarvestError:
        sys.exit(1)
    except Exception as exc:  # noqa: BLE001
        cause = f"{type(exc).__name__}: {exc}"
        print(f"ERROR: assemblyzero-harvest failed: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="assemblyzero-harvest failed",
            where="tools/assemblyzero-harvest.py:main",
            cause=cause,
            consequence="harvest aborted with exit 1",
        )
        sys.exit(1)


if __name__ == "__main__":
    main()
