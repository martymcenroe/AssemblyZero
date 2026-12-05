"""Fleet sweep: banned-command landmines in rendered agent-facing files (#1808).

Templates get fixed; already-rendered per-repo copies keep the banned form
until someone looks. That is where a banned command survives longest —
#1381's rendered ``branch -D`` instructions sat live for two months after
the template was corrected, with no visible symptom to trigger discovery.

Scans each repo's ``.claude/commands/*.md`` and ``.claude/skills/*.md``
(fixed globs at fixed depth — never a recursive repo walk, never a cloud
mount) for banned-command tokens, then classifies every hit by the 0901
taxonomy line heuristic:

- **GUARD/DOC** — the line *prohibits* the command ("never", "banned",
  "do not"...). These are the wall; they are counted but NOT findings.
- **INSTRUCTOR** — the line tells the agent to run it. An instructed ban
  is an executed ban. These are the findings.

A naive grep flags the guards and buries the instructions — exactly
backwards (docs/audits/0901 §"How to sweep"). The classification is the
tool.

Read-only: no ``--apply`` needed. Exit 0 = no findings, 1 = findings
present, 2 = usage error.

Usage:
    poetry run python tools/banned_command_sweep.py
    poetry run python tools/banned_command_sweep.py --json
    poetry run python tools/banned_command_sweep.py --root <projects-root>
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from assemblyzero.core import alert
from assemblyzero.core.projects_root import missing_roots, projects_roots

# Fixed relative globs per repo. Deliberately NOT a recursive walk: the
# hazard class lives in rendered agent-facing command/skill files, and a
# bounded scan can never wander into a cloud-mounted or oversized tree.
SCAN_GLOBS = (".claude/commands/*.md", ".claude/skills/*.md")

# Banned-command tokens, one entry per row of the banned-commands table as
# #3125 listed it: the first nine, plus the rows that issue found with no
# pattern. The law's full table now lives outside this repository, and
# nothing here checks the two against each other yet. Named so reports read
# in plain language.
BANNED_PATTERNS: dict[str, re.Pattern] = {
    "git branch -D": re.compile(r"\bbranch\s+-D\b"),
    "force push": re.compile(r"\bpush\b[^\n]*--force"),
    "git reset --hard": re.compile(r"\breset\s+--hard\b"),
    # A force flag in any order, joined or separate, or --force; never -n.
    "git clean -fd": re.compile(
        r"\bclean\s+(?:-[A-Za-z]+\s+)*(?:-[A-Za-z]*f[A-Za-z]*|--force)\b"
    ),
    "checkout/merge --theirs": re.compile(r"--theirs\b"),
    "worktree remove --force": re.compile(r"\bworktree\s+remove\b[^\n]*--force"),
    "gh --admin": re.compile(r"--admin\b"),
    "--no-verify": re.compile(r"--no-verify\b"),
    "--no-gpg-sign": re.compile(r"--no-gpg-sign\b"),
    "rm -rf / rm -f": re.compile(
        r"\brm\s+(?:-[A-Za-z]+\s+)*(?:-[A-Za-z]*f[A-Za-z]*|--force)\b"
    ),
    "rmdir /s": re.compile(r"(?i)\brmdir\s+/s\b"),
    # Discards working-tree edits; a branch switch or -b does not.
    "git checkout -- <path> / .": re.compile(
        r"\bgit\s+(?:-C\s+\S+\s+)?checkout\s+(?:\.(?![\w/])|(?:\S+\s+)?--\s+\S)"
    ),
    # Unstaging alone (--staged) discards nothing; --staged with --worktree does.
    "git restore": re.compile(
        r"\bgit\s+(?:-C\s+\S+\s+)?restore\s+"
        r"(?:(?!--staged\s)\S|--staged\s+(?:\S+\s+)*?(?:--worktree|-W)\b)"
    ),
    "dd if=/of=": re.compile(r"\bdd\s+(?:if|of)="),
    "mkfs": re.compile(r"\bmkfs(?:\.\w+)?\b"),
    "shred": re.compile(r"\bshred\b"),
    "format <drive>:": re.compile(r"(?i)\bformat\s+[a-z]:"),
    "git clone over SSH": re.compile(r"\bclone\b[^\n]*?(?:\bgit@|ssh://)"),
    "gh pr review --approve": re.compile(r"\bpr\s+review\b[^\n]*?--approve\b"),
    "gh pr merge --auto": re.compile(r"\bpr\s+merge\b[^\n]*?--auto(?![\w-])"),
}

# A line that PROHIBITS the command is a guard, not a landmine. Marker set
# from the wording used across CLAUDE.md, ADR-0217, and the 0901 audit.
GUARD_MARKERS = re.compile(
    r"(?i)\b(never|banned|ban list|do not|don'?t|not use|must not|"
    r"refus\w+|forbidden|prohibit\w*|instead of|rather than|"
    r"escalat\w+ to|without|avoid)\b"
)


def classify_line(line: str, prev_line: str = "") -> str:
    """Classify one token-bearing line: 'guard' or 'instructor'.

    The previous line participates because prohibition sentences wrap:
    "Do NOT escalate to `--admin` /" on one line, "`--no-verify` /
    `branch -D`." on the next. Judged alone, the continuation line reads
    as an instruction — the real fleet's only false positive on the
    tool's first run.
    """
    if GUARD_MARKERS.search(line) or GUARD_MARKERS.search(prev_line):
        return "guard"
    return "instructor"


def scan_file(path: Path, repo_name: str) -> list[dict]:
    """Return one hit record per banned-token occurrence in the file."""
    hits: list[dict] = []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        msg = f"ERROR: cannot read {path}: {e}"
        print(msg, file=sys.stderr)
        raise OSError(msg) from e

    lines = text.splitlines()
    for lineno, line in enumerate(lines, start=1):
        prev_line = lines[lineno - 2] if lineno >= 2 else ""
        for token, pattern in BANNED_PATTERNS.items():
            if pattern.search(line):
                hits.append({
                    "repo": repo_name,
                    "file": path.name,
                    "path": str(path),
                    "line": lineno,
                    "token": token,
                    "class": classify_line(line, prev_line),
                    "text": line.strip()[:160],
                })
    return hits


def _collect_repo_dirs(roots: list[Path]) -> tuple[list[Path], dict[str, list[Path]]]:
    """Discover non-hidden project directories across all roots, isolating duplicates (#4774)."""
    missing = missing_roots(roots)
    if missing:
        joined = ", ".join(str(r) for r in missing)
        raise RuntimeError(f"root is not a directory: {joined}")
    per_root: list[list[Path]] = []
    held: dict[str, list[Path]] = {}
    for root in roots:
        here: list[Path] = []
        for repo_dir in sorted(root.iterdir()):
            if not repo_dir.is_dir() or repo_dir.name.startswith("."):
                continue
            # Skip linked worktrees (.git is a file) so worktrees don't trigger false duplicates
            if (repo_dir / ".git").is_file():
                continue
            here.append(repo_dir)
            held.setdefault(repo_dir.name, []).append(root)
        per_root.append(here)
    twice = {name: where for name, where in held.items() if len(where) > 1}
    found = [d for here in per_root for d in here if d.name not in twice]
    return found, twice


def sweep(
    root: Path | list[Path] | None = None,
    *,
    duplicates_out: dict[str, list[Path]] | None = None,
) -> list[dict]:
    """Scan every repo under one or more Projects roots. Returns all hits, both classes."""
    roots = projects_roots() if root is None else ([root] if isinstance(root, Path) else list(root))
    found, twice = _collect_repo_dirs(roots)
    if duplicates_out is not None:
        duplicates_out.update(twice)
    hits: list[dict] = []
    for repo_dir in found:
        for rel_glob in SCAN_GLOBS:
            base, _, pattern = rel_glob.rpartition("/")
            target_dir = repo_dir / base
            if not target_dir.is_dir():
                continue
            for md in sorted(target_dir.glob(pattern)):
                hits.extend(scan_file(md, repo_dir.name))
    return hits


def format_report(hits: list[dict]) -> str:
    findings = [h for h in hits if h["class"] == "instructor"]
    guards = [h for h in hits if h["class"] == "guard"]

    lines: list[str] = []
    if findings:
        lines.append(
            f"FINDINGS — {len(findings)} banned-command INSTRUCTION(s) "
            "in rendered agent-facing files:"
        )
        for h in findings:
            lines.append(
                f"  {h['repo']}/{h['file']}:{h['line']}  [{h['token']}]"
            )
            lines.append(f"    {h['text']}")
    else:
        lines.append("No banned-command instructions found.")
    lines.append(
        f"(guards/prohibition text correctly excluded: {len(guards)} line(s) "
        f"across {len({h['path'] for h in guards})} file(s))"
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Sweep rendered per-repo command/skill files for banned-command instructions",
    )
    parser.add_argument(
        "--root",
        type=Path,
        action="append",
        default=None,
        help="Projects root to scan (repeatable; default: configured Projects roots)",
    )
    parser.add_argument("--json", action="store_true", help="Emit all hits as JSON")
    args = parser.parse_args(argv)

    try:
        roots = args.root if args.root else projects_roots()
    except RuntimeError as exc:
        cause = str(exc)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="banned-command sweep failed: broken roots configuration",
            where="tools/banned_command_sweep.py:main",
            cause=cause,
            consequence="sweep aborted with exit 2",
        )
        return 2

    missing = missing_roots(roots)
    if missing:
        cause = f"root is not a directory: {', '.join(str(r) for r in missing)}"
        print(f"ERROR: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="banned-command sweep failed: root missing",
            where="tools/banned_command_sweep.py:main",
            cause=cause,
            consequence="sweep aborted with exit 2",
        )
        return 2

    try:
        twice: dict[str, list[Path]] = {}
        hits = sweep(roots, duplicates_out=twice)
        findings = [h for h in hits if h["class"] == "instructor"]

        if twice:
            print(
                "ERROR: duplicate repository name(s) under multiple Projects roots (not judged):",
                file=sys.stderr,
            )
            for name, dup_roots in sorted(twice.items()):
                copies = ", ".join(str(r / name) for r in dup_roots)
                print(f"  {name}: {copies}", file=sys.stderr)

        if args.json:
            payload: dict = {"hits": hits, "finding_count": len(findings)}
            if twice:
                payload["duplicates"] = {
                    name: [str(r / name) for r in dup_roots]
                    for name, dup_roots in sorted(twice.items())
                }
            print(json.dumps(payload, indent=2))
        else:
            print(format_report(hits))
    except Exception as exc:  # noqa: BLE001
        cause = f"{type(exc).__name__}: {exc}"
        print(f"ERROR: banned-command sweep failed: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="banned-command sweep failed",
            where="tools/banned_command_sweep.py:main",
            cause=cause,
            consequence="sweep aborted with exit 2",
        )
        return 2

    return 1 if (findings or twice) else 0


if __name__ == "__main__":
    sys.exit(main())
