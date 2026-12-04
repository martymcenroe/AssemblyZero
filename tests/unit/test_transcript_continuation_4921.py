"""#4921: an operator turn's continuation lines reach .user and .clean.

``is_garbage`` judges one line at a time, and the second and later lines of
an operator turn carry no prompt glyph, so a continuation line such as
``Wait`` or ``Merged 3 PRs today`` looked exactly like spinner chrome and was
deleted. ``clean_transcript`` now tracks the operator turn with the same
boundaries ``extract_user_input`` uses and keeps the lines inside it.

Every transcript here is made-up text in pytest's ``tmp_path``, run through
``tools/clean_transcript.py`` as a child process; no real transcript is read.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parents[2] / "tools"

CONTINUATION = [
    "Wait",
    "Proceed",
    "Merged 3 PRs today",
    "Running in the background is what you told me",
]


def _run(tmp_path: Path, lines: list[str]) -> tuple[list[str], list[str]]:
    raw = tmp_path / "session.raw"
    raw.write_text("\n".join(lines) + "\n", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(TOOLS_DIR / "clean_transcript.py"), str(raw)],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    clean = (tmp_path / "session.clean").read_text(encoding="utf-8").splitlines()
    user = (tmp_path / "session.user").read_text(encoding="utf-8").splitlines()
    return clean, user


class TestOperatorContinuationLines:
    """R1: lines inside an operator turn reach .user unfiltered."""

    def test_all_four_continuation_lines_reach_the_user_record(self, tmp_path: Path) -> None:
        transcript = ["❯ Two things", *CONTINUATION, "● Understood."]
        clean, user = _run(tmp_path, transcript)

        assert user == ["Two things", *CONTINUATION]
        for line in CONTINUATION:
            assert line in clean, line

    def test_a_continuation_line_survives_a_turn_that_follows_a_reply(self, tmp_path: Path) -> None:
        transcript = [
            "❯ First question",
            "● First answer.",
            "❯ Second thing",
            "Wait",
            "  ⎿  Read 3 files",
        ]
        _clean, user = _run(tmp_path, transcript)

        assert [line for line in user if line] == ["First question", "Second thing", "Wait"]


class TestChromeOutsideAnOperatorTurn:
    """R2: chrome outside an operator turn is still removed."""

    CHROME = ("Wait", "✶ Pondering…", "Running in the background")

    def test_chrome_after_a_reply_is_removed(self, tmp_path: Path) -> None:
        transcript = ["❯ Two things", *CONTINUATION, "● Understood.", *self.CHROME]
        clean, user = _run(tmp_path, transcript)

        after_reply = clean[clean.index("● Understood.") + 1 :]
        for chrome in self.CHROME:
            assert chrome not in after_reply, chrome
        assert "✶ Pondering…" not in clean
        assert "Running in the background" not in clean
        assert user == ["Two things", *CONTINUATION]

    def test_a_blank_line_ends_the_turn(self, tmp_path: Path) -> None:
        transcript = ["❯ Two things", "Proceed", "", "Wait", "● Understood."]
        clean, user = _run(tmp_path, transcript)

        assert "Wait" not in clean
        assert user == ["Two things", "Proceed"]

    def test_a_spinner_glyph_line_ends_the_turn(self, tmp_path: Path) -> None:
        transcript = ["❯ Two things", "Proceed", "✶ Pondering…", "Wait", "● Understood."]
        clean, user = _run(tmp_path, transcript)

        assert "✶ Pondering…" not in clean
        assert "Wait" not in clean
        assert user == ["Two things", "Proceed"]

    def test_a_menu_line_with_the_prompt_glyph_opens_no_turn(self, tmp_path: Path) -> None:
        transcript = ["● Run it?", "❯ 1. Yes", "Wait", "● Running."]
        clean, user = _run(tmp_path, transcript)

        assert "❯ 1. Yes" not in clean
        assert "Wait" not in clean
        assert [line for line in user if line] == []
