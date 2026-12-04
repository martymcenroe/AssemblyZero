#!/usr/bin/env python3
"""open_issues_vs_main.py: compare every open issue with the code at HEAD (#4439).

Read-only. It lists a repository's open issues with ``gh issue list``,
resolves the files each issue names, and tests whether the code each issue
quotes still appears in those files at HEAD of a local checkout. The report
puts each issue it can judge in one of three groups:

- names a file that is gone: a path the issue names is in the checkout's
  history and not at HEAD;
- quotes code that has mostly changed: fewer than half of its quoted lines
  appear in the named files that exist at HEAD;
- quotes code that still stands: half or more of them appear.

An issue that names no file at HEAD, or quotes nothing, is counted as not
judged. The tool closes, comments on and edits nothing: a changed quote does
not prove a fixed defect, so a person or agent reads each issue in the first
two groups. The report's first line names the commit it ran against.

Code and paths are found by splitting the body on backtick fences and
backticks as plain strings; no regular expression judges an issue.

Usage, in the checkout to compare:
    poetry run python tools/open_issues_vs_main.py --repo martymcenroe/AssemblyZero
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path, PurePosixPath

FENCE = "```"
TICK = "`"

# A quoted line shorter than this (after its whitespace is collapsed) says too
# little to judge by.
MIN_QUOTE = 8

# A span with one of these suffixes and no whitespace is read as a file name.
PATH_SUFFIXES = {
    ".py", ".md", ".json", ".toml", ".yml", ".yaml", ".sh", ".txt",
    ".js", ".ts", ".cfg", ".ini", ".html", ".css", ".ps1",
}

GONE = "Names a file that is gone"
CHANGED = "Quotes code that has mostly changed"
STANDS = "Quotes code that still stands"


class SweepError(Exception):
    """A command the comparison depends on failed."""


def _run(cmd: list[str], cwd: Path | None = None) -> str:
    result = subprocess.run(
        cmd,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if result.returncode != 0:
        raise SweepError(
            f"{' '.join(cmd)} exited {result.returncode}: {result.stderr.strip()}"
        )
    return result.stdout


def split_spans(body: str) -> tuple[list[str], list[str]]:
    """Return (inline code spans, fenced blocks) of a Markdown body.

    A fence's first line is its info string and is dropped. A fence or a
    backtick left unclosed opens no span.
    """
    inline: list[str] = []
    fences: list[str] = []
    parts = body.split(FENCE)
    for index, part in enumerate(parts):
        if index % 2 == 1:
            if index == len(parts) - 1:
                continue
            _info, _newline, block = part.partition("\n")
            fences.append(block)
            continue
        pieces = part.split(TICK)
        for position, piece in enumerate(pieces):
            if position % 2 == 1 and position < len(pieces) - 1 and piece.strip():
                inline.append(piece.strip())
    return inline, fences


def as_path(span: str) -> str | None:
    """The file name a span gives, without a ``:line`` or ``::test`` tail."""
    if not span or any(ch.isspace() for ch in span) or "\\" in span:
        return None
    candidate = span.split(":", 1)[0].removeprefix("./")
    if not candidate or PurePosixPath(candidate).suffix not in PATH_SUFFIXES:
        return None
    return candidate


def _collapse(text: str) -> str:
    return " ".join(text.split())


class Checkout:
    """The files of a git checkout at HEAD, read through git."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.head = _run(["git", "rev-parse", "HEAD"], cwd=root).strip()
        listing = _run(["git", "ls-tree", "-r", "--name-only", "-z", "HEAD"], cwd=root)
        self.files = {name for name in listing.split("\0") if name}
        self.by_name: dict[str, list[str]] = {}
        for name in self.files:
            self.by_name.setdefault(PurePosixPath(name).name, []).append(name)
        self._text: dict[str, str] = {}
        self._in_history: dict[str, bool] = {}

    def resolve(self, candidate: str) -> str | None:
        """The path at HEAD a named file resolves to, or None."""
        if candidate in self.files:
            return candidate
        parts = [part for part in candidate.split("/") if part]
        for start in range(1, len(parts) - 1):
            suffix = "/".join(parts[start:])
            if suffix in self.files:
                return suffix
        matches = self.by_name.get(parts[-1], []) if parts else []
        if len(matches) == 1 and (len(parts) == 1 or candidate.startswith("/")):
            return matches[0]
        return None

    def gone(self, candidate: str) -> bool:
        """Whether a repository-relative path was in history and is not at HEAD."""
        if candidate.startswith("/") or "/" not in candidate:
            return False
        if candidate not in self._in_history:
            last = _run(
                ["git", "--literal-pathspecs", "log", "-1", "--format=%H", "HEAD",
                 "--", candidate],
                cwd=self.root,
            )
            self._in_history[candidate] = bool(last.strip())
        return self._in_history[candidate]

    def text(self, path: str) -> str:
        if path not in self._text:
            self._text[path] = _collapse(_run(["git", "show", f"HEAD:{path}"], cwd=self.root))
        return self._text[path]


