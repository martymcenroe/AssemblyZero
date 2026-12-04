"""The transcript cleaner keeps operator words (#3265, #3266).

#3265: the spinner patterns carried the prompt glyph in their leading class
and made the ellipsis optional, so "❯ Proceed" and "❯ Approved" were deleted as
spinners and never reached the .user record.

#3266: is_garbage matches with ``search``, and "Running in the background",
"Waiting for task" and "Do you want to proceed?" were unanchored, so any line
that mentioned them was deleted whole.

Every transcript here is made-up text written to pytest's tmp_path; no real
transcript folder is read, moved or written.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"


def _filters():
    spec = importlib.util.spec_from_file_location(
        "transcript_filters_3265", TOOLS_DIR / "transcript_filters.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# Operator lines that must survive the filter.
OPERATOR_LINES = [
    "❯ Proceed",
    "❯ Approved",
    "❯ Confirmed",
    "❯ Proceeding with the plan…",
    "❯ Waiting for task 3 is the wrong diagnosis",
    "❯ Running in the background is what you told me and it was wrong",
    "❯ Do you want to proceed? is the prompt I keep getting",
]

# Lines that mention a chrome phrase inside a sentence must survive.
PROSE_LINES = [
    "The hook said Running in the background and then stopped.",
    "I keep seeing Waiting for task in the log.",
    "Then it asks Do you want to proceed? every single time.",
]

# Chrome lines that must still be removed.
CHROME_LINES = [
    "✶ Pondering…",
    "· Thinking… 12",
    "✻ Reticulating…",
    "Running in the background",
    "  ⎿  Running in the background (↓ to manage)",
    "Waiting for task bash_1",
    "  ⎿  Waiting for task",
    "Do you want to proceed?",
    " │ Do you want to proceed?",
]


class TestIsGarbage:
    def test_operator_answers_and_sentences_survive(self) -> None:
        mod = _filters()
        deleted = [line for line in OPERATOR_LINES if mod.is_garbage(line)]
        assert deleted == []

    def test_a_sentence_that_mentions_a_chrome_phrase_survives(self) -> None:
        mod = _filters()
        deleted = [line for line in PROSE_LINES if mod.is_garbage(line)]
        assert deleted == []

    def test_chrome_lines_are_still_removed(self) -> None:
        mod = _filters()
        kept = [line for line in CHROME_LINES if not mod.is_garbage(line)]
        assert kept == []

    def test_a_bare_participle_continuation_line_survives(self) -> None:
        # A continuation line of an operator turn carries no glyph; the
        # verb-alone spinner pattern now needs its ellipsis (#3265).
        mod = _filters()
        assert mod.is_garbage("Approved") is False
        assert mod.is_garbage("Confirmed") is False
        assert mod.is_garbage("Thinking…") is True

    def test_prompt_glyph_is_in_no_pattern_character_class(self) -> None:
        # The docstring rule: the glyph that marks an operator turn is never
        # chrome. Read off each compiled pattern's source text.
        mod = _filters()
        with_glyph = [p.pattern for p in mod.GARBAGE_PATTERNS if "❯" in p.pattern]
        # The one permitted use: the numbered permission menu ("❯ 1. Yes").
        assert with_glyph == [r"^\s*❯\s*\d+\.\s*(?:Yes|No)"]

    def test_unanchored_patterns_are_the_reviewed_distinctive_set(self) -> None:
        # The docstring rule: an unanchored pattern is only safe when its text
        # cannot occur inside ordinary prose. A new unanchored pattern fails
        # here until someone has read it against that rule and listed it.
        mod = _filters()
        unanchored = {p.pattern for p in mod.GARBAGE_PATTERNS if not p.pattern.startswith("^")}
        assert unanchored == {
            r".{0,6}\(thinking\)\s*$",
            r"✗\s*Auto-?update\s*failed",
            r"Auto-?update\s*failed\s*·\s*Try",
            r"⏵+\s*accepteditson",
            r"Esc\s*to\s*cancel\s*·",
            r"Esctocancel",
            r"Doyouwanttoproceed",
            r"Press\s*up\s*to\s*edit\s*queued",
            r"Pressuptoeditqueued",
            r"don'taskagain",
            r"ctrl\+o\s*to\s*(?:expand|see)",
            r"shift\+tab\s+to\s+cyc",
            r"ift\+tab\s+to\s+cyc",
            r"Waitingfortask",
            r"\((?:user|usr|sr)\)\s*$",
            r"No\s*open\s*tabs\s*\.?\s*Navigate\s*to",
            r"Noopentabs",
            r"…\s*\(\d+m?\s*\d*s?\s*·\s*[↑↓]",
        }


class TestCleanTranscriptChildProcess:
    """Runs tools/clean_transcript.py on a made-up .raw in tmp_path."""

    def _run(self, tmp_path: Path, lines: list[str]) -> tuple[list[str], list[str]]:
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

    def test_operator_words_reach_the_user_record(self, tmp_path: Path) -> None:
        transcript = [
            "❯ Proceed",
            "● Merging the branch now.",
            "✶ Pondering…",
            "❯ Approved",
            "● Landing it.",
            "  ⎿  Running in the background (↓ to manage)",
            "❯ Waiting for task 3 is the wrong diagnosis",
            "● Understood, looking again.",
            "Waiting for task bash_1",
            "❯ Running in the background is what you told me and it was wrong",
            "● Fair point.",
            "Do you want to proceed?",
            "❯ Two lines from me",
            "Approved",
            "● Done.",
        ]
        clean, user = self._run(tmp_path, transcript)

        assert [line for line in user if line] == [
            "Proceed",
            "Approved",
            "Waiting for task 3 is the wrong diagnosis",
            "Running in the background is what you told me and it was wrong",
            "Two lines from me",
            "Approved",
        ]
        for chrome in (
            "✶ Pondering…",
            "  ⎿  Running in the background (↓ to manage)",
            "Waiting for task bash_1",
            "Do you want to proceed?",
        ):
            assert chrome not in clean
        assert "● Merging the branch now." in clean
