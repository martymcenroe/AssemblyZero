#!/usr/bin/env python3
"""
tools/repo_drift_check.py - Detect local-vs-origin drift in repos referenced by a handoff

Surfaced by #1077: when /onboard imports a handoff that touched multiple repos,
the agent inherits a stale assumption about each of those repos' local-vs-origin
state. Drift is silent until the agent tries to merge or push, by which point
recovery is more expensive.

This tool:
  1. Reads a handoff file (a single handoff body OR a handoff-log.md)
  2. Extracts repo references from path patterns, and (#3226) every bare name
     that is a git repository under a Projects root ("AssemblyZero/data/...",
     a status-table cell)
  3. For each unique repo: git fetch (timeout-bounded), then count drift commits
  4. Reports per-repo drift behind/ahead of origin

Output formats:
  - Default: human-readable text (one line per repo with drift)
  - --json:  machine-readable JSON for skill consumption, with
             "candidates_seen" (#3226)
  - --quiet: text mode; prints the drift lines only, never the in-sync list
  - Every text mode ends with one "Checked N repositories ..." line naming what
    was checked and how many candidate names were seen (#3226), unless a repo
    could not be checked: that run's failure goes to stderr (#1566)

Exit codes (#1566, #4927; main returns these four):
  0 -- checked, clean or drift (the report is the answer)
  1 -- usage error (bad handoff path)
  2 -- fetch failed for at least one repo (network/auth -- state UNKNOWN)
  3 -- other check failures only (missing dir, not a git repo, rev-list)

Usage:
  poetry run python tools/repo_drift_check.py --handoff /path/to/handoff-log.md
  poetry run python tools/repo_drift_check.py --handoff /path/to/handoff-body.md --json
"""
import argparse
import json
import os
import re
import string
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from assemblyzero.core import alert
from assemblyzero.core.projects_root import locate_repo, projects_roots, spellings

# Match repo references in handoff bodies, in each spelling of every configured
# Projects root (#3609, #4774: derived, never written out):
#   <root>/<repo> as Git Bash and as WSL write it, and <root>\<repo> as Windows
#   writes it, with or without a trailing separator.
# We also match bare "Projects/<repo>" since handoffs sometimes use shorthand.
# The capture group is the repo name only. We deliberately exclude "." from the
# character class because real repo directory names don't contain dots, and
# admitting "." causes "Projects/CLAUDE.md" -> "CLAUDE.md" false positives.
# #4231: a name followed by ".<ext>" is a file directly under Projects
# (CLAUDE.md, a .log), never a repository, so it is not captured at all.
_NOT_A_FILE = r"(?![A-Za-z0-9_-]|\.[A-Za-z0-9])"  # the first branch stops backtracking to "CLAUD"
# Import-time safe default spellings (checkout parent, reads no config).
_ROOT = spellings()


def _path_patterns_for(roots: list[Path] | None = None) -> list[re.Pattern]:
    """Compile repo-reference regexes across every configured Projects root (#4774)."""
    unix_prefixes: list[str] = []
    win_prefixes: list[str] = []
    seen_unix: set[str] = set()
    seen_win: set[str] = set()

    effective = _effective_roots(roots)
    spelling_sets = [spellings(r) for r in effective]
    # Include the checkout-derived spellings too so handoffs written before a
    # root change (or test fixtures using _ROOT) still parse cleanly.
    spelling_sets.append(_ROOT)

    for sp in spelling_sets:
        for key in ("wsl", "git_bash"):
            prefix = sp[key]
            if prefix not in seen_unix:
                seen_unix.add(prefix)
                unix_prefixes.append(prefix)
        win = sp["windows"]
        if win not in seen_win:
            seen_win.add(win)
            win_prefixes.append(win)

    patterns = [
        re.compile(re.escape(p) + r"/([A-Za-z0-9_-]+)" + _NOT_A_FILE, re.IGNORECASE)
        for p in unix_prefixes
    ]
    patterns.extend(
        re.compile(re.escape(p) + r"\\([A-Za-z0-9_-]+)" + _NOT_A_FILE, re.IGNORECASE)
        for p in win_prefixes
    )
    patterns.append(
        re.compile(r"(?<![A-Za-z0-9_-])Projects/([A-Za-z0-9_-]+)" + _NOT_A_FILE)
    )
    return patterns


