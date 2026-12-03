"""Tests for move_lineage_to_done() utility.

Issue #100: Lineage active→done moves on workflow completion.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from assemblyzero.workflows.requirements.audit import move_lineage_to_done


def _setup_lineage(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Create a mock repo with lineage/active/ and lineage/done/ dirs.

    Returns:
        (target_repo, active_dir, done_dir_parent)
    """
    target_repo = tmp_path / "repo"
    active_dir = target_repo / "docs" / "lineage" / "active" / "42-lld"
    active_dir.mkdir(parents=True)
    # Add a file so we can verify it moved
    (active_dir / "001-brief.md").write_text("# Brief\n")
    return target_repo, active_dir, target_repo / "docs" / "lineage" / "done"


def test_happy_path(tmp_path: Path) -> None:
    """Move lineage dir from active/ to done/ successfully."""
    target_repo, active_dir, done_parent = _setup_lineage(tmp_path)

    result = move_lineage_to_done(active_dir, target_repo)

    assert result is not None
    assert result == done_parent / "42-lld"
    assert result.exists()
    assert (result / "001-brief.md").read_text() == "# Brief\n"
    # Source should be gone
    assert not active_dir.exists()


def test_dir_not_found(tmp_path: Path, operator_alerts) -> None:
    """Raises and alerts when the active lineage dir doesn't exist (#3585).

    Every caller checks for the directory first, so one that is missing here
    is a failure; it used to be an INFO line and None.
    """
    target_repo = tmp_path / "repo"
    nonexistent = target_repo / "docs" / "lineage" / "active" / "99-lld"

    with pytest.raises(FileNotFoundError, match="99-lld"):
        move_lineage_to_done(nonexistent, target_repo)
    assert len(operator_alerts) == 1


def test_dest_exists_merges_without_overwriting_and_removes_active(
    tmp_path: Path, operator_alerts
) -> None:
    """Merges active/ into existing done/ non-destructively and removes active/ (#4259).

    Existing done/ files are never overwritten, colliding filenames land beside
    them with a ``-dup{N}`` suffix, and active/ never remains on success.
    """
    target_repo, active_dir, done_parent = _setup_lineage(tmp_path)

    # Pre-create done target with both a distinct file and a colliding filename
    done_dir = done_parent / "42-lld"
    done_dir.mkdir(parents=True)
    (done_dir / "old-file.md").write_text("old content")
    (done_dir / "001-brief.md").write_text("prior brief")

    result = move_lineage_to_done(active_dir, target_repo)

    assert result == done_dir
    assert not active_dir.exists()
    assert operator_alerts == []
    # Existing done/ files untouched; incoming colliding file preserved as -dup1
    assert (done_dir / "old-file.md").read_text() == "old content"
    assert (done_dir / "001-brief.md").read_text() == "prior brief"
    assert (done_dir / "001-brief-dup1.md").read_text() == "# Brief\n"


def test_dest_exists_as_file_raises_naming_both(tmp_path: Path, operator_alerts) -> None:
    """Raises FileExistsError naming both paths when done/ target is a file (#4259)."""
    target_repo, active_dir, done_parent = _setup_lineage(tmp_path)
    done_parent.mkdir(parents=True)
    done_file = done_parent / "42-lld"
    done_file.write_text("not a dir")

    with pytest.raises(FileExistsError) as exc_info:
        move_lineage_to_done(active_dir, target_repo)

    msg = str(exc_info.value)
    assert str(active_dir) in msg
    assert str(done_file) in msg
    assert len(operator_alerts) == 1
    assert active_dir.exists()
    assert done_file.read_text() == "not a dir"


def test_os_error_alerts_and_raises(tmp_path: Path, monkeypatch, operator_alerts) -> None:
    """Alerts and re-raises an OSError during the move (#3585; it returned
    None and the caller went on)."""
    target_repo, active_dir, _ = _setup_lineage(tmp_path)

    def failing_move(src, dst):
        raise OSError("Permission denied")

    monkeypatch.setattr("assemblyzero.workflows.requirements.audit.shutil.move", failing_move)

    with pytest.raises(OSError, match="Permission denied"):
        move_lineage_to_done(active_dir, target_repo)

    # Active dir should still exist (move failed)
    assert active_dir.exists()
    assert len(operator_alerts) == 1
    assert operator_alerts[0]["repo"] == str(target_repo)


def test_creates_done_parent(tmp_path: Path) -> None:
    """Creates the done/ parent directory if it doesn't exist."""
    target_repo, active_dir, done_parent = _setup_lineage(tmp_path)

    # Verify done/ doesn't exist yet
    assert not done_parent.exists()

    result = move_lineage_to_done(active_dir, target_repo)

    assert result is not None
    assert done_parent.exists()


def test_preserves_run_subdir_under_done(tmp_path: Path) -> None:
    """Run-scoped subdir layout: docs/lineage/active/{N}-lld/{run_id}/ moves
    to docs/lineage/done/{N}-lld/{run_id}/. The {N}-lld/ parent is preserved
    so operators can browse done/ by issue, then by run, in the same
    hierarchy. Closes #1467.
    """
    target_repo = tmp_path / "repo"
    run_id = "2026-05-31T17-27-26Z"
    active_dir = target_repo / "docs" / "lineage" / "active" / "42-lld" / run_id
    active_dir.mkdir(parents=True)
    (active_dir / "001-draft.md").write_text("# Draft\n")

    result = move_lineage_to_done(active_dir, target_repo)

    expected = target_repo / "docs" / "lineage" / "done" / "42-lld" / run_id
    assert result == expected, f"Expected {expected}, got {result}"
    assert result.exists()
    assert (result / "001-draft.md").read_text() == "# Draft\n"
    assert not active_dir.exists()


def test_multiple_runs_under_same_issue_dont_collide(tmp_path: Path) -> None:
    """Two runs of issue #4 produce two separate done/ subdirectories;
    moving the second does not overwrite the first. Closes #1467."""
    target_repo = tmp_path / "repo"
    run_a = "2026-05-31T17-27-26Z"
    run_b = "2026-05-31T18-14-09Z"

    active_a = target_repo / "docs" / "lineage" / "active" / "4-lld" / run_a
    active_a.mkdir(parents=True)
    (active_a / "001-draft.md").write_text("A\n")

    active_b = target_repo / "docs" / "lineage" / "active" / "4-lld" / run_b
    active_b.mkdir(parents=True)
    (active_b / "001-draft.md").write_text("B\n")

    result_a = move_lineage_to_done(active_a, target_repo)
    result_b = move_lineage_to_done(active_b, target_repo)

    assert result_a == target_repo / "docs" / "lineage" / "done" / "4-lld" / run_a
    assert result_b == target_repo / "docs" / "lineage" / "done" / "4-lld" / run_b
    assert (result_a / "001-draft.md").read_text() == "A\n"
    assert (result_b / "001-draft.md").read_text() == "B\n"


def test_legacy_layout_without_run_id_still_moves(tmp_path: Path) -> None:
    """Old flat-layout audit_dirs (no run_id subdir) keep moving correctly —
    backward compat. Closes #1467."""
    target_repo, active_dir, done_parent = _setup_lineage(tmp_path)

    result = move_lineage_to_done(active_dir, target_repo)

    assert result == done_parent / "42-lld"
    assert (result / "001-brief.md").read_text() == "# Brief\n"
