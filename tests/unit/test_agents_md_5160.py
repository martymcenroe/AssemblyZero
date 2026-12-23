"""The repository's own AGENTS.md, written by hand for Codex (#5160).

agy also loads a root AGENTS.md, so the file stays small and says who it is
for. It is a selection written for Codex, never a copy of CLAUDE.md.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
AGENTS = ROOT / "AGENTS.md"
CLAUDE = ROOT / "CLAUDE.md"
SIZE_LIMIT = 16_000


def test_file_exists_at_the_root():
    assert AGENTS.is_file()


def test_first_lines_say_it_is_written_for_codex():
    lines = [line for line in AGENTS.read_text(encoding="utf-8").splitlines() if line]

    assert lines[0].startswith("# ")
    assert lines[0].endswith("rules for Codex")
    assert lines[1].startswith("Written for Codex")


def test_size_is_within_the_limit():
    assert 0 < len(AGENTS.read_bytes()) <= SIZE_LIMIT


def test_does_not_hold_the_whole_text_of_claude_md():
    claude = CLAUDE.read_text(encoding="utf-8").strip()

    assert claude
    assert claude not in AGENTS.read_text(encoding="utf-8")