# Marker delimiters for the most-recent handoff inside a handoff-log.md.
_HANDOFF_START_RE = re.compile(r"<!--\s*handoff-start\s*-->")
_HANDOFF_END_RE = re.compile(r"<!--\s*handoff-end\s*-->")

# Repo names we never want to count as a real repo (worktree paths, build artifacts).
_REPO_DENYLIST = {
    "node_modules",
    "__pycache__",
    ".git",
    "AppData",
    "OneDrive",
}

# Hard timeout for any git subprocess call (seconds). Network ops should never block /onboard.
_GIT_TIMEOUT = 30

# Optional single-root test override; None reads assemblyzero.core.projects_root.projects_roots().
PROJECTS_ROOT: Path | None = None


def _effective_roots(roots: list[Path] | None = None) -> list[Path]:
    if roots is not None:
        return list(roots)
    if PROJECTS_ROOT is not None:
        return [PROJECTS_ROOT]
    return projects_roots()


def extract_handoff_body(text: str) -> str:
    """
    If the input contains <!-- handoff-start --> ... <!-- handoff-end --> markers,
    return only the LAST such block. Otherwise return the input unchanged.

    This lets the same code path consume a full handoff-log.md or a single
    handoff body the caller already extracted.
    """
    end_matches = list(_HANDOFF_END_RE.finditer(text))
    if not end_matches:
        return text
    last_end = end_matches[-1]

    # Find the start marker preceding this end marker.
    start_match = None
    for m in _HANDOFF_START_RE.finditer(text):
        if m.end() <= last_end.start():
            start_match = m
        else:
            break

    if start_match is None:
        return text
    return text[start_match.end():last_end.start()]


def parse_repo_names(text: str, *, roots: list[Path] | None = None) -> list[str]:
    """
    Pure regex extraction of repo-like names from text. Does NOT validate
    that the names correspond to real directories -- callers that want a
    filesystem-validated list should use `extract_repo_names`.

    Returns unique names, preserving first-seen order.
    """
    seen: dict[str, None] = {}
    for pattern in _path_patterns_for(roots):
        for match in pattern.finditer(text):
            name = match.group(1)
            if not name or name in _REPO_DENYLIST:
                continue
            seen.setdefault(name, None)
    return list(seen.keys())


# The characters of a repo directory name, as in the path patterns above.
_NAME_CHARS = frozenset(string.ascii_letters + string.digits + "_-")


def parse_bare_names(text: str) -> list[str]:
    """Every distinct run of repo-name characters in the text, first-seen order (#3226).

    Handoffs name repositories without a Projects prefix: repo-relative paths
    ("AssemblyZero/data/...") and bare names in status tables. This proposes
    every word as a candidate; `extract_repo_names` keeps only the ones that are
    git repositories under a Projects root. A run followed by ".<alnum>" is a
    file name (CLAUDE.md) and is not proposed.
    """
    seen: dict[str, None] = {}
    i, n = 0, len(text)
    while i < n:
        if text[i] not in _NAME_CHARS:
            i += 1
            continue
        j = i
        while j < n and text[j] in _NAME_CHARS:
            j += 1
        name = text[i:j]
        is_file = j + 1 < n and text[j] == "." and text[j + 1].isalnum()
        if not is_file and name not in _REPO_DENYLIST:
            seen.setdefault(name, None)
        i = j
    return list(seen.keys())


def _is_repo_under(name: str, roots: list[Path]) -> bool:
    """True when <root>/<name> is a git repository or worktree under any root.

    os.path functions return False on any OS error (a name too long for the
    file system), which is the right answer for a word that is not a repo.
    """
    return any(
        os.path.isdir(root / name) and os.path.exists(root / name / ".git")
        for root in roots
    )


