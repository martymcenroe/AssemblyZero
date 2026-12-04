#!/usr/bin/env python3
"""
AssemblyZero Documentation Reference Updater

Finds and updates references to old Aletheia 0xxx-numbered docs
with new AssemblyZero semantic paths.

The scan and --apply run one matcher (rewrite_references), so the scan
reports exactly what --apply rewrites, and a second --apply run changes
nothing (#3268, #3269).

Usage:
    python tools/update-doc-refs.py --project /path/to/project [--verbose]
    python tools/update-doc-refs.py --project /path/to/project --apply
    python tools/update-doc-refs.py --project ../Aletheia --apply

Options:
    --apply      Actually modify files (default is scan-only)
    --verbose    Show all matches found
    --report     Write report to file
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from assemblyzero.core import alert

# Mapping from old Aletheia numbers to new AssemblyZero paths
# Format: "old_pattern" -> "new_path"
# IMPORTANT: Keys must be the FULL filename (before .md) to avoid partial matching
REFERENCE_MAP: dict[str, str] = {
    # Standards (00xx) - full filenames
    "0002-coding-standards": "AssemblyZero:standards/0002-coding-standards",
    "0004-orchestration-protocol": "AssemblyZero:standards/0001-orchestration-protocol",
    "0005-testing-strategy-and-protocols": "AssemblyZero:standards/0007-testing-strategy",
    "0005-testing-strategy": "AssemblyZero:standards/0007-testing-strategy",
    "0006-mermaid-diagrams": "AssemblyZero:standards/0004-mermaid-diagrams",
    "0009-session-closeout-protocol": "AssemblyZero:standards/0005-session-closeout-protocol",
    "0009-session-closeout": "AssemblyZero:standards/0005-session-closeout-protocol",
    "0010-standard-labels": "AssemblyZero:standards/0006-standard-labels",
    "0015-agent-prohibited-actions": "AssemblyZero:standards/0003-agent-prohibited-actions",
    "0015-agent-prohibited": "AssemblyZero:standards/0003-agent-prohibited-actions",

    # Templates (01xx) - full filenames
    "0100-TEMPLATE-GUIDE": "AssemblyZero:templates/0100-template-index",
    "0100-template-guide": "AssemblyZero:templates/0100-template-index",
    "0101-TEMPLATE-issue": "AssemblyZero:templates/0101-issue-template",
    "0102-TEMPLATE-feature-lld": "AssemblyZero:templates/0102-lld-template",
    "0103-TEMPLATE-implementation-report": "AssemblyZero:templates/0103-implementation-report-template",
    "0104-TEMPLATE-adr": "AssemblyZero:templates/0104-adr-template",
    "0105-TEMPLATE-implementation-plan": "AssemblyZero:templates/0105-implementation-plan-template",
    "0108-lld-pre-implementation-review": "AssemblyZero:templates/0108-lld-pre-impl-review",
    "0108-lld-pre-implementation": "AssemblyZero:templates/0108-lld-pre-impl-review",
    "0111-TEMPLATE-test-script": "AssemblyZero:templates/0106-test-script-template",
    "0113-TEMPLATE-test-report": "AssemblyZero:templates/0107-test-report-template",

    # ADRs (02xx) - Generic ones moved to AssemblyZero
    "0207-ADR-single-identity-orchestration": "AssemblyZero:adrs/0201-single-identity-orchestration",
    "0207-ADR-single-identity": "AssemblyZero:adrs/0201-single-identity-orchestration",
    "0210-ADR-git-worktree-isolation": "AssemblyZero:adrs/0202-git-worktree-isolation",
    "0210-ADR-git-worktree": "AssemblyZero:adrs/0202-git-worktree-isolation",
    "0213-ADR-adversarial-audit-philosophy": "AssemblyZero:adrs/0203-adversarial-audit-philosophy",
    "0213-ADR-adversarial-audit": "AssemblyZero:adrs/0203-adversarial-audit-philosophy",
    "0214-ADR-claude-staging-pattern": "AssemblyZero:adrs/0204-claude-staging-pattern",
    "0214-ADR-claude-staging": "AssemblyZero:adrs/0204-claude-staging-pattern",
    "0215-ADR-test-first-philosophy": "AssemblyZero:adrs/0205-test-first-philosophy",
    "0215-ADR-test-first": "AssemblyZero:adrs/0205-test-first-philosophy",

    # Skills (06xx) - full filenames
    "0600-skill-instructions-index": "AssemblyZero:skills/0600-skill-index",
    "0601-skill-gemini-lld-review": "AssemblyZero:skills/0601-gemini-lld-review",
    "0601-skill-gemini-lld": "AssemblyZero:skills/0601-gemini-lld-review",
    "0602-skill-gemini-dual-review": "AssemblyZero:skills/0602-gemini-dual-review",
    "0602-skill-gemini-dual": "AssemblyZero:skills/0602-gemini-dual-review",

    # Audits (08xx) - Generic ones moved to AssemblyZero
    "0800-common-audits": "AssemblyZero:audits/0800-audit-index",
    "0800-audit-index": "AssemblyZero:audits/0800-audit-index",
    "0807-assemblyzero-audit": "AssemblyZero:audits/0807-assemblyzero-health-audit",
    "0808-audit-permission-permissiveness": "AssemblyZero:audits/0816-permission-permissiveness",
    "0809-audit-security": "AssemblyZero:audits/0801-security-audit",
    "0810-audit-privacy": "AssemblyZero:audits/0802-privacy-audit",
    "0811-audit-accessibility": "AssemblyZero:audits/0804-accessibility-audit",
    "0813-audit-code-quality": "AssemblyZero:audits/0803-code-quality-audit",
    "0814-audit-license-compliance": "AssemblyZero:audits/0805-license-compliance",
    "0814-audit-license": "AssemblyZero:audits/0805-license-compliance",
    "0815-audit-claude-capabilities": "AssemblyZero:audits/0806-claude-capabilities",
    "0815-audit-claude": "AssemblyZero:audits/0806-claude-capabilities",
    "0818-audit-ai-management-system": "AssemblyZero:audits/0809-ai-management-system",
    "0818-audit-ai-management": "AssemblyZero:audits/0809-ai-management-system",
    "0819-audit-ai-supply-chain": "AssemblyZero:audits/0810-ai-supply-chain",
    "0819-audit-ai-supply": "AssemblyZero:audits/0810-ai-supply-chain",
    "0820-audit-explainability": "AssemblyZero:audits/0811-explainability",
    "0821-audit-agentic-ai-governance": "AssemblyZero:audits/0812-agentic-ai-governance",
    "0821-audit-agentic": "AssemblyZero:audits/0812-agentic-ai-governance",
    "0822-audit-bias-fairness": "AssemblyZero:audits/0813-bias-fairness",
    "0822-audit-bias": "AssemblyZero:audits/0813-bias-fairness",
    "0823-audit-ai-incident-post-mortem": "AssemblyZero:audits/0814-ai-incident-post-mortem",
    "0823-audit-ai-incident": "AssemblyZero:audits/0814-ai-incident-post-mortem",
    "0824-audit-permission-friction": "AssemblyZero:audits/0817-permission-friction",
    "0825-audit-ai-safety": "AssemblyZero:audits/0808-ai-safety-audit",
    "0898-horizon-scanning-protocol": "AssemblyZero:audits/0815-horizon-scanning",
    "0898-horizon-scanning": "AssemblyZero:audits/0815-horizon-scanning",
    "0899-meta-audit": "AssemblyZero:audits/0899-meta-audit",

    # Runbooks (09xx)
    "0900-runbook-index": "AssemblyZero:runbooks/0900-runbook-index",
    "0901-runbook-nightly-assemblyzero-audit": "AssemblyZero:runbooks/0901-nightly-assemblyzero-audit",
    "0901-nightly-assemblyzero": "AssemblyZero:runbooks/0901-nightly-assemblyzero-audit",
}


# One matcher serves the scan and --apply (#3268, #3269).
#
# Every value is a destination prefix ("AssemblyZero:audits/") followed by a
# file stem, and three keys reappear inside their own values (0800-audit-index,
# 0899-meta-audit, 0900-runbook-index): those three migrate the docs/ path form
# and are no-ops on text already migrated. A key directly after a destination
# prefix is therefore already migrated and is never matched, so a second run
# changes nothing.
_DEST_PREFIXES = sorted({value.rsplit("/", 1)[0] + "/" for value in REFERENCE_MAP.values()})

# Keys compare case-insensitively: "0100-TEMPLATE-GUIDE" and "0100-template-guide"
# are one reference.
_LOOKUP: dict[str, tuple[str, str]] = {}
for _old, _new in REFERENCE_MAP.items():
    _LOOKUP.setdefault(_old.lower(), (_old, _new))

# One occurrence of an old key: an optional docs/ prefix, the key (longest first,
# not inside 10xxx, not already migrated, not the head of a longer file name)
# and an optional .md.
_KEY_OCCURRENCE = (
    r"(?P<docs>docs[/\\])?"
    r"(?<!\d)"
    + "".join(f"(?<!{re.escape(prefix)})" for prefix in _DEST_PREFIXES)
    + "(?P<key>"
    + "|".join(re.escape(old) for old in sorted(REFERENCE_MAP, key=len, reverse=True))
    + r")(?P<md>\.md)?(?![\w-])"
)
_KEY_RE = re.compile(_KEY_OCCURRENCE, re.IGNORECASE)
_LINK_TARGET_RE = re.compile(_KEY_OCCURRENCE + r"\Z", re.IGNORECASE)

# Markdown links and inline code spans are consumed whole, so each one is
# resolved in one place; any other text is matched occurrence by occurrence.
_TOKEN_RE = re.compile(
    r"(?P<link>\[[^\]\n]*\]\((?P<target>[^)\n]*)\))"
    r"|(?P<code>`[^`\n]+`)"
    r"|" + _KEY_OCCURRENCE,
    re.IGNORECASE,
)


def rewrite_references(content: str) -> tuple[str, list[tuple[str, str, int]]]:
    """Rewrite every old reference in ``content`` in a single pass.

    Returns ``(new_content, replacements)``, one ``(old_pattern, new_path,
    line_number)`` per reference rewritten. ``re.sub`` never rescans its own
    output, so a replacement can never be matched again in the same run.

    The forms rewritten:

    - a markdown link whose target ends in the key: ``[text](docs/KEY.md)``
      becomes ``[text](NEW)``;
    - a key anywhere inside an inline code span: `` `docs/KEY.md` `` becomes
      `` `NEW` ``, keeping any other text in the span;
    - in other text, ``docs/KEY``, ``docs/KEY.md`` or a bare ``KEY.md``
      becomes ``NEW``. A bare ``KEY`` with neither is not a doc reference and
      is left alone.
    """
    found: list[tuple[str, str, int]] = []

    def record(key_text: str, at: int) -> str:
        old, new_path = _LOOKUP[key_text.lower()]
        found.append((old, new_path, content.count("\n", 0, at) + 1))
        return new_path

    def replace(match: re.Match[str]) -> str:
        if match.group("link") is not None:
            hit = _LINK_TARGET_RE.search(match.group("target"))
            if hit is None:
                return match.group(0)
            head = match.group(0)[: match.start("target") - match.start()]
            return f"{head}{record(hit.group('key'), match.start())})"
        if match.group("code") is not None:
            base = match.start()
            return _KEY_RE.sub(
                lambda inner: record(inner.group("key"), base + inner.start()),
                match.group(0),
            )
        if match.group("docs") is None and match.group("md") is None:
            return match.group(0)
        return record(match.group("key"), match.start())

    return _TOKEN_RE.sub(replace, content), found


def find_references(content: str) -> list[tuple[str, str, int]]:
    r"""Find all references to old 0xxx patterns in content.

    Returns list of (old_pattern, suggested_new, line_number), one entry per
    reference ``apply_fixes`` would rewrite: the scan runs the same rewrite on
    a copy, so the preview is exactly the work --apply does (#3269).

    The (?<!\d) lookbehind keeps 0xxx from matching inside 10xxx
    (Aletheia uses 10xxx for project-specific docs).
    """
    return rewrite_references(content)[1]


def scan_project(project_path: Path, verbose: bool = False) -> dict[Path, list[tuple[str, str, int]]]:
    """Scan all markdown files in project for old references."""
    results: dict[Path, list[tuple[str, str, int]]] = {}

    for md_file in project_path.rglob("*.md"):
        # Skip certain directories
        if any(skip in str(md_file) for skip in ['.git', 'node_modules', 'legacy']):
            continue

        try:
            content = md_file.read_text(encoding='utf-8')
            matches = find_references(content)

            if matches:
                results[md_file] = matches
                if verbose:
                    print(f"\n{md_file.relative_to(project_path)}:")
                    for old, new, line in matches:
                        print(f"  Line {line}: {old} -> {new}")
        except Exception as e:
            msg = f"ERROR: could not read {md_file} ({type(e).__name__}): {e}"
            print(msg, file=sys.stderr)
            alert.alert_operator(
                what="Failed reading markdown file during doc-ref scan",
                where="tools/update-doc-refs.py:scan_project",
                cause=msg,
                consequence="stopped doc-ref scan; re-raised exception",
                repo=str(project_path),
            )
            raise

    return results


def apply_fixes(file_path: Path, project_path: Path, verbose: bool = False) -> int:
    """Apply all reference fixes to a single file.

    Returns the number of replacements made, which is the number of references
    ``find_references`` reports for the same text: both run
    ``rewrite_references`` (#3268, #3269).
    """
    try:
        content = file_path.read_text(encoding='utf-8')
        new_content, found = rewrite_references(content)
        replacements = len(found)

        if new_content != content:
            file_path.write_text(new_content, encoding='utf-8')
            if verbose:
                rel_path = file_path.relative_to(project_path)
                print(f"  Updated {rel_path}: {replacements} replacements")

        return replacements
    except Exception as e:
        msg = f"ERROR: could not update {file_path} ({type(e).__name__}): {e}"
        print(msg, file=sys.stderr)
        alert.alert_operator(
            what="Failed applying doc-ref updates to markdown file",
            where="tools/update-doc-refs.py:apply_fixes",
            cause=msg,
            consequence="stopped doc-ref update; re-raised exception",
            repo=str(project_path),
        )
        raise


def generate_report(results: dict[Path, list[tuple[str, str, int]]], project_path: Path) -> str:
    """Generate a markdown report of findings."""
    lines = [
        "# Cross-Reference Update Report",
        "",
        f"**Project:** {project_path}",
        f"**Files with references:** {len(results)}",
        f"**Total references:** {sum(len(v) for v in results.values())}",
        "",
        "## Files Requiring Updates",
        "",
    ]

    for file_path, matches in sorted(results.items()):
        rel_path = file_path.relative_to(project_path)
        lines.append(f"### {rel_path}")
        lines.append("")
        lines.append("| Line | Old Reference | New Reference |")
        lines.append("|------|---------------|---------------|")
        for old, new, line_num in matches:
            lines.append(f"| {line_num} | `{old}` | `{new}` |")
        lines.append("")

    return '\n'.join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Update documentation cross-references")
    parser.add_argument("--project", required=True, help="Path to project to scan")
    parser.add_argument("--apply", action="store_true", help="Actually modify files (default is scan-only)")
    parser.add_argument("--verbose", action="store_true", help="Show all matches")
    parser.add_argument("--report", help="Write report to file")

    args = parser.parse_args(argv)

    project_path = Path(args.project).resolve()
    if not project_path.exists():
        msg = f"ERROR: Project path does not exist: {project_path}"
        print(msg, file=sys.stderr)
        alert.alert_operator(
            what="update-doc-refs project path does not exist",
            where="tools/update-doc-refs.py:main",
            cause=msg,
            consequence="update-doc-refs exited 1",
        )
        return 1

    try:
        print(f"Scanning {project_path} for old references...")
        results = scan_project(project_path, verbose=args.verbose)

        if not results:
            print("\nNo old references found!")
            return 0

        total_refs = sum(len(v) for v in results.values())
        print(f"\nFound {total_refs} references in {len(results)} files")

        # Generate report
        report = generate_report(results, project_path)

        if args.report:
            Path(args.report).write_text(report, encoding="utf-8")
            print(f"\nReport written to: {args.report}")

        if args.apply:
            print("\nApplying fixes...")
            total_replacements = 0
            files_modified = 0

            for file_path in results:
                count = apply_fixes(file_path, project_path, verbose=args.verbose)
                if count > 0:
                    total_replacements += count
                    files_modified += 1

            print(f"\nDone! Modified {files_modified} files with {total_replacements} replacements.")
        else:
            print("\n" + "=" * 60)
            print(report)
            print("\n[SCAN ONLY] No files were modified.")
            print("Use --apply to actually update the files.")

        return 0
    except Exception as exc:  # noqa: BLE001
        cause = f"{type(exc).__name__}: {exc}"
        print(f"ERROR: update-doc-refs failed: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="update-doc-refs failed",
            where="tools/update-doc-refs.py:main",
            cause=cause,
            consequence="update-doc-refs exited 1",
            repo=str(project_path),
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
