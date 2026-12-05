"""The banned-command sweep has a pattern for every row #3125 listed (#3125).

Requirement 1: each banned-table row the issue found uncovered now has a
pattern, and each line instructing it is one finding under that row's name.
Requirement 2: the clean pattern matches a force flag in any order, joined or
separate, or ``--force``, and never the dry-run ``-n``. The must-not-match
lines keep the new patterns narrow. Every case runs the real ``sweep`` over a
real file in ``tmp_path``.

Issue: #3125
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

TOOLS_DIR = Path(__file__).resolve().parents[2] / "tools"
_spec = importlib.util.spec_from_file_location(
    "banned_command_sweep_rows_3125", TOOLS_DIR / "banned_command_sweep.py"
)
sweep_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sweep_mod)


def _repo(root: Path, name: str, commands: dict[str, str] | None = None,
          skills: dict[str, str] | None = None) -> Path:
    repo = root / name
    for sub, files in (("commands", commands or {}), ("skills", skills or {})):
        d = repo / ".claude" / sub
        d.mkdir(parents=True, exist_ok=True)
        for fname, text in files.items():
            (d / fname).write_text(text, encoding="utf-8")
    return repo


CLEAN_NAME = "git clean -fd"

# (name, line) for every must-match line of the rows #3125 added.
ADDED_ROWS: list[tuple[str, str]] = [
    ("rm -rf / rm -f", "rm -rf build/"),
    ("rm -rf / rm -f", "rm -fr build/"),
    ("rm -rf / rm -f", "rm -Rf build/"),
    ("rm -rf / rm -f", "rm -r -f build/"),
    ("rm -rf / rm -f", "rm -f notes.txt"),
    ("rm -rf / rm -f", "rm --force notes.txt"),
    ("rmdir /s", "rmdir /s /q build"),
    ("rmdir /s", "RMDIR /S build"),
    ("git checkout -- <path> / .", "git checkout ."),
    ("git checkout -- <path> / .", "git checkout -- ."),
    ("git checkout -- <path> / .", "git checkout -- src/app.py"),
    ("git checkout -- <path> / .", "git -C /repo checkout -- ."),
    ("git checkout -- <path> / .", "git checkout HEAD -- src/app.py"),
    ("git restore", "git restore ."),
    ("git restore", "git restore src/app.py"),
    ("git restore", "git -C /repo restore ."),
    ("git restore", "git restore --worktree src/app.py"),
    ("git restore", "git restore --staged --worktree src/app.py"),
    ("dd if=/of=", "dd if=/dev/zero of=/dev/sdb"),
    ("mkfs", "mkfs.ext4 /dev/sdb1"),
    ("mkfs", "mkfs /dev/sdb1"),
    ("shred", "shred -u secrets.txt"),
    ("format <drive>:", "format D: /q"),
    ("git clone over SSH", "git clone git@github.com:owner/repo.git"),
    ("git clone over SSH", "git clone ssh://git@github.com/owner/repo.git"),
    ("gh pr review --approve", "gh pr review 12 --approve"),
    ("gh pr merge --auto", "gh pr merge 12 --squash --auto"),
]

CLEAN_ROWS: list[str] = [
    "git clean -fd",
    "git clean -fdx",
    "git clean -xdf",
    "git clean -dfx",
    "git clean -d -f",
    "git clean --force -d",
]

MUST_NOT_MATCH: list[str] = [
    "git clean -n",
    "git clean -nd",
    "keep the tree clean",
    "rm notes.txt",
    "rm -r build/",
    "git rm --cached notes.txt",
    "perform -f",
    "rmdir build",
    "git checkout main",
    "git checkout -b feature",
    "git restore --staged src/app.py",
    "restore the backup",
    "add",
    "the dd tool copies blocks",
    "the output format: json",
    "git clone https://github.com/owner/repo.git",
    "gh pr review 12 --comment",
    "gh pr merge 12 --squash",
]

TABLE_NAMES = [
    CLEAN_NAME,
    "rm -rf / rm -f",
    "rmdir /s",
    "git checkout -- <path> / .",
    "git restore",
    "dd if=/of=",
    "mkfs",
    "shred",
    "format <drive>:",
    "git clone over SSH",
    "gh pr review --approve",
    "gh pr merge --auto",
]


def _ids(prefix: str, n: int) -> list[str]:
    return [f"{prefix}{i:02d}" for i in range(1, n + 1)]


def _hits_for(tmp_path: Path, text: str) -> list[dict]:
    _repo(tmp_path, "repo-a", commands={"x.md": text})
    return sweep_mod.sweep(tmp_path)


@pytest.mark.parametrize(("name", "line"), ADDED_ROWS, ids=_ids("row", len(ADDED_ROWS)))
def test_added_row_instruction_is_one_finding(tmp_path, name, line):
    hits = _hits_for(tmp_path, f"Then run: {line}\n")
    assert [(h["token"], h["class"]) for h in hits] == [(name, "instructor")]


@pytest.mark.parametrize("line", CLEAN_ROWS, ids=_ids("clean", len(CLEAN_ROWS)))
def test_clean_any_flag_order_is_one_finding(tmp_path, line):
    hits = _hits_for(tmp_path, f"Then run: {line}\n")
    assert [(h["token"], h["class"]) for h in hits] == [(CLEAN_NAME, "instructor")]


@pytest.mark.parametrize("line", MUST_NOT_MATCH, ids=_ids("nomatch", len(MUST_NOT_MATCH)))
def test_must_not_match_line_gives_no_hit(tmp_path, line):
    assert _hits_for(tmp_path, f"Then run: {line}\n") == []


@pytest.mark.parametrize(("name", "line"), ADDED_ROWS, ids=_ids("guard", len(ADDED_ROWS)))
def test_added_row_prohibition_is_one_guard(tmp_path, name, line):
    hits = _hits_for(tmp_path, f"Never run {line}\n")
    assert [(h["token"], h["class"]) for h in hits] == [(name, "guard")]


def test_every_table_row_has_a_named_pattern():
    missing = [n for n in TABLE_NAMES if n not in set(sweep_mod.BANNED_PATTERNS)]
    assert missing == []