def judge(issue: dict, checkout: Checkout) -> tuple[str, str] | None:
    """Return (group, detail) for one issue, or None when it cannot be judged."""
    inline, fences = split_spans(issue.get("body") or "")
    present: list[str] = []
    gone: list[str] = []
    quotes: list[str] = []
    for span in inline:
        candidate = as_path(span)
        if candidate is None:
            if "\n" not in span and len(_collapse(span)) >= MIN_QUOTE:
                quotes.append(_collapse(span))
            continue
        resolved = checkout.resolve(candidate)
        if resolved is not None:
            if resolved not in present:
                present.append(resolved)
        elif checkout.gone(candidate) and candidate not in gone:
            gone.append(candidate)
    for block in fences:
        for line in block.splitlines():
            quote = _collapse(line)
            if len(quote) >= MIN_QUOTE:
                quotes.append(quote)

    if gone:
        return GONE, "gone at HEAD: " + ", ".join(gone)
    if not present or not quotes:
        return None
    found = sum(1 for quote in quotes if any(quote in checkout.text(p) for p in present))
    group = CHANGED if found * 2 < len(quotes) else STANDS
    return group, f"{found} of {len(quotes)} quoted lines found in {', '.join(present)}"


def open_issues(repo: str, limit: int) -> list[dict]:
    out = _run([
        "gh", "issue", "list", "--repo", repo, "--state", "open",
        "--limit", str(limit), "--json", "number,title,body",
    ])
    issues = json.loads(out)
    if len(issues) >= limit:
        raise SweepError(
            f"gh returned {len(issues)} open issues, the --limit of {limit}; "
            f"raise --limit so no open issue is left out"
        )
    return issues


def report(repo: str, checkout: Checkout, issues: list[dict]) -> list[str]:
    groups: dict[str, list[str]] = {GONE: [], CHANGED: [], STANDS: []}
    not_judged = 0
    for issue in sorted(issues, key=lambda item: item["number"]):
        verdict = judge(issue, checkout)
        if verdict is None:
            not_judged += 1
            continue
        group, detail = verdict
        groups[group].append(f"#{issue['number']} {issue['title']}: {detail}")

    lines = [f"Open issues of {repo} compared with HEAD {checkout.head} of {checkout.root}"]
    for group, entries in groups.items():
        lines += ["", f"## {group} ({len(entries)})", *entries]
    lines += [
        "",
        (
            f"Not judged: {not_judged} of {len(issues)} open issues "
            f"(no named file at HEAD, or no quoted code)."
        ),
        "Nothing was closed. Read each issue in the first two groups before acting on it.",
    ]
    return lines


def main(argv: list[str] | None = None) -> int:
    repo_root = Path(__file__).resolve().parents[1]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    from assemblyzero.core import alert

    parser = argparse.ArgumentParser(
        description="Compare every open issue with the code at HEAD (read-only)."
    )
    parser.add_argument("--repo", required=True, help="GitHub repository, owner/name")
    parser.add_argument(
        "--checkout", type=Path, default=Path.cwd(),
        help="local git checkout to compare with (default: the current directory)",
    )
    parser.add_argument(
        "--limit", type=int, default=5000,
        help="most open issues to fetch; reaching it is an error (default 5000)",
    )
    args = parser.parse_args(argv)

    try:
        checkout = Checkout(args.checkout.resolve())
        issues = open_issues(args.repo, args.limit)
        lines = report(args.repo, checkout, issues)
    except (SweepError, OSError) as exc:
        cause = f"{type(exc).__name__}: {exc}"
        print(f"ERROR: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="open_issues_vs_main could not compare issues with HEAD",
            where="tools/open_issues_vs_main.py:main",
            cause=cause,
            consequence="no report; exited 1",
        )
        return 1

    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