def _extract(text: str, roots: list[Path]) -> tuple[list[str], int]:
    """Return (repo names, number of distinct candidate names seen) (#3226)."""
    prefixed = parse_repo_names(text, roots=roots)
    bare = parse_bare_names(text)
    candidates_seen = len(dict.fromkeys(prefixed + bare))
    # A path-prefixed name is kept even when it is not here, so it is reported
    # missing (#4231). A bare name is a repo only when it is one on disk: the
    # words "CLAUDE", "data", "docs" and "main" are not.
    prefixed_set = set(prefixed)
    resolved_bare = [
        name for name in bare if name not in prefixed_set and _is_repo_under(name, roots)
    ]
    return _normalise(prefixed + resolved_bare, roots), candidates_seen


def extract_repo_names(text: str, *, roots: list[Path] | None = None) -> list[str]:
    """
    Return unique repo names from text across all configured Projects roots (#4774).
    Preserves first-seen order: path-prefixed names first, then bare names that
    are git repositories under a root (#3226).

    Worktree-style names (e.g., "AssemblyZero-1077") are normalised to their
    parent repo when the parent exists under any root; otherwise kept as-is so
    we don't silently drop genuinely-named repos that happen to end in -NNNN.
    """
    return _extract(text, _effective_roots(roots))[0]


def _normalise(candidates: list[str], effective: list[Path]) -> list[str]:
    seen: dict[str, None] = {}
    for name in candidates:
        # Worktree normalisation: try stripping a "-NNNN" suffix.
        stripped = re.sub(r"-\d+$", "", name)
        if stripped != name and any((root / stripped).is_dir() for root in effective):
            candidate = stripped
        else:
            # #4231: a repository the handoff names that is not here is
            # reported as missing by check_repo_drift, never dropped: dropping
            # it is how a missing root read as "no drift". File names never
            # reach this point; the patterns do not capture them.
            candidate = name
        seen.setdefault(candidate, None)
    return list(seen.keys())


def _run_git(args: list[str], cwd: Path) -> tuple[int, str, str]:
    """Run a git command, return (returncode, stdout, stderr). Never raises on timeout/error."""
    try:
        result = subprocess.run(
            ["git", "-C", str(cwd), *args],
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT,
            check=False,
        )
        return result.returncode, result.stdout.strip(), result.stderr.strip()
    except subprocess.TimeoutExpired:
        return 124, "", f"timeout after {_GIT_TIMEOUT}s"
    except FileNotFoundError:
        return 127, "", "git executable not found"


def detect_default_branch(repo: Path) -> str:
    """
    Resolve the repo's default branch via origin/HEAD, then local main/master.
    Raises RuntimeError if no default branch can be resolved.
    """
    rc, stdout, err_head = _run_git(
        ["symbolic-ref", "--short", "refs/remotes/origin/HEAD"], repo
    )
    if rc == 0 and stdout.startswith("origin/"):
        return stdout[len("origin/"):]

    for candidate in ("main", "master"):
        rc, _, _ = _run_git(["rev-parse", "--verify", f"refs/heads/{candidate}"], repo)
        if rc == 0:
            return candidate

    cause = f"could not resolve default branch for {repo} (origin/HEAD stderr={err_head!r})"
    alert.alert_operator(
        what=f"detect default branch for {repo.name}",
        where="tools/repo_drift_check.py detect_default_branch",
        cause=cause,
        consequence="refusing to assume 'main' silently; drift check aborted for repo",
        repo=repo.name,
    )
    raise RuntimeError(cause)


