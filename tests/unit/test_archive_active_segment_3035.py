"""archive_file_to_done reads `active` as a path segment, never as text (#3035).

The guard tested `"active" in str(path)` and the destination was built by
replacing `/active/` with `/done/`. A path holding the letters `active` but no
`active` directory passed the guard, the replacement changed nothing, the
destination was the file itself, the collision branch appended a timestamp,
and the file was renamed where it sat and reported archived.

Every test here works on real files in pytest's tmp_path.
"""

from __future__ import annotations

from pathlib import Path

from assemblyzero.workflows.testing.nodes.finalize import archive_file_to_done


def _names(directory: Path) -> list[str]:
    return sorted(p.name for p in directory.iterdir())


def test_substring_directory_is_not_archived_or_renamed(tmp_path: Path) -> None:
    """`reactive-tests/` holds the letters, not the segment: nothing moves."""
    folder = tmp_path / "reactive-tests" / "docs" / "reports"
    folder.mkdir(parents=True)
    report = folder / "123-test-report.md"
    report.write_text("# report", encoding="utf-8")

    result = archive_file_to_done(report)

    assert result is None
    assert report.read_text(encoding="utf-8") == "# report"
    assert _names(folder) == ["123-test-report.md"]


def test_substring_file_name_is_not_archived_or_renamed(tmp_path: Path) -> None:
    """A file named `active-notes.md` in an ordinary folder stays as it is."""
    folder = tmp_path / "docs" / "notes"
    folder.mkdir(parents=True)
    notes = folder / "active-notes.md"
    notes.write_text("notes", encoding="utf-8")

    result = archive_file_to_done(notes)

    assert result is None
    assert _names(folder) == ["active-notes.md"]


def test_interactive_parent_with_real_active_segment_moves(tmp_path: Path) -> None:
    """A checkout under `interactive/` still archives its real active/ file."""
    active_dir = tmp_path / "interactive" / "repo" / "docs" / "lld" / "active"
    active_dir.mkdir(parents=True)
    spec = active_dir / "3035-spec.md"
    spec.write_text("# spec", encoding="utf-8")

    result = archive_file_to_done(spec)

    expected = tmp_path / "interactive" / "repo" / "docs" / "lld" / "done" / "3035-spec.md"
    assert result == expected
    assert expected.read_text(encoding="utf-8") == "# spec"
    assert not spec.exists()


def test_only_the_innermost_active_segment_becomes_done(tmp_path: Path) -> None:
    """A checkout under an `active/` folder keeps its own path.

    Replacing every `/active/` moved the file out of the checkout into a
    sibling tree named `done/`; only the directory holding the file changes.
    """
    active_dir = tmp_path / "active" / "repo" / "docs" / "reports" / "active"
    active_dir.mkdir(parents=True)
    report = active_dir / "3035-test-report.md"
    report.write_text("# report", encoding="utf-8")

    result = archive_file_to_done(report)

    expected = tmp_path / "active" / "repo" / "docs" / "reports" / "done" / "3035-test-report.md"
    assert result == expected
    assert expected.read_text(encoding="utf-8") == "# report"
    assert not report.exists()
    assert not (tmp_path / "done").exists()


def test_collision_in_done_keeps_both_and_never_renames_in_place(tmp_path: Path) -> None:
    """The timestamp branch names a new file in done/, never one in active/."""
    active_dir = tmp_path / "docs" / "lld" / "active"
    done_dir = tmp_path / "docs" / "lld" / "done"
    active_dir.mkdir(parents=True)
    done_dir.mkdir(parents=True)
    (active_dir / "3035-x.md").write_text("new", encoding="utf-8")
    (done_dir / "3035-x.md").write_text("old", encoding="utf-8")

    result = archive_file_to_done(active_dir / "3035-x.md")

    assert result is not None
    assert result.parent == done_dir
    assert result.name.startswith("3035-x-")
    assert result.read_text(encoding="utf-8") == "new"
    assert (done_dir / "3035-x.md").read_text(encoding="utf-8") == "old"
    assert _names(active_dir) == []
