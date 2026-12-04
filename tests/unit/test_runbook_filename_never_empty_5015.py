"""N8's runbook filename is never empty (#5015, the twin of #3069).

The runbook generator built its filename stem by deleting every character
outside ``[a-z0-9-]``, and nothing checked that anything survived: a feature
name in a non-Latin script, or one of punctuation only, wrote the runbook to
``docs/runbooks/0907-.md``. The stem now takes the wiki page's rule from
#3069: runs of hyphens collapse to one, hyphens are stripped from the ends,
and a stem left empty becomes ``feature-<issue>`` (``extract_feature_name``'s
own fallback, lower-cased like every runbook stem). An ordinary name gives
the same filename as before.

Real files in pytest's ``tmp_path``; no mock, no model.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from assemblyzero.workflows.testing.templates.runbook import generate_runbook

# The runbook needs prerequisites, a procedure and a verification (#3585):
# copied from test_n8_wiki_lld_link_filename_sidebar_3068_3069_3070.py.
RUNBOOK_LLD = (
    "# Feature\n\n"
    "## 2.2 Dependencies\n\n"
    "- Python 3.11+\n\n"
    "### 3.1.4 Steps\n\n"
    "1. Run the migration\n"
    "2. Restart the worker\n\n"
    "## 10. Verification\n\n"
    "- Health check returns 200\n"
)


def _runbook(tmp_path: Path, feature_name: str) -> Path:
    return generate_runbook(
        feature_name=feature_name,
        lld_content=RUNBOOK_LLD,
        issue_number=7,
        repo_root=tmp_path,
    )


def _runbook_names(tmp_path: Path) -> list[str]:
    return sorted(p.name for p in (tmp_path / "docs" / "runbooks").iterdir())


def test_5015_a_name_that_sanitizes_to_nothing_falls_back_to_feature_n(tmp_path):
    """(a) A Japanese title keeps no character of ``[a-z0-9-]``."""
    path = _runbook(tmp_path, "性能ゲージ")

    assert path == tmp_path / "docs" / "runbooks" / "0907-feature-7.md"
    assert path.is_file()
    assert [name for name in _runbook_names(tmp_path) if name.endswith("-.md")] == []
    # The title keeps the feature's own name; only the filename falls back.
    assert path.read_text(encoding="utf-8").startswith("# 0907 - 性能ゲージ\n")


def test_5015_a_name_that_sanitizes_to_hyphens_only_falls_back_to_feature_n(tmp_path):
    """(b) "— (!) —" keeps only the two hyphens its spaces became."""
    path = _runbook(tmp_path, "— (!) —")

    assert path == tmp_path / "docs" / "runbooks" / "0907-feature-7.md"
    assert path.is_file()
    assert _runbook_names(tmp_path) == ["0907-feature-7.md"]


def test_5015_leading_and_trailing_hyphens_are_stripped(tmp_path):
    """(c) "— draft —" sanitized to ``-draft-``."""
    assert _runbook(tmp_path, "— draft —") == tmp_path / "docs" / "runbooks" / "0907-draft.md"


def test_5015_runs_of_hyphens_collapse_to_one(tmp_path):
    """(d) Each space became a hyphen, so a run of spaces became a run."""
    assert _runbook(tmp_path, "a   b  c") == tmp_path / "docs" / "runbooks" / "0907-a-b-c.md"


@pytest.mark.parametrize(
    ("name", "expected"),
    [("Gauge Skin Loader", "0907-gauge-skin-loader.md"), ("Dir/Sub Name", "0907-dir-sub-name.md")],
)
def test_5015_an_ordinary_name_is_unchanged(tmp_path, name, expected):
    """(e) Requirement 2: an ordinary name gives the filename it gave before."""
    path = _runbook(tmp_path, name)

    assert path == tmp_path / "docs" / "runbooks" / expected
    assert path.read_text(encoding="utf-8").startswith(f"# 0907 - {name}\n")


def test_5015_a_runbook_after_a_fallback_takes_the_next_number(tmp_path):
    """(f) The fallback file is numbered like any other."""
    first = _runbook(tmp_path, "性能ゲージ")
    second = _runbook(tmp_path, "Gauge Skin Loader")

    assert first.name == "0907-feature-7.md"
    assert second.name == "0908-gauge-skin-loader.md"
    assert _runbook_names(tmp_path) == ["0907-feature-7.md", "0908-gauge-skin-loader.md"]
