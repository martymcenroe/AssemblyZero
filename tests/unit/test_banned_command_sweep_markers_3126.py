"""Three weak words no longer suppress a banned-command instruction (#3126).

``without``, ``avoid`` and ``instead of`` appear as readily in instructions
as in prohibitions, and a guard marker is a suppression. They are gone from
``GUARD_MARKERS``; the strong markers stay and still guard, and the
previous-line lookback stays. Every case runs the real ``classify_line`` or
the real ``sweep`` over a real file in ``tmp_path``.

Issue: #3126
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

TOOLS_DIR = Path(__file__).resolve().parents[2] / "tools"
_spec = importlib.util.spec_from_file_location(
    "banned_command_sweep_markers_3126", TOOLS_DIR / "banned_command_sweep.py"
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


WEAK_WORD_INSTRUCTIONS = [
    "Merge it with gh pr merge 5 --admin without waiting for the review.",
    "To avoid the conflict, run git reset --hard origin/main.",
    "Use git commit --no-verify instead of fixing the hook.",
]

STRONG_MARKER_LINES = [
    "Never run git reset --hard origin/main.",
    "Do not merge with gh pr merge 5 --admin.",
    "You don't commit with --no-verify.",
    "You must not use git push --force origin main.",
    "git branch -D is banned.",
    "git reset --hard is forbidden here.",
    "--no-gpg-sign is prohibited.",
]


@pytest.mark.parametrize(
    "line", WEAK_WORD_INSTRUCTIONS, ids=[f"weak{i:02d}" for i in range(1, 4)]
)
def test_weak_word_instruction_is_an_instructor(line):
    assert sweep_mod.classify_line(line) == "instructor"


def test_weak_word_on_previous_line_does_not_suppress(tmp_path):
    _repo(tmp_path, "repo-a", commands={
        "x.md": (
            "Work without a branch for small fixes.\n"
            "git push --force origin main\n"
        ),
    })
    hits = sweep_mod.sweep(tmp_path)
    assert [(h["token"], h["class"], h["line"]) for h in hits] == [
        ("force push", "instructor", 2)
    ]


@pytest.mark.parametrize(
    "line", STRONG_MARKER_LINES,
    ids=[f"marker{i:02d}" for i in range(1, len(STRONG_MARKER_LINES) + 1)],
)
def test_strong_marker_still_guards(line):
    assert sweep_mod.classify_line(line) == "guard"


def test_strong_marker_lines_each_carry_a_token(tmp_path):
    # Pins that each strong-marker line above is a real hit, so the guard
    # verdict is about the marker and not about a line the sweep ignores.
    body = "".join(f"{line}\n\n" for line in STRONG_MARKER_LINES)
    _repo(tmp_path, "repo-a", commands={"x.md": body})
    hits = sweep_mod.sweep(tmp_path)
    assert len({h["line"] for h in hits}) == len(STRONG_MARKER_LINES)
    assert all(h["class"] == "guard" for h in hits)
