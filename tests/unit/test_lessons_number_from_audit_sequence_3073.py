"""The lessons file takes the audit directory's next number (#3073).

It numbered itself by counting `*-lessons-learned.md` files: with `001-` and
`002-` present and `001-` deleted, the count gave `002-` again and
`write_text` replaced the survivor. It also kept a private sequence beside
the directory's shared one, so a first lessons file was `001-` in a
directory whose `001-` slot was another node's file. It now takes
`next_file_number(audit_dir)`, as every sibling does.
"""

from __future__ import annotations

import pytest

from assemblyzero.workflows.testing.templates.lessons import generate_lessons_learned


def _state() -> dict:
    """The small state `test_testing_workflow.py` gives the generator."""
    return {
        "iteration_count": 3,
        "coverage_achieved": 87.5,
        "coverage_target": 90,
        "test_files": ["tests/test_feature.py"],
        "implementation_files": ["src/feature.py"],
        "red_phase_output": "mock fixture used",
        "green_phase_output": "5 passed",
        "test_plan_status": "APPROVED",
        "e2e_output": "",
        "skip_e2e": True,
    }


def _audit(tmp_path, *names: str):
    audit_dir = tmp_path / "audit"
    audit_dir.mkdir()
    for name in names:
        (audit_dir / name).write_text(f"{name}\n", encoding="utf-8")
    return audit_dir


def test_an_empty_audit_directory_starts_at_one(tmp_path):
    audit_dir = _audit(tmp_path)
    path = generate_lessons_learned(7, audit_dir, _state(), tmp_path)
    assert path.name == "001-lessons-learned.md"
    assert path.is_file()


def test_the_number_follows_the_directory_sequence(tmp_path):
    audit_dir = _audit(tmp_path, "001-prompt-x.md", "002-response-x.md")
    path = generate_lessons_learned(7, audit_dir, _state(), tmp_path)
    assert path.name == "003-lessons-learned.md"
    assert (audit_dir / "001-prompt-x.md").read_text(encoding="utf-8") == "001-prompt-x.md\n"


def test_deleting_a_lessons_file_never_overwrites_a_survivor(tmp_path):
    audit_dir = _audit(tmp_path)
    first = generate_lessons_learned(7, audit_dir, _state(), tmp_path)
    second = generate_lessons_learned(7, audit_dir, _state(), tmp_path)
    assert (first.name, second.name) == ("001-lessons-learned.md", "002-lessons-learned.md")
    marker = "the survivor, as the second run left it\n"
    second.write_text(marker, encoding="utf-8")
    first.unlink()

    third = generate_lessons_learned(7, audit_dir, _state(), tmp_path)

    assert second.read_text(encoding="utf-8") == marker
    assert third.name == "003-lessons-learned.md"


def test_a_gap_in_the_sequence_takes_the_maximum_plus_one(tmp_path):
    audit_dir = _audit(tmp_path, "001-prompt-x.md", "005-response-x.md")
    path = generate_lessons_learned(7, audit_dir, _state(), tmp_path)
    assert path.name == "006-lessons-learned.md"


def test_a_missing_audit_directory_behaves_as_before(tmp_path):
    """No directory: the number is 1 and the write fails where it always has,
    on `write_text`; the helper's own FileNotFoundError is not reached."""
    audit_dir = tmp_path / "audit"
    with pytest.raises(FileNotFoundError) as caught:
        generate_lessons_learned(7, audit_dir, _state(), tmp_path)
    assert caught.value.filename == str(audit_dir / "001-lessons-learned.md")
    assert not audit_dir.exists()
