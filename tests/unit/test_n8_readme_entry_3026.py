"""N8 looks for the feature's entry in the README's Features list (#3026).

``update_readme`` used to skip the entry whenever the feature name appeared
anywhere in the README (its prose, a badge, an install section), and said
"no update needed". The "already listed" test now reads only the Features
list, for a list item whose name is the feature's, and says "already listed"
when it finds one. A README with no Features section says that, whatever its
prose holds.
"""
from __future__ import annotations

import importlib
from pathlib import Path

# The nodes package re-exports the node FUNCTION under the module's name.
doc = importlib.import_module("assemblyzero.workflows.testing.nodes.document")

# #3585: the runbook is written from the LLD's own sections and raises on an
# LLD that has none, so this LLD carries them.
LLD = (
    "# 99 - Widget workflow\n\n"
    "<!-- update-readme: true -->\n\n"
    "A new feature: the widget workflow.\n\n"
    "## 1. Overview\n\nThe widget workflow turns widgets into reports.\n\n"
    "## Prerequisites\n\n- Python 3.11\n\n"
    "## Procedure\n\n1. Run the widget workflow.\n\n"
    "## Verification\n\n- The report is written.\n"
)

ENTRY = "- **Widget workflow** - See [Issue #99]"


def _state(tmp_path: Path, **overrides) -> dict:
    audit = tmp_path / "audit"
    audit.mkdir(exist_ok=True)
    state = {
        "issue_number": 99,
        "repo_root": str(tmp_path),
        "lld_content": LLD,
        "audit_dir": str(audit),
        "implementation_files": ["tools/widget.py"],
        "skip_cp_docs": True,
        "test_files": [],
        "iteration_count": 1,
        "coverage_achieved": 95.0,
        "coverage_target": 90,
        "doc_scope": "minimal",
    }
    state.update(overrides)
    return state


