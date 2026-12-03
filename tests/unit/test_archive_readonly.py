"""The archiver tolerates ReadOnly-attributed paths (#2404).

A successful roll's auto-archive died with `[WinError 5] Access is denied` on
an EMPTY directory under `data/speedrun/archives/` carrying the Windows
ReadOnly attribute -- the signature #2277 forensically attributed to Google
Drive for Desktop's attribute-setting. A sweep found 62 such directories.

The roll's verdict was unaffected, as designed. But the archive step is the
instrument the roll is READ with, and it failed on an environmental condition
the fleet has already named and cannot remove: the setter has a standing
presence, so a one-time `attrib -r` sweep is not a durable repair. The tool has
to tolerate the attribute rather than assume its absence.

`os.chmod(path, stat.S_IWRITE)` clears FILE_ATTRIBUTE_READONLY on Windows and
is a no-op-ish permission change elsewhere, so these fixtures run on both --
which matters, since the defect only manifests on the platform CI does not run
(#2431).
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest


@pytest.fixture(autouse=True)
def _fake_alert_transport(monkeypatch):
    monkeypatch.setattr("assemblyzero.core.alert._ses_client", lambda: MagicMock())

from assemblyzero.speedrun.archive import (
    _clear_readonly,
    _copy_tree,
    _reset_readonly_clearings,
    _rmtree,
    readonly_clearings,
)


@pytest.fixture(autouse=True)
def _clean_ledger():
    _reset_readonly_clearings()
    yield
    _reset_readonly_clearings()


def _make_readonly(path: Path) -> None:
    os.chmod(path, stat.S_IREAD)


def _is_readonly(path: Path) -> bool:
    return not os.access(path, os.W_OK)


class TestCopyingOverAReadOnlyDestination:
    """The measured failure: a re-archive over an existing ReadOnly tree."""

    def test_it_copies_without_operator_intervention(self, tmp_path):
        src = tmp_path / "src"
        (src / "inner").mkdir(parents=True)
        (src / "inner" / "a.txt").write_text("payload", encoding="utf-8")

        dest = tmp_path / "dest"
        (dest / "inner").mkdir(parents=True)
        stale = dest / "inner" / "a.txt"
        stale.write_text("stale", encoding="utf-8")
        _make_readonly(stale)

        _copy_tree(src, dest)

        assert (dest / "inner" / "a.txt").read_text(encoding="utf-8") == "payload"

    def test_an_empty_readonly_directory_does_not_stop_it(self, tmp_path):
        """The exact shape on disk: the directory that killed the archive was
        EMPTY and carried the attribute."""
        src = tmp_path / "src"
        (src / "lineage" / "1-lld" / "2026-07-29T17-53-39Z").mkdir(parents=True)
        (src / "keep.txt").write_text("x", encoding="utf-8")

        dest = tmp_path / "dest"
        empty = dest / "lineage" / "1-lld" / "2026-07-29T17-53-39Z"
        empty.mkdir(parents=True)
        _make_readonly(empty)

        _copy_tree(src, dest)
        assert (dest / "keep.txt").is_file()

    def test_an_ordinary_copy_is_unchanged(self, tmp_path):
        src = tmp_path / "src"
        src.mkdir()
        (src / "a.txt").write_text("payload", encoding="utf-8")
        dest = tmp_path / "dest"

        _copy_tree(src, dest)

        assert (dest / "a.txt").read_text(encoding="utf-8") == "payload"
        assert readonly_clearings() == [], (
            "a clean copy must not report clearings it did not make"
        )


class TestTheArchiveItselfStaysWritable:
    """A ReadOnly SOURCE produces a ReadOnly archive under `copy2`, which
    makes the NEXT re-archive fail in exactly the way this repair prevents."""

    @pytest.mark.skipif(
        sys.platform != "win32",
        reason="POSIX copy2 does not reproduce the read-only-copy trap the "
               "same way; the Windows attribute is what this guards",
    )
    def test_a_readonly_source_yields_a_writable_copy(self, tmp_path):
        src = tmp_path / "src"
        src.mkdir()
        locked = src / "locked.txt"
        locked.write_text("payload", encoding="utf-8")
        _make_readonly(locked)

        dest = tmp_path / "dest"
        (dest).mkdir()
        (dest / "locked.txt").write_text("stale", encoding="utf-8")
        _make_readonly(dest / "locked.txt")

        _copy_tree(src, dest)
        assert not _is_readonly(dest / "locked.txt")


class TestRemovingAReadOnlyTree:
    """#3518: `_rmtree` removes only an archive this module wrote, so each
    target carries the `logs/` directory `archive_run` creates first."""

    def test_rmtree_clears_and_removes(self, tmp_path):
        target = tmp_path / "archive"
        (target / "logs").mkdir(parents=True)
        (target / "inner").mkdir(parents=True)
        locked = target / "inner" / "a.txt"
        locked.write_text("x", encoding="utf-8")
        _make_readonly(locked)

        _rmtree(target)
        assert not target.exists()

    def test_an_ordinary_tree_still_removes(self, tmp_path):
        target = tmp_path / "archive"
        (target / "logs").mkdir(parents=True)
        (target / "a.txt").write_text("x", encoding="utf-8")
        _rmtree(target)
        assert not target.exists()


class TestClearingAddsToTheModeRatherThanReplacingIt:
    """The cross-platform bug the first cut shipped, caught by Linux CI.

    `os.chmod(path, stat.S_IWRITE)` is the stdlib idiom and REPLACES the mode
    on POSIX: a directory becomes 0o200 -- write-only, no read, no execute, and
    therefore untraversable -- so the copy fails harder than the attribute it
    was clearing. On Windows `chmod` only toggles the readonly bit, so the
    local Windows suite passed and CI is what found it.

    That is the mirror of #2431: there, a POSIX defect hid behind a
    Windows-only path; here, a POSIX defect hid behind a Windows-only chmod
    semantic.
    """

    @pytest.mark.skipif(
        sys.platform == "win32",
        reason="Windows chmod only toggles the readonly bit; the mode-replacement "
               "hazard is POSIX-only",
    )
    def test_a_directory_stays_traversable_after_clearing(self, tmp_path):
        target = tmp_path / "dir"
        target.mkdir()
        (target / "child.txt").write_text("x", encoding="utf-8")
        os.chmod(target, 0o500)  # r-x, no write

        assert _clear_readonly(target) is True

        assert os.access(target, os.W_OK), "write was not granted"
        assert os.access(target, os.R_OK), "read was destroyed"
        assert os.access(target, os.X_OK), "traversal was destroyed"
        assert [p.name for p in target.iterdir()] == ["child.txt"]

    @pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits")
    def test_existing_permission_bits_survive(self, tmp_path):
        target = tmp_path / "a.txt"
        target.write_text("x", encoding="utf-8")
        os.chmod(target, 0o444)  # r--r--r--

        _clear_readonly(target)

        mode = stat.S_IMODE(os.stat(target).st_mode)
        assert mode & stat.S_IWUSR, "write was not granted"
        assert mode & stat.S_IRGRP, "group read was destroyed"
        assert mode & stat.S_IROTH, "other read was destroyed"

    def test_a_readonly_directory_holding_a_file_copies(self, tmp_path):
        """End to end on both platforms: the shape CI actually failed on was a
        read-only DESTINATION DIRECTORY, not a read-only file."""
        src = tmp_path / "src"
        (src / "inner").mkdir(parents=True)
        (src / "inner" / "a.txt").write_text("payload", encoding="utf-8")

        dest = tmp_path / "dest"
        (dest / "inner").mkdir(parents=True)
        os.chmod(dest / "inner", 0o500 if sys.platform != "win32" else stat.S_IREAD)

        _copy_tree(src, dest)
        assert (dest / "inner" / "a.txt").read_text(encoding="utf-8") == "payload"


class TestTheClearingIsReported:
    """'the attribute-clearing path is logged so recurrence stays visible
    rather than silent' -- the issue's acceptance. The #2277 setter has a
    standing presence, so silence would turn a durable environmental condition
    into folklore."""

    def test_a_cleared_path_is_recorded(self, tmp_path):
        locked = tmp_path / "a.txt"
        locked.write_text("x", encoding="utf-8")
        _make_readonly(locked)

        assert _clear_readonly(locked) is True
        assert str(locked) in readonly_clearings()

    def test_an_unclearable_path_is_not_recorded(self, tmp_path):
        with pytest.raises(OSError):
            _clear_readonly(tmp_path / "does-not-exist")
        assert readonly_clearings() == []

    def test_the_ledger_resets_between_archives(self, tmp_path):
        locked = tmp_path / "a.txt"
        locked.write_text("x", encoding="utf-8")
        _make_readonly(locked)
        _clear_readonly(locked)
        assert readonly_clearings()

        _reset_readonly_clearings()
        assert readonly_clearings() == []

    def test_the_roll_prints_it(self):
        """The report must reach the verdict the operator reads, not merely
        exist on a module."""
        import sys as _sys

        tools = Path(__file__).resolve().parents[2] / "tools"
        if str(tools) not in _sys.path:
            _sys.path.insert(0, str(tools))
        import inspect

        import speedrun_roll

        source = inspect.getsource(speedrun_roll._archive_successful_run)
        assert "readonly_clearings()" in source
        assert "#2404" in source
