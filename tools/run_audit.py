#!/usr/bin/env python3
"""Standalone CLI audit runner for mechanical audit checks.

Runs 6 fully mechanical audit checks without Claude tokens:
- 0832: Command cost optimization (file metrics, line counts)
- 0834: Worktree hygiene (git worktree + status)
- 0836: Gitignore consistency (mandatory security patterns)
- 0837: README compliance (required sections check)
- 0838: Broken references (markdown link validation)
- 0844: File inventory drift (glob vs docs/00003 or docs/0003 table)

Issue #343: Standalone CLI Audit Runner

Usage:
    poetry run python tools/run_audit.py                    # all 6 audits
    poetry run python tools/run_audit.py 0834 0836          # specific audits
    poetry run python tools/run_audit.py --repo /path/to/X  # target repo

Exit codes (#3229):
    0  every selected audit ran and none failed (warnings are named, not failures)
    1  an audit failed or errored, or the target is missing or not a git work tree
    2  a CRITICAL finding
    3  nothing failed, but at least one audit was skipped, so not every check ran
"""

import argparse
import atexit
import re
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent))

# Issue #424: Telemetry instrumentation
from assemblyzero.core import alert
from assemblyzero.telemetry import flush, track_tool

atexit.register(flush)


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------

@dataclass
class AuditFinding:
    """A single finding from an audit check."""

    severity: str  # CRITICAL, HIGH, MEDIUM, LOW, INFO
    audit_id: str  # e.g. "0832"
    message: str
    details: str = ""


@dataclass
class AuditResult:
    """Result of a single audit check."""

    audit_id: str
    name: str
    status: str  # PASS, FAIL, WARN, SKIP, ERROR
    findings: list[AuditFinding] = field(default_factory=list)


# Every status an audit can end in, each counted in the terminal summary (#3229)
AUDIT_STATUSES = ("PASS", "FAIL", "WARN", "SKIP", "ERROR")

# Severity ordering for sorting
SEVERITY_ORDER = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3, "INFO": 4}

# Mandatory security patterns for gitignore (0836)
SECURITY_PATTERNS = [".env", "*.pem", "*.key", "credentials.json", "secrets.json"]

# Required README sections (0837)
README_REQUIRED_SECTIONS = [
    "title",       # H1 heading
    "overview",
    "status",
    "quick start",
    "project structure",
    "documentation",
    "development",
    "license",
]

# File inventory names, in the order 0844 looks for them (#3228). Standard
# 0009 gives child repositories the 5-digit docs/00003-file-inventory.md that
# tools/new_repo.py writes; AssemblyZero itself keeps its own 4-digit
# docs/0003-file-inventory.md.
INVENTORY_FILE_NAMES = ("00003-file-inventory.md", "0003-file-inventory.md")

# File inventory categories and their glob patterns (0844)
INVENTORY_CATEGORIES = {
    "Standards": "docs/standards/*.md",
    "Templates": "docs/templates/*.md",
    "ADRs": "docs/adrs/*.md",
    "Skills": "docs/skills/06*.md",
    "Audits": "docs/audits/*.md",
    "Runbooks": "docs/runbooks/*.md",
    "Tools": "tools/*.py",
    "Commands": ".claude/commands/*.md",
}


# ---------------------------------------------------------------------------
# Audit checks
# ---------------------------------------------------------------------------

def check_0832_cost_optimization(repo_root: Path) -> AuditResult:
    """0832: Command cost optimization — file metrics, line counts.

    Measures .claude/commands/*.md sizes and flags any >4KB (~1,000 tokens).
    """
    result = AuditResult(audit_id="0832", name="Cost Optimization", status="PASS")

    commands_dir = repo_root / ".claude" / "commands"
    if not commands_dir.exists():
        result.status = "SKIP"
        result.findings.append(AuditFinding(
            severity="INFO",
            audit_id="0832",
            message="No .claude/commands/ directory found",
        ))
        return result

    command_files = sorted(commands_dir.glob("*.md"))
    if not command_files:
        result.status = "SKIP"
        result.findings.append(AuditFinding(
            severity="INFO",
            audit_id="0832",
            message="No command files found",
        ))
        return result

    oversized = []
    for cmd_file in command_files:
        try:
            size = cmd_file.stat().st_size
            line_count = len(cmd_file.read_text(encoding="utf-8").splitlines())
            if size > 4096:
                oversized.append((cmd_file.name, size, line_count))
        except OSError as exc:
            msg = f"Cannot read {cmd_file.name}: {exc}"
            print(f"ERROR: [0832] {msg}", file=sys.stderr)
            alert.alert_operator(
                what=f"read command file {cmd_file.name} during audit 0832",
                where="tools/run_audit.py check_0832_cost_optimization",
                cause=f"{type(exc).__name__}: {exc}",
                consequence="audit 0832 marked ERROR; run will fail",
                repo=str(repo_root),
            )
            result.status = "ERROR"
            result.findings.append(AuditFinding(
                severity="HIGH",
                audit_id="0832",
                message=msg,
            ))

    if result.status == "ERROR":
        return result

    if oversized:
        result.status = "WARN"
        for name, size, lines in oversized:
            result.findings.append(AuditFinding(
                severity="MEDIUM",
                audit_id="0832",
                message=f"Oversized command: {name} ({size:,} bytes, {lines} lines)",
                details="Commands >4KB (~1,000 tokens) cost more per invocation. "
                        "Consider extracting mechanical logic to a Python script.",
            ))
    else:
        result.findings.append(AuditFinding(
            severity="INFO",
            audit_id="0832",
            message=f"All {len(command_files)} commands under 4KB threshold",
        ))

    return result