def check_repo_drift(name: str, *, roots: list[Path] | None = None) -> dict:
    """Return a dict describing drift state for one repo across all Projects roots (#4774)."""
    effective = _effective_roots(roots)
    try:
        path = locate_repo(name, roots=effective)
    except RuntimeError as exc:
        msg = str(exc)
        status = "duplicate" if "more than one Projects root" in msg else "root_error"
        return {"name": name, "path": "", "status": status, "error": msg}
    result: dict = {"name": name, "path": str(path)}

    if not path.is_dir():
        result["status"] = "missing"
        result["error"] = "path does not exist"
        return result
    if not (path / ".git").exists():
        result["status"] = "not_git"
        result["error"] = ".git not present"
        return result

    try:
        branch = detect_default_branch(path)
    except RuntimeError as exc:
        result["status"] = "branch_error"
        result["error"] = str(exc)
        return result
    result["branch"] = branch

    rc, _, stderr = _run_git(["fetch", "origin", "--quiet"], path)
    if rc != 0:
        result["status"] = "fetch_error"
        result["error"] = stderr or f"git fetch returned {rc}"
        return result

    rc_b, behind, _ = _run_git(["rev-list", "--count", f"{branch}..origin/{branch}"], path)
    rc_a, ahead, _ = _run_git(["rev-list", "--count", f"origin/{branch}..{branch}"], path)
    if rc_b != 0 or rc_a != 0:
        result["status"] = "rev_list_error"
        result["error"] = f"rev-list failed (behind rc={rc_b}, ahead rc={rc_a})"
        return result

    if not behind.strip() or not ahead.strip():
        msg = (
            f"git rev-list returned empty output for {name} "
            f"(behind={behind!r}, ahead={ahead!r})"
        )
        alert.alert_operator(
            what=f"count drift commits for {name}",
            where="tools/repo_drift_check.py check_repo_drift",
            cause=msg,
            consequence="refusing to treat empty rev-list output as 0 commits behind/ahead",
            repo=name,
        )
        raise ValueError(msg)

    behind_n = int(behind)
    ahead_n = int(ahead)
    result["behind"] = behind_n
    result["ahead"] = ahead_n
    if behind_n == 0 and ahead_n == 0:
        result["status"] = "in_sync"
    else:
        result["status"] = "drift"
    return result


def format_text_report(report: dict, quiet: bool) -> str:
    """Render the ANSWER (drift / in-sync) for stdout.

    #1566: error repos are deliberately NOT part of this report — "couldn't
    do my job" belongs on stderr (see format_error_report), so a caller
    capturing stdout under --quiet can never mistake a failed check for a
    clean one.
    """
    lines = []
    drift_repos = [r for r in report["repos"] if r["status"] == "drift"]

    if quiet and not drift_repos:
        return ""

    if not report["repos"]:
        return "No repo references found in handoff body."

    if drift_repos:
        lines.append("Drift detected in handoff-referenced repos:")
        for r in drift_repos:
            parts = []
            if r["behind"]:
                parts.append(f"{r['behind']} behind origin/{r['branch']}")
            if r["ahead"]:
                parts.append(f"{r['ahead']} ahead of origin/{r['branch']}")
            lines.append(f"  {r['name']}: {' / '.join(parts)} -- pull before any local work")

    if not quiet:
        in_sync = [r for r in report["repos"] if r["status"] == "in_sync"]
        if in_sync:
            if lines:
                lines.append("")
            lines.append(f"In sync ({len(in_sync)}): {', '.join(r['name'] for r in in_sync)}")

    return "\n".join(lines)


def format_error_report(report: dict) -> str:
    """Render repos that could NOT be checked, for stderr.

    #1566: emitted unconditionally — --quiet must never silence "the check
    itself failed". The 2026-06-09 incident: an invalidated gh token made
    every fetch fail, --quiet produced empty stdout, and the caller
    reported "no drift" when the true state was "unknown for every repo".
    """
    error_repos = [
        r for r in report["repos"] if r["status"] not in ("in_sync", "drift")
    ]
    if not error_repos:
        return ""
    lines = ["ERROR: Repos that could not be checked:"]
    for r in error_repos:
        lines.append(f"  {r['name']}: {r['status']} ({r.get('error', 'no detail')})")
    return "\n".join(lines)


