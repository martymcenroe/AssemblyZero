#!/usr/bin/env python3
"""tools/lint_per_repo_claude_md.py — Drift detector for per-repo CLAUDE.md files.

Surfaced by #1290 (split from #1259). ADR 0219 (#1258) sets the rule for what
may and may not appear in a per-repo CLAUDE.md. This tool flags drift without
acting on it (read-only audit) so per-repo remediation can be triaged
deliberately.

The 9 drift markers (severity in parens):

  1 [ERROR]   False AssemblyZero/CLAUDE.md rules list (the fabricated list
              signature observed in gh-link-auditor pre-#328 and boostgauge)
  2 [ERROR]   PRE-MERGE GATE references nonexistent orchestrator
  3 [ERROR]   Wrong report filename format ("1{IssueID}" vs "10{IssueID:04d}")
  4 [WARNING] docs/session-logs/ named as cross-session source (should be
              data/handoff-log.md)
  5 [ERROR]   "FIRST: Read AssemblyZero Core Rules" or any variant (per ADR
              0219 Consequence #2, auto-load handles inheritance)
  6 [WARNING] References AssemblyZero in a repo whose .unleashed.json has
              "assemblyZero": false (drift; AZ refs are only legitimate when
              the repo opts in). If .unleashed.json doesn't exist at all, we
              skip this marker — no signal to determine intent.
  7 [WARNING] May duplicate universal CLAUDE.md content (matches phrases
              like "merge sequence" / "enforce_admins" / "banned commands"
              WITHOUT a nearby "override" qualifier). Advisory: legitimate
              per-repo workflow overrides ARE allowed and use the same
              phrases, so this marker hedges via the "override" check.
  8 [ERROR]   Stub (line count < 20)
  9 [WARNING] Hardcoded C:\\Users\\<user>\\... path (should be parameterized
              via config.projects_root())

Heuristic notes:

- Markers 6 + 7 are WARNING (not ERROR) because both have legitimate
  override paths (Aletheia overrides the merge-sequence rule deliberately
  per its CLAUDE.md). Operator decides whether each WARNING is real drift.
- Marker 7 specifically checks that "override" doesn't appear within ±200
  chars of any match. Designed to NOT false-positive on Aletheia's
  documented override.

Output:

  - text (default): one line per repo + summary + marker totals
  - json: machine-readable, designed for piping into per-repo issue filers

Exit codes:

  0  — all repos pass (no drift, no missing, no stub)
  1  — argument error (projects root not found, allowlist unreadable)
  2  — one or more repos have drift / missing / stub status

Usage:

  poetry run python tools/lint_per_repo_claude_md.py
  poetry run python tools/lint_per_repo_claude_md.py --json
  poetry run python tools/lint_per_repo_claude_md.py --allowlist allowlist.txt

Related:

  - ADR 0219 (#1258) — the rule this enforces
  - #1259 (parent, split into per-concern issues)
  - #1290 — this tool
  - unleashed#656 — private fleet audit queue (downstream consumer)
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from assemblyzero.core import alert
from assemblyzero.core.projects_root import projects_roots, repositories

# ────────────────────────────────────────────────────────────────────
# Detector regexes
# ────────────────────────────────────────────────────────────────────

# Marker 1: the fabricated AZ-rules-list signature observed in drifted repos.
# Targets the "claims AZ/CLAUDE.md contains <X>" pattern where <X> is one of
# the false-claim items historically listed.
RE_FALSE_AZ_RULES = re.compile(
    r"AssemblyZero[/\\]CLAUDE\.md.*"
    r"(bash-command rules|visible self-check|worktree isolation|"
    r"decision-making protocol)",
    re.IGNORECASE | re.DOTALL,
)

# Marker 2: PRE-MERGE GATE references nonexistent orchestrator wait.
RE_ORCHESTRATOR_GATE = re.compile(
    r"PRE[-_ ]MERGE GATE.*orchestrator|"
    r"wait for orchestrator.*review",
    re.IGNORECASE | re.DOTALL,
)

# Marker 3: wrong report filename format.
# Real format is 10{IssueID:04d}; wrong is 1{IssueID}. We match the bare
# wrong pattern (e.g. "1{IssueID}" in a path or string template).
RE_WRONG_REPORT_FORMAT = re.compile(
    r"`?1\{IssueID\}|1\{issue_id\}",
    re.IGNORECASE,
)

# Marker 4: docs/session-logs/ named as cross-session source.
RE_SESSION_LOGS_AS_SOURCE = re.compile(
    r"docs/session-logs/.*(cross.session|previous session|continuity)|"
    r"(cross.session|previous session|continuity).*docs/session-logs/",
    re.IGNORECASE | re.DOTALL,
)

# Marker 5: "FIRST: Read AssemblyZero Core Rules" or variant.
RE_FIRST_READ_AZ = re.compile(
    r"FIRST[:\s]+Read AssemblyZero|"
    r"FIRST.*read.*AssemblyZero.*(rules|CLAUDE)",
    re.IGNORECASE,
)

# Marker 9: hardcoded user-specific paths.
RE_HARDCODED_USER_PATH = re.compile(r"C:[\\/]Users[\\/][^\\/\s]+[\\/]")

# Project Identifiers block boundaries — used by marker 9 to skip the
# scaffolder-emitted literal path in the Identifiers section, which is
# load-bearing (it IS the project root on this dev machine) and not drift.
RE_IDENTIFIERS_HEADING = re.compile(r"^## Project Identifiers\s*$", re.MULTILINE)
RE_NEXT_H2 = re.compile(r"^## ", re.MULTILINE)

# Marker 7: phrases that indicate restated universal-CLAUDE.md content.
# These are ADVISORY — legitimate per-repo overrides use the same phrases
# (e.g., Aletheia overrides the merge sequence), so we hedge via the
# "override" proximity check below.
UNIVERSAL_DUPE_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"merge sequence", re.IGNORECASE),
    re.compile(r"Closes #N must appear in ALL THREE", re.IGNORECASE),
    re.compile(r"enforce_admins.*?true", re.IGNORECASE),
    re.compile(r"\bbanned commands\b", re.IGNORECASE),
]

# How far to look on either side of a dupe match for the "override" qualifier
# that legitimizes the restatement.
OVERRIDE_PROXIMITY_CHARS = 200
RE_OVERRIDE = re.compile(r"override", re.IGNORECASE)

# #1307: second hedge — explanatory-paragraph exception. A paragraph that
# names the auto-load mechanism, ADR 0219, or the universal CLAUDE.md is
# explaining what lives elsewhere, not restating it. Same proximity window
# as the override hedge.
RE_EXPLANATORY = re.compile(
    r"auto-loaded|ADR\s*0219|universal\s+CLAUDE\.md",
    re.IGNORECASE,
)

STUB_LINE_THRESHOLD = 20


# ────────────────────────────────────────────────────────────────────
# Data classes
# ────────────────────────────────────────────────────────────────────


@dataclass
class Finding:
    marker: int
    severity: str  # 'ERROR' | 'WARNING'
    description: str
    evidence: str | None = None  # short excerpt from the file


@dataclass
class RepoResult:
    repo_name: str
    claude_md_path: Path
    status: str  # 'PASS' | 'DRIFT' | 'MISSING' | 'STUB' | 'SKIPPED'
    line_count: int = 0
    findings: list[Finding] = field(default_factory=list)
    unleashed_assemblyzero: bool | None = None  # from .unleashed.json
    # #1343: when SKIPPED, names why (allowlisted | not-a-git-repo | worktree | wiki-sidecar)
    skipped_reason: str | None = None
    # #3184: for a verdict read from origin/main, when the clone last fetched
    # (None with fetch_read true means never: the clone has no FETCH_HEAD).
    last_fetch: datetime | None = None
    fetch_read: bool = False


# ────────────────────────────────────────────────────────────────────
# Detectors
# ────────────────────────────────────────────────────────────────────


def load_unleashed_assemblyzero(repo_root: Path) -> bool | None:
    """Read `.unleashed.json:assemblyZero`. Returns None if file or key missing."""
    cfg = repo_root / ".unleashed.json"
    if not cfg.exists():
        return None
    try:
        data = json.loads(cfg.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        alert.alert_operator(
            what=f"read repository marker config {cfg}",
            where="tools/lint_per_repo_claude_md.py load_unleashed_assemblyzero",
            cause=f"{type(exc).__name__}: {exc}",
            consequence="marker 6 drift check cannot be evaluated; linting aborted",
            repo=repo_root.name,
        )
        raise RuntimeError(f"Failed to read {cfg}: {exc}") from exc
    val = data.get("assemblyZero")
    return val if isinstance(val, bool) else None


def _match_excerpt(text: str, m: re.Match[str], context: int = 60) -> str:
    """Return a short excerpt around a regex match for evidence display."""
    start = max(0, m.start() - context)
    end = min(len(text), m.end() + context)
    excerpt = text[start:end].replace("\n", " ").strip()
    return f"...{excerpt}..."


def _strip_identifiers_block(text: str) -> str:
    """Return text with the `## Project Identifiers` section removed.

    Used by marker 9 to ignore the scaffolder-emitted literal Windows path
    that appears in every per-repo CLAUDE.md's Identifiers block (e.g.
    `C:\\Users\\<user>\\Projects\\boostgauge`). That literal IS the project
    root on this dev machine — load-bearing, not drift. Marker 9 should
    only fire on `C:\\Users\\<user>\\...` occurrences OUTSIDE this block
    (in body prose, example commands, etc.).

    If the file has no `## Project Identifiers` heading, returns the
    original text unchanged (no exception to apply).

    Block boundaries: starts at the `## Project Identifiers` line, ends
    at the next `## ` heading or EOF.
    """
    m = RE_IDENTIFIERS_HEADING.search(text)
    if not m:
        return text
    start = m.start()
    rest = text[m.end():]
    next_m = RE_NEXT_H2.search(rest)
    end = m.end() + next_m.start() if next_m else len(text)
    return text[:start] + text[end:]


_ORIGIN_MAIN_ABSENT_MARKERS = (
    "does not exist in 'origin/main'",
    "exists on disk, but not in 'origin/main'",
    "invalid object name 'origin/main'",
    "unknown revision or path not in the working tree",
)


def read_claude_md_text(
    claude_md: Path,
    repo_root: Path,
    source: str,
) -> str | None:
    """Read CLAUDE.md content from the configured source.

    Returns None if the source has no CLAUDE.md (caller interprets as MISSING).

    Sources:
      - "working-tree": read from `claude_md` on disk
      - "origin-main": read via `git show origin/main:CLAUDE.md` so lint
        reflects the canonical branch's CLAUDE.md regardless of the
        currently-checked-out local branch (#1302). Returns None if
        `origin/main` does not exist or has no CLAUDE.md at its root; raises
        RuntimeError and alerts the operator on any other git failure.

    Note: `origin-main` does NOT fetch — it reads whatever the last
    `git fetch` saw. Run `git fetch --all` first if you want fresh data.
    A scan from origin/main records and prints each clone's last fetch
    (`last_fetch_time`), so the output says how fresh each verdict is (#3184).
    """
    if source == "working-tree":
        if not claude_md.exists():
            return None
        return claude_md.read_text(encoding="utf-8", errors="replace")

    if source == "origin-main":
        try:
            result = subprocess.run(
                ["git", "-C", str(repo_root), "show", "origin/main:CLAUDE.md"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            alert.alert_operator(
                what=f"read origin/main:CLAUDE.md for {repo_root.name}",
                where="tools/lint_per_repo_claude_md.py read_claude_md_text",
                cause=f"{type(exc).__name__}: {exc}",
                consequence="cannot verify canonical CLAUDE.md; linting aborted",
                repo=repo_root.name,
            )
            raise RuntimeError(
                f"git show origin/main:CLAUDE.md failed for {repo_root}: {exc}"
            ) from exc
        if result.returncode != 0:
            stderr_text = (result.stderr or "").strip()
            if any(marker in stderr_text for marker in _ORIGIN_MAIN_ABSENT_MARKERS):
                return None
            alert.alert_operator(
                what=f"read origin/main:CLAUDE.md for {repo_root.name}",
                where="tools/lint_per_repo_claude_md.py read_claude_md_text",
                cause=(
                    f"git show exited {result.returncode}: "
                    f"{stderr_text or '(no stderr)'}"
                ),
                consequence="git failure not treated as MISSING; linting aborted",
                repo=repo_root.name,
            )
            raise RuntimeError(
                f"git show origin/main:CLAUDE.md failed for {repo_root} "
                f"(rc={result.returncode}): {stderr_text or '(no stderr)'}"
            )
        return result.stdout

    raise ValueError(f"Unknown source: {source!r}")


def last_fetch_time(repo_root: Path) -> datetime | None:
    """When the clone at ``repo_root`` last fetched, from its FETCH_HEAD (#3184).

    Returns the modification time of ``<git dir>/FETCH_HEAD`` in UTC, or None
    when the clone has never fetched (no FETCH_HEAD). Alerts the operator and
    raises RuntimeError when git cannot name the clone's git directory.
    """
    try:
        result = subprocess.run(
            ["git", "-C", str(repo_root), "rev-parse", "--absolute-git-dir"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        alert.alert_operator(
            what=f"read the last fetch time for {repo_root.name}",
            where="tools/lint_per_repo_claude_md.py last_fetch_time",
            cause=f"{type(exc).__name__}: {exc}",
            consequence="cannot say how fresh origin/main is; linting aborted",
            repo=repo_root.name,
        )
        raise RuntimeError(
            f"git rev-parse --absolute-git-dir failed for {repo_root}: {exc}"
        ) from exc
    if result.returncode != 0:
        stderr_text = (result.stderr or "").strip() or "(no stderr)"
        alert.alert_operator(
            what=f"read the last fetch time for {repo_root.name}",
            where="tools/lint_per_repo_claude_md.py last_fetch_time",
            cause=f"git rev-parse --absolute-git-dir exited {result.returncode}: {stderr_text}",
            consequence="cannot say how fresh origin/main is; linting aborted",
            repo=repo_root.name,
        )
        raise RuntimeError(
            f"git rev-parse --absolute-git-dir failed for {repo_root} "
            f"(rc={result.returncode}): {stderr_text}"
        )
    fetch_head = Path(result.stdout.strip()) / "FETCH_HEAD"
    if not fetch_head.exists():
        return None
    return datetime.fromtimestamp(fetch_head.stat().st_mtime, tz=UTC)


def detect_drift(
    claude_md: Path,
    repo_root: Path,
    source: str = "working-tree",
) -> RepoResult:
    """Run all 9 detectors against a single CLAUDE.md and return findings.

    The `source` kwarg controls where the CLAUDE.md text comes from:
      - "working-tree" (default for backward compat): read from disk at `claude_md`
      - "origin-main": read via `git show origin/main:CLAUDE.md` so lint
        reflects what's on the canonical branch regardless of which local
        branch is currently checked out (#1302). Returns MISSING if
        origin/main does not have CLAUDE.md (or origin/main does not exist).

    Note: when called from main(), the CLI default is "origin-main" — this
    backward-compatible function default exists so the existing test suite
    (40 tests using tmp_path repos without git remotes) continues to work.
    """
    result = RepoResult(
        repo_name=repo_root.name,
        claude_md_path=claude_md,
        status="PASS",
    )

    text = read_claude_md_text(claude_md, repo_root, source)
    if text is None:
        result.status = "MISSING"
        return result

    result.line_count = len(text.splitlines())
    result.unleashed_assemblyzero = load_unleashed_assemblyzero(repo_root)

    # Marker 8: stub (line count < 20). Don't return early — continue
    # detection on stub files; multiple markers can coexist.
    if result.line_count < STUB_LINE_THRESHOLD:
        result.findings.append(Finding(
            8, "ERROR",
            f"Stub (line count {result.line_count} < {STUB_LINE_THRESHOLD})",
        ))

    # Marker 1: false AZ-rules-list signature.
    m = RE_FALSE_AZ_RULES.search(text)
    if m:
        result.findings.append(Finding(
            1, "ERROR",
            "False AssemblyZero/CLAUDE.md rules list",
            _match_excerpt(text, m),
        ))

    # Marker 2: PRE-MERGE GATE / orchestrator wait.
    m = RE_ORCHESTRATOR_GATE.search(text)
    if m:
        result.findings.append(Finding(
            2, "ERROR",
            "PRE-MERGE GATE references nonexistent orchestrator",
            _match_excerpt(text, m),
        ))

    # Marker 3: wrong report filename format.
    m = RE_WRONG_REPORT_FORMAT.search(text)
    if m:
        result.findings.append(Finding(
            3, "ERROR",
            "Wrong report filename format (1{IssueID} vs 10{IssueID:04d})",
            _match_excerpt(text, m),
        ))

    # Marker 4: docs/session-logs/ as cross-session source.
    m = RE_SESSION_LOGS_AS_SOURCE.search(text)
    if m:
        result.findings.append(Finding(
            4, "WARNING",
            "docs/session-logs/ named as cross-session source "
            "(should be data/handoff-log.md)",
            _match_excerpt(text, m),
        ))

    # Marker 5: "FIRST: Read AssemblyZero..."
    m = RE_FIRST_READ_AZ.search(text)
    if m:
        result.findings.append(Finding(
            5, "ERROR",
            'Tells agent to "FIRST: Read AssemblyZero..." '
            "(per ADR 0219 Consequence #2, auto-load handles inheritance)",
            _match_excerpt(text, m),
        ))

    # Marker 6: AZ refs in a repo that has explicitly opted OUT of AZ
    # workflow. Skip if .unleashed.json doesn't exist at all (no signal).
    if result.unleashed_assemblyzero is False:
        m = re.search(r"\bAssemblyZero\b", text)
        if m:
            result.findings.append(Finding(
                6, "WARNING",
                "References AssemblyZero but .unleashed.json:assemblyZero=false",
                _match_excerpt(text, m),
            ))

    # Marker 7: duplication of universal-CLAUDE.md content. Each pattern is
    # checked; for each match, we look ±200 chars for an "override"
    # qualifier. Only fire if no override is nearby — legitimate per-repo
    # overrides (Aletheia's documented merge-sequence override) won't trip.
    for pattern in UNIVERSAL_DUPE_PATTERNS:
        for m in pattern.finditer(text):
            window_start = max(0, m.start() - OVERRIDE_PROXIMITY_CHARS)
            window_end = m.end() + OVERRIDE_PROXIMITY_CHARS
            window = text[window_start:window_end]
            # Existing hedge: "override" qualifier nearby = legitimate per-repo override
            if RE_OVERRIDE.search(window):
                continue
            # #1307 hedge: explanatory keyword nearby ("auto-loaded" / "ADR 0219" /
            # "universal CLAUDE.md") = paragraph is describing what lives elsewhere,
            # not restating it
            if RE_EXPLANATORY.search(window):
                continue
            result.findings.append(Finding(
                7, "WARNING",
                f"May duplicate universal CLAUDE.md content "
                f"(pattern: {pattern.pattern!r})",
                _match_excerpt(text, m),
            ))
            break  # one finding per pattern is enough

    # Marker 9: hardcoded user-directory paths. Skip the Project Identifiers block —
    # the literal Windows path there is scaffolder-emitted (load-bearing),
    # not drift. Only fires on occurrences OUTSIDE the Identifiers block.
    text_excl_identifiers = _strip_identifiers_block(text)
    m = RE_HARDCODED_USER_PATH.search(text_excl_identifiers)
    if m:
        result.findings.append(Finding(
            9, "WARNING",
            "Hardcoded C:\\Users\\<user>\\... path outside Project "
            "Identifiers block (should be parameterized via "
            "config.projects_root())",
            _match_excerpt(text_excl_identifiers, m),
        ))

    # Decide final status. STUB takes precedence over DRIFT for display
    # (an under-threshold file is more fundamentally broken than a drifted
    # one), but stub-AND-drifted files keep both findings.
    if result.line_count < STUB_LINE_THRESHOLD:
        result.status = "STUB"
    elif result.findings:
        result.status = "DRIFT"

    return result


# ────────────────────────────────────────────────────────────────────
# Fleet scan + output
# ────────────────────────────────────────────────────────────────────


def load_allowlist(allowlist_path: Path | None) -> set[str]:
    """Load repo names to skip. Blank lines and # comments ignored."""
    if allowlist_path is None:
        return set()
    if not allowlist_path.exists():
        raise FileNotFoundError(f"Allowlist file not found: {allowlist_path}")
    out: set[str] = set()
    for raw in allowlist_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        out.add(line)
    return out


def scan_fleet(
    projects_root: Path | list[Path],
    allowlist: set[str],
    show_skipped: bool = False,
    source: str = "working-tree",
) -> list[RepoResult]:
    """Scan every {root}/*/CLAUDE.md across all Projects roots (#4774).

    #1343 filters (silently excluded unless show_skipped=True):
    - Non-git directories (no .git present) — not a repo
    - Worktree directories (.git is a file, not a dir) — already linted via parent
    - Wiki sidecar repos (name ends in .wiki) — out of ADR 0219 scope

    #4774 multi-root guarantees:
    - Any missing root raises RuntimeError naming the missing root before scanning.
    - Any repository name present under more than one root is reported as
      DUPLICATE and is never judged on either copy.

    Existing behavior (visible regardless of show_skipped):
    - Allowlisted repos — explicit operator-curated skip, shown as SKIPPED

    The `source` kwarg is passed through to `detect_drift` (see #1302).
    """
    roots = [projects_root] if isinstance(projects_root, Path) else list(projects_root)
    found, twice = repositories(roots)

    results: list[RepoResult] = []
    for name, dup_roots in sorted(twice.items()):
        copies = ", ".join(str(r / name) for r in dup_roots)
        results.append(RepoResult(
            repo_name=name,
            claude_md_path=dup_roots[0] / name / "CLAUDE.md",
            status="DUPLICATE",
            skipped_reason=f"present under multiple roots: {copies}",
        ))

    if show_skipped:
        for root in roots:
            for entry in sorted(root.iterdir()):
                if not entry.is_dir() or entry.name.startswith("."):
                    continue
                git_path = entry / ".git"
                if not git_path.exists():
                    results.append(RepoResult(
                        repo_name=entry.name,
                        claude_md_path=entry / "CLAUDE.md",
                        status="SKIPPED",
                        skipped_reason="not-a-git-repo",
                    ))
                elif git_path.is_file():
                    results.append(RepoResult(
                        repo_name=entry.name,
                        claude_md_path=entry / "CLAUDE.md",
                        status="SKIPPED",
                        skipped_reason="worktree",
                    ))

    for repo_dir in found:
        if repo_dir.name.startswith("."):
            continue

        # #1343: filter wiki sidecars (name ends in .wiki)
        if repo_dir.name.endswith(".wiki"):
            if show_skipped:
                results.append(RepoResult(
                    repo_name=repo_dir.name,
                    claude_md_path=repo_dir / "CLAUDE.md",
                    status="SKIPPED",
                    skipped_reason="wiki-sidecar",
                ))
            continue

        # Existing: allowlist (always visible)
        if repo_dir.name in allowlist:
            results.append(RepoResult(
                repo_name=repo_dir.name,
                claude_md_path=repo_dir / "CLAUDE.md",
                status="SKIPPED",
                skipped_reason="allowlisted",
            ))
            continue

        claude_md = repo_dir / "CLAUDE.md"
        result = detect_drift(claude_md, repo_dir, source=source)
        if source == "origin-main":
            # #3184: say how fresh the origin/main ref behind this verdict is.
            result.last_fetch = last_fetch_time(repo_dir)
            result.fetch_read = True
        results.append(result)
    return results


def _fetch_when(r: RepoResult) -> str:
    """When the row's clone last fetched, for the text output (#3184)."""
    if r.last_fetch is None:
        return "never (no FETCH_HEAD)"
    return r.last_fetch.strftime("%Y-%m-%d %H:%M UTC")


def _oldest_fetch_line(results: list[RepoResult]) -> str | None:
    """Name the row whose origin/main was fetched longest ago (#3184).

    A never-fetched clone is the oldest; a tie goes to the first in results.
    None when no row read its fetch time.
    """
    read = [r for r in results if r.fetch_read]
    if not read:
        return None
    never = [r for r in read if r.last_fetch is None]
    if never:
        return f"Oldest origin/main fetch: {never[0].repo_name}, {_fetch_when(never[0])}"
    oldest = min(read, key=lambda r: r.last_fetch)
    days = (datetime.now(UTC) - oldest.last_fetch).days
    return (
        f"Oldest origin/main fetch: {oldest.repo_name}, {_fetch_when(oldest)}, "
        f"{days} days ago"
    )


def format_text(results: list[RepoResult]) -> str:
    lines: list[str] = []
    for r in results:
        if r.status == "PASS":
            tag = "PASS"
        elif r.status == "MISSING":
            tag = "MISSING"
        elif r.status == "SKIPPED":
            reason = r.skipped_reason or "allowlisted"
            tag = f"SKIPPED ({reason})"
        elif r.status == "STUB":
            marker_ids = ",".join(str(f.marker) for f in r.findings)
            tag = f"STUB({r.line_count} lines; markers: {marker_ids})"
        elif r.status == "DRIFT":
            marker_ids = ",".join(str(f.marker) for f in r.findings)
            errs = sum(1 for f in r.findings if f.severity == "ERROR")
            warns = sum(1 for f in r.findings if f.severity == "WARNING")
            tag = f"DRIFT(markers: {marker_ids}; E:{errs}/W:{warns})"
        elif r.status == "DUPLICATE":
            tag = f"DUPLICATE ({r.skipped_reason})"
        else:
            tag = r.status
        suffix = f" [origin/main fetched {_fetch_when(r)}]" if r.fetch_read else ""
        lines.append(f"{r.repo_name}: {tag}{suffix}")
    # Summary
    counts: dict[str, int] = {}
    for r in results:
        counts[r.status] = counts.get(r.status, 0) + 1
    lines.append("")
    lines.append(
        f"Summary: {counts.get('PASS', 0)} pass, "
        f"{counts.get('DRIFT', 0)} drift, "
        f"{counts.get('MISSING', 0)} missing, "
        f"{counts.get('STUB', 0)} stub, "
        f"{counts.get('SKIPPED', 0)} skipped "
        f"(total {len(results)})"
    )
    oldest_line = _oldest_fetch_line(results)
    if oldest_line is not None:
        lines.append(oldest_line)
    # Marker totals
    marker_totals: dict[int, int] = {}
    for r in results:
        for f in r.findings:
            marker_totals[f.marker] = marker_totals.get(f.marker, 0) + 1
    if marker_totals:
        lines.append(
            "Marker counts: "
            + ", ".join(f"M{k}={v}" for k, v in sorted(marker_totals.items()))
        )
    return "\n".join(lines)


def format_json(results: list[RepoResult]) -> str:
    out = []
    for r in results:
        out.append({
            "repo": r.repo_name,
            "status": r.status,
            "line_count": r.line_count,
            "unleashed_assemblyzero": r.unleashed_assemblyzero,
            "skipped_reason": r.skipped_reason,
            "origin_main_fetched": (
                None if not r.fetch_read
                else "never" if r.last_fetch is None
                else r.last_fetch.isoformat()
            ),
            "findings": [
                {
                    "marker": f.marker,
                    "severity": f.severity,
                    "description": f.description,
                    "evidence": f.evidence,
                }
                for f in r.findings
            ],
            "claude_md_path": str(r.claude_md_path),
        })
    return json.dumps(out, indent=2)


# ────────────────────────────────────────────────────────────────────
# CLI
# ────────────────────────────────────────────────────────────────────


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Drift detector for per-repo CLAUDE.md files (ADR 0219).",
    )
    parser.add_argument(
        "--projects-root",
        type=Path,
        action="append",
        default=None,
        help="Override projects root (repeatable; default from projects_roots())",
    )
    parser.add_argument(
        "--allowlist",
        type=Path,
        default=None,
        help="File with line-separated repo names to skip "
             "(blank lines and # comments ignored)",
    )
    parser.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        help="Output format (default: text)",
    )
    parser.add_argument(
        "--show-skipped",
        action="store_true",
        help="Include silently-filtered entries (non-git dirs, worktrees, "
             "wiki sidecars) in the output with skipped_reason populated. "
             "Default: silently exclude these. Allowlisted repos are "
             "always shown regardless of this flag.",
    )
    parser.add_argument(
        "--source",
        choices=["origin-main", "working-tree"],
        default="origin-main",
        help="CLAUDE.md text source (#1302). "
             "'origin-main' (default): read via `git show origin/main:CLAUDE.md` "
             "so lint reflects the canonical branch regardless of which local "
             "branch is checked out. Does NOT fetch — reads whatever the last "
             "`git fetch` saw. "
             "The scan prints when each clone last fetched (#3184). "
             "'working-tree': read from disk (legacy behavior; useful when "
             "linting an in-progress edit before push).",
    )
    args = parser.parse_args(argv)

    try:
        roots = args.projects_root if args.projects_root else projects_roots()
        allowlist = load_allowlist(args.allowlist)
        results = scan_fleet(
            roots, allowlist,
            show_skipped=args.show_skipped,
            source=args.source,
        )
    except (FileNotFoundError, RuntimeError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        alert.alert_operator(
            what="scan Projects roots for per-repo CLAUDE.md lint",
            where="tools/lint_per_repo_claude_md.py main",
            cause=f"{type(e).__name__}: {e}",
            consequence="fleet CLAUDE.md lint aborted with exit code 1",
        )
        return 1

    if args.format == "json":
        print(format_json(results))
    else:
        print(format_text(results))

    has_drift = any(
        r.status in ("DRIFT", "STUB", "MISSING", "DUPLICATE") for r in results
    )
    return 2 if has_drift else 0


def _cli_entry(argv: list[str] | None = None) -> int:
    """Entry-point wrapper that alerts the operator on unhandled exceptions."""
    try:
        return main(argv)
    except Exception as exc:  # noqa: BLE001
        print(
            f"ERROR: Unhandled exception in lint_per_repo_claude_md: "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        alert.alert_operator(
            what="run per-repo CLAUDE.md lint CLI",
            where="tools/lint_per_repo_claude_md.py _cli_entry",
            cause=f"{type(exc).__name__}: {exc}",
            consequence="fleet CLAUDE.md lint aborted with exit code 1",
        )
        return 1


if __name__ == "__main__":
    sys.exit(_cli_entry())