def check_0834_worktree_hygiene(repo_root: Path) -> AuditResult:
    """0834: Worktree hygiene — detect stale/orphaned worktrees.

    Runs git worktree list and checks for uncommitted changes and age.
    """
    result = AuditResult(audit_id="0834", name="Worktree Hygiene", status="PASS")

    # List worktrees
    try:
        proc = subprocess.run(
            ["git", "worktree", "list", "--porcelain"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError) as exc:
        msg = f"Cannot run git worktree list: {type(exc).__name__}: {exc}"
        print(f"ERROR: [0834] {msg}", file=sys.stderr)
        alert.alert_operator(
            what="run git worktree list during audit 0834",
            where="tools/run_audit.py check_0834_worktree_hygiene",
            cause=msg,
            consequence="audit 0834 marked ERROR; run will exit non-zero",
            repo=str(repo_root),
        )
        result.status = "ERROR"
        result.findings.append(AuditFinding(
            severity="HIGH",
            audit_id="0834",
            message=msg,
        ))
        return result

    if proc.returncode != 0:
        msg = f"git worktree list failed: {proc.stderr.strip()}"
        print(f"ERROR: [0834] {msg}", file=sys.stderr)
        alert.alert_operator(
            what="list git worktrees during audit 0834",
            where="tools/run_audit.py check_0834_worktree_hygiene",
            cause=msg,
            consequence="audit 0834 marked ERROR; run will exit non-zero",
            repo=str(repo_root),
        )
        result.status = "ERROR"
        result.findings.append(AuditFinding(
            severity="HIGH",
            audit_id="0834",
            message=msg,
        ))
        return result

    # Parse porcelain output
    worktrees = _parse_worktree_porcelain(proc.stdout)
    if not worktrees:
        cause = f"git worktree list --porcelain returned no worktrees for {repo_root}"
        print(f"ERROR: [0834] {cause}", file=sys.stderr)
        alert.alert_operator(
            what="parse git worktree list output during audit 0834",
            where="tools/run_audit.py check_0834_worktree_hygiene",
            cause=cause,
            consequence="raising RuntimeError rather than crashing on IndexError",
            repo=str(repo_root),
        )
        raise RuntimeError(cause)

    # Filter out main worktree (bare = False, first entry is main)
    non_main = [wt for wt in worktrees if not wt.get("bare") and wt != worktrees[0]]

    if not non_main:
        result.findings.append(AuditFinding(
            severity="INFO",
            audit_id="0834",
            message="No extra worktrees found — clean",
        ))
        return result

    # Check each non-main worktree
    for wt in non_main:
        wt_path = Path(wt["worktree"])

        if not wt_path.exists():
            result.status = "FAIL"
            result.findings.append(AuditFinding(
                severity="HIGH",
                audit_id="0834",
                message=f"Worktree path missing: {wt_path}",
                details="Worktree registered in git but directory does not exist. "
                        f"Run: git worktree remove {wt_path} (clears this one registration; "
                        "never prune, which drops the other side's worktrees on a WSL machine)",
            ))
            continue

        # Check for uncommitted changes
        try:
            status_proc = subprocess.run(
                ["git", "-C", str(wt_path), "status", "--porcelain"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if status_proc.returncode != 0:
                msg = (
                    f"git status failed in worktree {wt_path.name} "
                    f"(rc={status_proc.returncode}): {status_proc.stderr.strip()}"
                )
                print(f"ERROR: [0834] {msg}", file=sys.stderr)
                alert.alert_operator(
                    what=f"check uncommitted changes in worktree {wt_path.name}",
                    where="tools/run_audit.py check_0834_worktree_hygiene",
                    cause=msg,
                    consequence="audit 0834 marked ERROR rather than reading as clean",
                    repo=str(repo_root),
                )
                result.status = "ERROR"
                result.findings.append(AuditFinding(
                    severity="HIGH",
                    audit_id="0834",
                    message=msg,
                ))
            elif status_proc.stdout.strip():
                if result.status != "ERROR":
                    result.status = "FAIL"
                change_count = len(status_proc.stdout.strip().splitlines())
                result.findings.append(AuditFinding(
                    severity="HIGH",
                    audit_id="0834",
                    message=f"Uncommitted changes in {wt_path.name} ({change_count} files)",
                    details="Work may be lost. Commit or stash changes.",
                ))
        except (subprocess.TimeoutExpired, OSError) as exc:
            msg = f"git status failed/timed out in worktree {wt_path.name}: {type(exc).__name__}: {exc}"
            print(f"ERROR: [0834] {msg}", file=sys.stderr)
            alert.alert_operator(
                what=f"check uncommitted changes in worktree {wt_path.name}",
                where="tools/run_audit.py check_0834_worktree_hygiene",
                cause=msg,
                consequence="audit 0834 marked ERROR rather than skipping check",
                repo=str(repo_root),
            )
            result.status = "ERROR"
            result.findings.append(AuditFinding(
                severity="HIGH",
                audit_id="0834",
                message=msg,
            ))

        # Check branch info
        branch = wt.get("branch", "")
        if branch:
            branch_name = branch.replace("refs/heads/", "")
            result.findings.append(AuditFinding(
                severity="INFO",
                audit_id="0834",
                message=f"Worktree: {wt_path.name} on branch {branch_name}",
            ))

    return result


def check_0836_gitignore_consistency(repo_root: Path) -> AuditResult:
    """0836: Gitignore consistency — verify mandatory security patterns.

    Reads the repository's own .gitignore and verifies security-critical
    patterns are present. A .gitignore outside the repository is never read:
    it is not in the repository's history and does not travel with a clone,
    so it cannot make the repository compliant (#3227). Also checks git
    ls-files for accidentally tracked secrets.
    """
    result = AuditResult(audit_id="0836", name="Gitignore Consistency", status="PASS")

    gitignore_path = repo_root / ".gitignore"

    gitignore_content = ""
    if gitignore_path.exists():
        try:
            gitignore_content += gitignore_path.read_text(encoding="utf-8")
        except OSError as exc:
            msg = f"Cannot read .gitignore ({gitignore_path}): {exc}"
            print(f"ERROR: [0836] {msg}", file=sys.stderr)
            alert.alert_operator(
                what=f"read .gitignore in {repo_root.name}",
                where="tools/run_audit.py check_0836_gitignore_consistency",
                cause=msg,
                consequence="audit 0836 marked ERROR rather than reporting missing patterns",
                repo=str(repo_root),
            )
            result.status = "ERROR"
            result.findings.append(AuditFinding(
                severity="HIGH",
                audit_id="0836",
                message=msg,
            ))
            return result

    if not gitignore_content:
        result.status = "FAIL"
        result.findings.append(AuditFinding(
            severity="HIGH",
            audit_id="0836",
            message="No .gitignore found",
            details="Project has no .gitignore — secrets could be committed.",
        ))
        return result

    # Check security-critical patterns
    missing_patterns = []
    for pattern in SECURITY_PATTERNS:
        if pattern not in gitignore_content:
            missing_patterns.append(pattern)

    if missing_patterns:
        result.status = "FAIL"
        for pattern in missing_patterns:
            result.findings.append(AuditFinding(
                severity="HIGH",
                audit_id="0836",
                message=f"Missing security pattern: {pattern}",
                details=(
                    "Add this pattern to the repository's own .gitignore; a "
                    "pattern in a .gitignore outside the repository does not "
                    "travel with a clone."
                ),
            ))

    # Check for tracked secrets via git ls-files
    secret_globs = ["*.pem", "*.key", ".env", "credentials.json", "secrets.json"]
    for glob_pattern in secret_globs:
        try:
            proc = subprocess.run(
                ["git", "ls-files", glob_pattern],
                cwd=str(repo_root),
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            if proc.returncode != 0:
                msg = (
                    f"git ls-files {glob_pattern} failed (rc={proc.returncode}): "
                    f"{proc.stderr.strip()}"
                )
                print(f"ERROR: [0836] {msg}", file=sys.stderr)
                alert.alert_operator(
                    what=f"check tracked secrets via git ls-files ({glob_pattern})",
                    where="tools/run_audit.py check_0836_gitignore_consistency",
                    cause=msg,
                    consequence="audit 0836 marked ERROR rather than reporting no tracked secrets",
                    repo=str(repo_root),
                )
                result.status = "ERROR"
                result.findings.append(AuditFinding(
                    severity="HIGH",
                    audit_id="0836",
                    message=msg,
                ))
                continue
            tracked = proc.stdout.strip()
            if tracked:
                if result.status != "ERROR":
                    result.status = "FAIL"
                for tracked_file in tracked.splitlines():
                    result.findings.append(AuditFinding(
                        severity="CRITICAL",
                        audit_id="0836",
                        message=f"SECRET TRACKED: {tracked_file}",
                        details="This file matches a secret pattern and is tracked by git. "
                                "Remove immediately: git rm --cached <file>",
                    ))
        except (subprocess.TimeoutExpired, FileNotFoundError) as exc:
            msg = f"Cannot run git ls-files {glob_pattern}: {type(exc).__name__}: {exc}"
            print(f"ERROR: [0836] {msg}", file=sys.stderr)
            alert.alert_operator(
                what=f"run git ls-files ({glob_pattern}) during audit 0836",
                where="tools/run_audit.py check_0836_gitignore_consistency",
                cause=msg,
                consequence="audit 0836 marked ERROR rather than reporting no tracked secrets",
                repo=str(repo_root),
            )
            result.status = "ERROR"
            result.findings.append(AuditFinding(
                severity="HIGH",
                audit_id="0836",
                message=msg,
            ))

    if result.status == "PASS":
        result.findings.append(AuditFinding(
            severity="INFO",
            audit_id="0836",
            message=f"All {len(SECURITY_PATTERNS)} security patterns present, no tracked secrets",
        ))

    return result


def check_0837_readme_compliance(repo_root: Path) -> AuditResult:
    """0837: README compliance — check 9 required sections.

    Parses README.md H1/H2 headings and checks for mandatory sections.
    """
    result = AuditResult(audit_id="0837", name="README Compliance", status="PASS")

    readme_path = repo_root / "README.md"
    if not readme_path.exists():
        result.status = "FAIL"
        result.findings.append(AuditFinding(
            severity="HIGH",
            audit_id="0837",
            message="No README.md found",
        ))
        return result

    try:
        content = readme_path.read_text(encoding="utf-8")
    except OSError as e:
        msg = f"Cannot read README.md: {e}"
        print(f"ERROR: [0837] {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"read README.md in {repo_root.name}",
            where="tools/run_audit.py check_0837_readme_compliance",
            cause=msg,
            consequence="audit 0837 marked ERROR; run will fail",
            repo=str(repo_root),
        )
        result.status = "ERROR"
        result.findings.append(AuditFinding(
            severity="HIGH",
            audit_id="0837",
            message=msg,
        ))
        return result

    # Extract headings
    headings = []
    for line in content.splitlines():
        if line.startswith(("# ", "## ")):
            heading_text = line.lstrip("#").strip().lower()
            headings.append(heading_text)

    # Check for required sections
    has_title = any(line.startswith("# ") for line in content.splitlines())
    missing = []

    for section in README_REQUIRED_SECTIONS:
        if section == "title":
            if not has_title:
                missing.append("Title (H1)")
        elif section == "quick start":
            # Allow variations
            if not any(s in h for h in headings for s in ["quick start", "quickstart", "getting started", "installation"]):
                missing.append("Quick Start")
        else:
            if not any(section in h for h in headings):
                missing.append(section.title())

    if missing:
        result.status = "WARN" if len(missing) <= 2 else "FAIL"
        for section in missing:
            result.findings.append(AuditFinding(
                severity="MEDIUM",
                audit_id="0837",
                message=f"Missing README section: {section}",
            ))
    else:
        result.findings.append(AuditFinding(
            severity="INFO",
            audit_id="0837",
            message=f"All {len(README_REQUIRED_SECTIONS)} required sections present",
        ))

    return result


def check_0838_broken_references(repo_root: Path) -> AuditResult:
    """0838: Broken references — extract markdown links, validate paths.

    Regex-extracts ](path) from all .md files and verifies relative paths exist.
    """
    result = AuditResult(audit_id="0838", name="Broken References", status="PASS")

    # Find all markdown files (exclude non-project dirs and generated content)
    md_files = sorted(repo_root.rglob("*.md"))
    # Exclude: .git, node_modules, templates (contain placeholder links),
    # lineage (generated LLDs reference standards by relative path),
    # done (historical archives)
    exclude_parts = {".git", "node_modules", "__pycache__", "templates", "lineage", "done"}
    md_files = [
        f for f in md_files
        if not any(part in exclude_parts for part in f.relative_to(repo_root).parts)
    ]

    if not md_files:
        result.status = "SKIP"
        result.findings.append(AuditFinding(
            severity="INFO",
            audit_id="0838",
            message="No markdown files found",
        ))
        return result

    # Link pattern: [text](path) — skip URLs, anchors, and images from URLs
    link_pattern = re.compile(r"\[([^\]]*)\]\(([^)]+)\)")
    broken_count = 0
    checked_count = 0

    for md_file in md_files:
        try:
            content = md_file.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            msg = f"Cannot read markdown file {md_file.relative_to(repo_root)}: {exc}"
            print(f"ERROR: [0838] {msg}", file=sys.stderr)
            alert.alert_operator(
                what=f"read markdown file {md_file.relative_to(repo_root)} during audit 0838",
                where="tools/run_audit.py check_0838_broken_references",
                cause=msg,
                consequence="audit 0838 marked ERROR rather than skipping unreadable file",
                repo=str(repo_root),
            )
            result.status = "ERROR"
            result.findings.append(AuditFinding(
                severity="HIGH",
                audit_id="0838",
                message=msg,
            ))
            continue

        for match in link_pattern.finditer(content):
            link_path = match.group(2).strip()

            # Skip URLs, anchors, mailto, and template variables
            if any(link_path.startswith(prefix) for prefix in [
                "http://", "https://", "#", "mailto:", "{{", "<",
            ]):
                continue

            # Strip anchor from path
            if "#" in link_path:
                link_path = link_path.split("#")[0]
            if not link_path:
                continue

            checked_count += 1

            # Resolve relative to the markdown file's directory
            target = (md_file.parent / link_path).resolve()
            if not target.exists():
                broken_count += 1
                result.findings.append(AuditFinding(
                    severity="MEDIUM",
                    audit_id="0838",
                    message=f"Broken link in {md_file.relative_to(repo_root)}",
                    details=f"Link target not found: {link_path}",
                ))

    if result.status == "ERROR":
        return result

    if broken_count > 0:
        result.status = "FAIL" if broken_count > 5 else "WARN"
    else:
        result.findings.append(AuditFinding(
            severity="INFO",
            audit_id="0838",
            message=f"All {checked_count} relative links validated",
        ))

    return result


def check_0844_file_inventory_drift(repo_root: Path) -> AuditResult:
    """0844: File inventory drift — glob vs the inventory's summary table.

    Looks for docs/00003-file-inventory.md (the child-repository name that
    standard 0009 sets and tools/new_repo.py writes), then for
    docs/0003-file-inventory.md (AssemblyZero's own), says which one it
    read, parses its summary table and compares counts against actual
    files via glob (#3228).
    """
    result = AuditResult(audit_id="0844", name="File Inventory Drift", status="PASS")

    inventory_rel = None
    for name in INVENTORY_FILE_NAMES:
        if (repo_root / "docs" / name).exists():
            inventory_rel = f"docs/{name}"
            break
    if inventory_rel is None:
        looked_for = " nor ".join(f"docs/{name}" for name in INVENTORY_FILE_NAMES)
        result.status = "SKIP"
        result.findings.append(AuditFinding(
            severity="INFO",
            audit_id="0844",
            message=f"This repository has no file inventory: neither {looked_for} exists",
        ))
        return result

    inventory_path = repo_root / inventory_rel
    result.findings.append(AuditFinding(
        severity="INFO",
        audit_id="0844",
        message=f"Inventory file: {inventory_rel}",
    ))

    try:
        content = inventory_path.read_text(encoding="utf-8")
    except OSError as e:
        msg = f"Cannot read inventory file {inventory_rel}: {e}"
        print(f"ERROR: [0844] {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"read {inventory_rel} in {repo_root.name}",
            where="tools/run_audit.py check_0844_file_inventory_drift",
            cause=msg,
            consequence="audit 0844 marked ERROR; run will fail",
            repo=str(repo_root),
        )
        result.status = "ERROR"
        result.findings.append(AuditFinding(
            severity="HIGH",
            audit_id="0844",
            message=msg,
        ))
        return result

    # Parse the summary statistics table
    # Format: | Category | Count | Status |
    inventory_counts = _parse_inventory_counts(content)

    if not inventory_counts:
        msg = f"Could not parse summary statistics from {inventory_rel}"
        print(f"ERROR: [0844] {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"parse summary statistics table in {inventory_path}",
            where="tools/run_audit.py check_0844_file_inventory_drift",
            cause=msg,
            consequence="audit 0844 marked ERROR rather than non-failing WARN",
            repo=str(repo_root),
        )
        result.status = "ERROR"
        result.findings.append(AuditFinding(
            severity="HIGH",
            audit_id="0844",
            message=msg,
        ))
        return result

    # Compare against actual file counts
    drift_found = False
    for category, expected in inventory_counts.items():
        glob_pattern = INVENTORY_CATEGORIES.get(category)
        if not glob_pattern:
            continue

        actual_files = sorted(repo_root.glob(glob_pattern))
        actual = len(actual_files)

        if actual != expected:
            drift_found = True
            result.findings.append(AuditFinding(
                severity="MEDIUM",
                audit_id="0844",
                message=f"Drift in {category}: inventory says {expected}, found {actual}",
                details=f"Glob pattern: {glob_pattern}",
            ))

    if drift_found:
        result.status = "WARN"
    else:
        result.findings.append(AuditFinding(
            severity="INFO",
            audit_id="0844",
            message=f"File inventory matches reality for {len(inventory_counts)} categories",
        ))

    return result


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _parse_worktree_porcelain(output: str) -> list[dict]:
    """Parse git worktree list --porcelain output into dicts."""
    worktrees = []
    current: dict = {}

    for line in output.splitlines():
        if line.startswith("worktree "):
            if current:
                worktrees.append(current)
            current = {"worktree": line.split(" ", 1)[1]}
        elif line.startswith("HEAD "):
            current["HEAD"] = line.split(" ", 1)[1]
        elif line.startswith("branch "):
            current["branch"] = line.split(" ", 1)[1]
        elif line == "bare":
            current["bare"] = True

    if current:
        worktrees.append(current)

    return worktrees


def _parse_inventory_counts(content: str) -> dict[str, int]:
    """Parse summary statistics table from a file inventory (00003 or 0003).

    Expected format:
    | Category | Count | Status |
    |----------|-------|--------|
    | Standards | 9 | All stable |
    """
    counts = {}

    # Find "Summary Statistics" section
    match = re.search(r"##.*Summary Statistics", content, re.IGNORECASE)
    if not match:
        return counts

    section = content[match.end():]
    # Stop at next section
    next_section = re.search(r"\n## ", section)
    if next_section:
        section = section[:next_section.start()]

    # Parse table rows
    for line in section.splitlines():
        if not line.strip().startswith("|"):
            continue
        if re.match(r"\|\s*-+", line):
            continue

        # Extract category and count: | Category | Count | ... |
        row_match = re.match(
            r"\|\s*\*?\*?([^*|]+)\*?\*?\s*\|\s*\*?\*?(\d+)\*?\*?\s*\|",
            line,
        )
        if row_match:
            category = row_match.group(1).strip()
            count = int(row_match.group(2))
            # Skip aggregate rows
            if category.lower() not in ("total docs", "total tools", "total", "category"):
                counts[category] = count

    return counts


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

AUDIT_REGISTRY: dict[str, tuple[str, callable]] = {
    "0832": ("Cost Optimization", check_0832_cost_optimization),
    "0834": ("Worktree Hygiene", check_0834_worktree_hygiene),
    "0836": ("Gitignore Consistency", check_0836_gitignore_consistency),
    "0837": ("README Compliance", check_0837_readme_compliance),
    "0838": ("Broken References", check_0838_broken_references),
    "0844": ("File Inventory Drift", check_0844_file_inventory_drift),
}


# ---------------------------------------------------------------------------
# Report formatting
# ---------------------------------------------------------------------------

def format_markdown_report(
    results: list[AuditResult],
    repo_root: Path,
) -> str:
    """Format audit results as a markdown report matching existing format."""
    now = datetime.now(UTC)
    date_str = now.strftime("%Y-%m-%d")

    lines = [
        f"# CLI Audit Results - {date_str}",
        "",
        "**Runner:** tools/run_audit.py",
        f"**Project:** {repo_root.name}",
        f"**Timestamp:** {now.isoformat()}",
        "",
        "---",
        "",
        "## Summary",
        "",
        "| Audit | Status | Findings |",
        "|-------|--------|----------|",
    ]

    # Summary table. A skipped audit checked nothing, so it is never "Clean"
    # (#3229): its cell says it did not run, and why.
    for r in results:
        if r.status == "SKIP":
            reasons = "; ".join(f.message for f in r.findings)
            summary = f"Not run: {reasons}" if reasons else "Not run"
        else:
            finding_count = len([f for f in r.findings if f.severity != "INFO"])
            summary = f"{finding_count} finding(s)" if finding_count else "Clean"
        lines.append(f"| {r.audit_id} {r.name} | {r.status} | {summary} |")

    lines.append("")
    lines.append("---")
    lines.append("")

    # Group findings by severity
    all_findings = []
    for r in results:
        all_findings.extend(r.findings)

    for severity in ["CRITICAL", "HIGH", "MEDIUM", "LOW"]:
        severity_findings = [f for f in all_findings if f.severity == severity]
        if not severity_findings:
            continue

        lines.append(f"## {severity.title()} Findings")
        lines.append("")
        for i, finding in enumerate(severity_findings, 1):
            lines.append(f"{i}. **[{severity}]** {finding.message}")
            if finding.details:
                lines.append(f"   - {finding.details}")
        lines.append("")

    # Statistics
    lines.append("---")
    lines.append("")
    lines.append("## Statistics")
    lines.append("")
    passed = sum(1 for r in results if r.status == "PASS")
    failed = sum(1 for r in results if r.status == "FAIL")
    warned = sum(1 for r in results if r.status == "WARN")
    skipped = sum(1 for r in results if r.status == "SKIP")
    errors = sum(1 for r in results if r.status == "ERROR")
    lines.append(f"- **Total audits:** {len(results)}")
    lines.append(f"- **Passed:** {passed}")
    if failed:
        lines.append(f"- **Failed:** {failed}")
    if warned:
        lines.append(f"- **Warnings:** {warned}")
    if skipped:
        lines.append(f"- **Skipped:** {skipped}")
    if errors:
        lines.append(f"- **Errors:** {errors}")
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append(f"*Generated by tools/run_audit.py on {date_str}*")
    lines.append("")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _build_parser() -> argparse.ArgumentParser:
    """The command line, shared by ``main`` and the telemetry entry point."""
    parser = argparse.ArgumentParser(
        description="Run mechanical audit checks without Claude tokens",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "audits",
        nargs="*",
        help="Specific audit IDs to run (e.g., 0834 0836). Default: all.",
    )
    parser.add_argument(
        "--repo",
        type=str,
        default=".",
        help="Target repository path (default: current directory)",
    )
    parser.add_argument(
        "--output",
        type=str,
        help="Output file path (default: docs/audit-results/{date}-cli.md)",
    )
    parser.add_argument(
        "--no-save",
        action="store_true",
        help="Print report to stdout without saving to file",
    )
    return parser


def _target_repo_name(argv: list[str]) -> str:
    """The audited repository's name, resolved from ``--repo`` exactly as
    ``main`` resolves it, so telemetry names the repository audited (#3230)."""
    args = _build_parser().parse_args(argv)
    return Path(args.repo).resolve().name


def main() -> int:
    """CLI entry point for standalone audit runner."""
    args = _build_parser().parse_args()

    repo_root = Path(args.repo).resolve()
    if not repo_root.exists():
        msg = f"Repository path does not exist: {repo_root}"
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"locate target repository {repo_root}",
            where="tools/run_audit.py main",
            cause=msg,
            consequence="audit run aborted with exit code 1",
        )
        return 1

    # An ordinary directory would get a report on five audits as if it were
    # a repository (#3230).
    proc = subprocess.run(
        ["git", "rev-parse", "--is-inside-work-tree"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    if proc.returncode != 0 or proc.stdout.strip() != "true":
        git_said = proc.stderr.strip() or proc.stdout.strip()
        msg = f"Repository path is not a git work tree: {repo_root} (git rev-parse: {git_said})"
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"confirm {repo_root} is a git repository",
            where="tools/run_audit.py main",
            cause=msg,
            consequence="audit run aborted with exit code 1",
            repo=str(repo_root),
        )
        return 1

    # Determine which audits to run
    if args.audits:
        audit_ids = args.audits
        invalid = [a for a in audit_ids if a not in AUDIT_REGISTRY]
        if invalid:
            print(f"Error: Unknown audit(s): {', '.join(invalid)}", file=sys.stderr)
            print(f"Available: {', '.join(sorted(AUDIT_REGISTRY.keys()))}", file=sys.stderr)
            return 1
    else:
        audit_ids = sorted(AUDIT_REGISTRY.keys())

    print(f"Running {len(audit_ids)} audit(s) on {repo_root.name}...")
    print()

    # Run audits
    results = []
    for audit_id in audit_ids:
        name, check_fn = AUDIT_REGISTRY[audit_id]
        print(f"  [{audit_id}] {name}...", end=" ", flush=True)
        try:
            result = check_fn(repo_root)
        except Exception as e:  # noqa: BLE001
            msg = f"Audit [{audit_id}] {name} crashed: {type(e).__name__}: {e}"
            print(f"ERROR: {msg}", file=sys.stderr)
            alert.alert_operator(
                what=f"run audit [{audit_id}] {name} on {repo_root.name}",
                where="tools/run_audit.py main",
                cause=f"{type(e).__name__}: {e}",
                consequence="audit marked ERROR; run will exit non-zero",
                repo=str(repo_root),
            )
            result = AuditResult(
                audit_id=audit_id,
                name=name,
                status="ERROR",
                findings=[AuditFinding(
                    severity="HIGH",
                    audit_id=audit_id,
                    message=f"Audit crashed: {e}",
                )],
            )
        results.append(result)
        print(result.status)

    print()

    # Generate report
    report = format_markdown_report(results, repo_root)

    # Save or print
    if args.no_save:
        print(report)
    else:
        output_path = args.output
        if not output_path:
            output_dir = repo_root / "docs" / "audit-results"
            output_dir.mkdir(parents=True, exist_ok=True)
            date_str = datetime.now(UTC).strftime("%Y-%m-%d")
            output_path = str(output_dir / f"{date_str}-cli.md")

        output_path = Path(output_path)
        output_path.write_text(report, encoding="utf-8")
        print(f"Report saved: {output_path}")

    # Print summary: every status counted, so a skip or a warning is never
    # covered by a pass (#3229).
    counts = {status: sum(1 for r in results if r.status == status) for status in AUDIT_STATUSES}
    print(
        f"\n{len(results)} audit(s): {counts['PASS']} passed, {counts['FAIL']} failed, "
        f"{counts['WARN']} warned, {counts['SKIP']} skipped, {counts['ERROR']} errored."
    )
    failed = counts["FAIL"] + counts["ERROR"]
    critical = sum(1 for r in results for f in r.findings if f.severity == "CRITICAL")

    if critical:
        msg = f"CRITICAL: {critical} critical finding(s) require immediate attention!"
        print(f"\n{msg}")
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"complete mechanical audits on {repo_root.name}",
            where="tools/run_audit.py main",
            cause=msg,
            consequence="audit run exiting with code 2",
            repo=str(repo_root),
        )
        return 2
    if failed:
        msg = f"FAILED: {failed} audit(s) need attention."
        print(f"\n{msg}")
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"complete mechanical audits on {repo_root.name}",
            where="tools/run_audit.py main",
            cause=msg,
            consequence="audit run exiting with code 1",
            repo=str(repo_root),
        )
        return 1
    if counts["SKIP"]:
        skipped = ", ".join(r.audit_id for r in results if r.status == "SKIP")
        msg = (
            f"NOT VERIFIED: {counts['SKIP']} audit(s) skipped ({skipped}); "
            "a skipped check did not run, so the run is not a pass."
        )
        print(f"\n{msg}")
        print(f"WARNING: {msg}", file=sys.stderr)
        return 3
    if counts["WARN"]:
        warned = ", ".join(r.audit_id for r in results if r.status == "WARN")
        print(f"\nNo audit failed; {counts['WARN']} audit(s) warned ({warned}).")
        return 0
    print("\nAll audits passed.")
    return 0


def _cli_entry() -> int:
    """Entry-point wrapper that alerts the operator on unhandled exceptions."""
    try:
        return main()
    except Exception as exc:  # noqa: BLE001
        print(
            f"ERROR: Unhandled exception in run_audit: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        alert.alert_operator(
            what="run standalone CLI audit runner",
            where="tools/run_audit.py _cli_entry",
            cause=f"{type(exc).__name__}: {exc}",
            consequence="audit runner aborted with exit code 1",
        )
        return 1


if __name__ == "__main__":
    # Exit after the block closes: a SystemExit raised inside it is not an
    # Exception, so track_tool would record neither tool.complete nor the
    # duration.
    with track_tool("run_audit", repo=_target_repo_name(sys.argv[1:])):
        exit_code = _cli_entry()
    sys.exit(exit_code)