def format_checked_line(report: dict) -> str:
    """One line naming what was checked and how much the extractor saw (#3226).

    Two repos checked clean and three repos checked clean used to print the
    same nothing under --quiet; this line is what tells them apart.
    """
    names = report["names_extracted"]
    seen = report["candidates_seen"]
    if not names:
        return (
            f"Checked 0 repositories named in the handoff "
            f"({seen} candidate names seen, none is a repository)."
        )
    noun = "repository" if len(names) == 1 else "repositories"
    return (
        f"Checked {len(names)} {noun} named in the handoff: {', '.join(names)} "
        f"({seen} candidate names seen, {len(names)} resolved to {noun})."
    )


def build_report(handoff_text: str, *, roots: list[Path] | None = None) -> dict:
    body = extract_handoff_body(handoff_text)
    names, candidates_seen = _extract(body, _effective_roots(roots))
    repos = [
        check_repo_drift(name) if roots is None else check_repo_drift(name, roots=roots)
        for name in names
    ]
    return {"repos": repos, "names_extracted": names, "candidates_seen": candidates_seen}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.strip().split("\n")[0])
    parser.add_argument("--handoff", required=True, help="Path to handoff-log.md or a handoff body file")
    parser.add_argument("--json", action="store_true", help="Emit JSON instead of text")
    parser.add_argument("--quiet", action="store_true", help="Text mode: only print if drift or errors")
    args = parser.parse_args(argv)

    handoff_path = Path(args.handoff)
    if not handoff_path.is_file():
        print(f"ERROR: handoff file not found: {handoff_path}", file=sys.stderr)
        alert.alert_operator(
            what="open handoff file for repo drift check",
            where="tools/repo_drift_check.py main",
            cause=f"handoff file not found: {handoff_path}",
            consequence="repo drift check aborted with exit code 1",
        )
        return 1

    handoff_text = handoff_path.read_text(encoding="utf-8", errors="replace")
    report = build_report(handoff_text)

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        text = format_text_report(report, quiet=args.quiet)
        if text:
            print(text)

    # #1566: failures to CHECK always reach stderr, in every mode — --quiet
    # only quiets the answer, never the "I couldn't do my job" signal.
    error_text = format_error_report(report)
    if not args.json and not error_text:
        # #3226: say what was looked at, in every text mode, --quiet included.
        # Not when a repo could not be checked: "Checked" would then read as
        # clean, and that run's answer is the stderr report and exit code.
        print(format_checked_line(report))
    if error_text:
        print(error_text, file=sys.stderr)
        alert.alert_operator(
            what="check local-vs-origin drift for handoff repos",
            where="tools/repo_drift_check.py main",
            cause=error_text,
            consequence="one or more repositories could not be checked; exiting non-zero",
        )

    # #1566: distinct exit codes so callers can dispatch on failure class:
    #   0 = checked, clean or drift (the report is the answer)
    #   1 = usage error (bad handoff path)
    #   2 = fetch failed for at least one repo (network/auth — state UNKNOWN)
    #   3 = other check failures only (missing dir, not a git repo, rev-list)
    statuses = {r["status"] for r in report["repos"]}
    if "fetch_error" in statuses:
        return 2
    if statuses - {"in_sync", "drift"}:
        return 3
    return 0


def _cli_entry(argv: list[str] | None = None) -> int:
    """Entry-point wrapper that alerts the operator on unhandled exceptions."""
    try:
        return main(argv)
    except Exception as exc:  # noqa: BLE001
        print(
            f"ERROR: Unhandled exception in repo_drift_check: "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        alert.alert_operator(
            what="run repo drift check CLI",
            where="tools/repo_drift_check.py _cli_entry",
            cause=f"{type(exc).__name__}: {exc}",
            consequence="repo drift check aborted with exit code 1",
        )
        return 1


if __name__ == "__main__":
    sys.exit(_cli_entry())