def _readme(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "README.md"
    path.write_text(text, encoding="utf-8")
    return path


def _section(text: str, heading: str) -> str:
    """The body of ``## heading``, up to the next ``## `` heading."""
    start = text.index(f"## {heading}\n") + len(f"## {heading}\n")
    end = text.find("\n## ", start)
    return text[start:] if end == -1 else text[start:end]


PROSE_NAMES_IT = (
    "# Widget\n\n"
    "Install the Widget workflow with pip.\n\n"
    "![Widget workflow](https://example.invalid/badge.svg)\n\n"
    "## Features\n\n- Old thing\n\n"
    "## Install\n\npip install widget\n"
)


def test_a_name_in_the_prose_does_not_stop_the_entry(tmp_path):
    """(a) The prose and a badge name the feature; the list does not."""
    readme = _readme(tmp_path, PROSE_NAMES_IT)
    assert doc.update_readme(_state(tmp_path), tmp_path) is True
    features = _section(readme.read_text(encoding="utf-8"), "Features")
    assert ENTRY in features
    assert "- Old thing" in features


def test_a_bold_entry_under_features_is_already_listed(tmp_path):
    """(b) The entry N8 writes, already there: unchanged, and said so."""
    readme = _readme(
        tmp_path,
        "# Widget\n\n## Features\n\n- **Widget workflow** - done\n\n## Install\n",
    )
    before = readme.read_text(encoding="utf-8")
    updated, note = doc._readme_update(_state(tmp_path), tmp_path)
    assert updated is False
    assert note.startswith("no update needed")
    assert "already listed" in note
    assert "Widget workflow" in note
    assert doc.update_readme(_state(tmp_path), tmp_path) is False
    assert readme.read_text(encoding="utf-8") == before


def test_a_plain_entry_under_features_is_already_listed(tmp_path):
    """(c) The bold is optional: a plain ``- Widget workflow`` counts."""
    readme = _readme(
        tmp_path, "# Widget\n\n## Features\n\n- Widget workflow\n- Other\n"
    )
    before = readme.read_text(encoding="utf-8")
    updated, note = doc._readme_update(_state(tmp_path), tmp_path)
    assert updated is False
    assert "already listed" in note
    assert readme.read_text(encoding="utf-8") == before


def test_a_star_bullet_with_a_colon_is_already_listed(tmp_path):
    readme = _readme(
        tmp_path, "# Widget\n\n## Features\n\n* widget workflow: turns widgets\n"
    )
    before = readme.read_text(encoding="utf-8")
    assert doc.update_readme(_state(tmp_path), tmp_path) is False
    assert readme.read_text(encoding="utf-8") == before


def test_a_longer_name_that_begins_with_the_feature_is_another_entry(tmp_path):
    """(d) ``- Widget workflow engine`` names a different feature: the name
    must end the entry's name (end of line, or a dash or colon after it),
    so the entry for ``Widget workflow`` is added."""
    readme = _readme(
        tmp_path, "# Widget\n\n## Features\n\n- Widget workflow engine\n"
    )
    assert doc.update_readme(_state(tmp_path), tmp_path) is True
    features = _section(readme.read_text(encoding="utf-8"), "Features")
    assert "- Widget workflow engine" in features
    assert ENTRY in features


def test_prose_only_and_no_features_section_says_no_features_section(tmp_path):
    """(e) The name is in the prose and there is no Features section: the
    outcome is "no Features section", not "no update needed"."""
    readme = _readme(
        tmp_path,
        "# Widget\n\nThe Widget workflow is great.\n\n## Install\n\npip install widget\n",
    )
    before = readme.read_text(encoding="utf-8")
    updated, note = doc._readme_update(_state(tmp_path), tmp_path)
    assert updated is False
    assert "no Features section" in note
    assert "no update needed" not in note
    assert readme.read_text(encoding="utf-8") == before


def test_a_name_in_a_later_section_list_does_not_stop_the_entry(tmp_path):
    """(f) An Install bullet names the feature; Features does not."""
    readme = _readme(
        tmp_path,
        "# Widget\n\n## Features\n\n- Old thing\n\n"
        "## Install\n\n- Widget workflow\n- pip install widget\n",
    )
    assert doc.update_readme(_state(tmp_path), tmp_path) is True
    text = readme.read_text(encoding="utf-8")
    assert ENTRY in _section(text, "Features")
    assert ENTRY not in _section(text, "Install")


def test_document_prints_updated_for_a_name_only_in_the_prose(tmp_path, capsys):
    """(g) End to end, case (a): the node prints what happened."""
    _readme(tmp_path, PROSE_NAMES_IT)
    result = doc.document(_state(tmp_path))
    assert result["doc_readme_updated"] is True
    assert "README: updated" in capsys.readouterr().out


def test_document_prints_no_features_section_for_prose_only(tmp_path, capsys):
    """(g) End to end, case (e)."""
    _readme(
        tmp_path,
        "# Widget\n\nThe Widget workflow is great.\n\n## Install\n\npip install widget\n",
    )
    result = doc.document(_state(tmp_path))
    assert result["doc_readme_updated"] is False
    out = capsys.readouterr().out
    assert "no Features section" in out
    assert "README: no update needed" not in out


def test_a_name_with_regex_characters_is_found_and_does_not_raise(tmp_path):
    """(h) ``C++ (core)`` is escaped: listed is found, unlisted is added."""
    lld = LLD.replace("# 99 - Widget workflow", "# 99 - C++ (core)")
    state = _state(tmp_path, lld_content=lld)
    assert doc.extract_feature_name(state) == "C++ (core)"

    listed = _readme(tmp_path, "# Core\n\n## Features\n\n- **C++ (core)** - done\n")
    before = listed.read_text(encoding="utf-8")
    updated, note = doc._readme_update(state, tmp_path)
    assert updated is False
    assert "already listed" in note
    assert listed.read_text(encoding="utf-8") == before

    _readme(tmp_path, "# Core\n\n## Features\n\n- C plus plus\n")
    assert doc.update_readme(state, tmp_path) is True
    assert "- **C++ (core)** - See [Issue #99]" in (tmp_path / "README.md").read_text(
        encoding="utf-8"
    )
