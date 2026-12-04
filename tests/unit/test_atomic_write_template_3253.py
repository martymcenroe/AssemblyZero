"""atomic_write_template stages beside the target and renames over it (#3253).

It used to back the template up and then truncate it in place with
`Path.write_text`, so a failure between the truncate and the write left the
template empty or half-written at its real path. Every test here works on a
real file in tmp_path.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from tools.verdict_analyzer.template_updater import atomic_write_template

OLD = "## Section 1\nold template body\n"
NEW = "## Section 1\nnew template body\n"


@pytest.fixture
def template(tmp_path: Path) -> Path:
    path = tmp_path / "0102-template.md"
    path.write_text(OLD, encoding="utf-8")
    return path


def test_a_failed_write_leaves_the_template_whole(template: Path) -> None:
    """Requirement: no reader sees a truncated template. A lone surrogate
    cannot be encoded, so the write fails after the file is opened."""
    with pytest.raises(UnicodeEncodeError):
        atomic_write_template(template, "## Section 1\nbroken \ud800 body\n")

    assert template.read_text(encoding="utf-8") == OLD
    assert not template.with_suffix(".md.tmp").exists()
    assert sorted(p.name for p in template.parent.iterdir()) == [
        "0102-template.md",
        "0102-template.md.bak",
    ]


def test_the_new_content_arrives_by_rename(template: Path) -> None:
    """Requirement: the target is replaced, not rewritten in place, so its
    inode changes; the backup keeps the old content."""
    before = template.stat().st_ino

    backup = atomic_write_template(template, NEW)

    assert template.read_text(encoding="utf-8") == NEW
    assert template.stat().st_ino != before
    assert backup.read_text(encoding="utf-8") == OLD
    assert not template.with_suffix(".md.tmp").exists()


def test_the_template_keeps_its_permission_bits(template: Path) -> None:
    os.chmod(template, 0o640)

    atomic_write_template(template, NEW)

    assert stat.S_IMODE(template.stat().st_mode) == 0o640
