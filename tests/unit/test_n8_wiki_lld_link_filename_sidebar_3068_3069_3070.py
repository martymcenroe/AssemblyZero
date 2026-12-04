"""N8's wiki page and runbook: the filename, the sidebar dedup, the LLD link.

#3069: the wiki filename sanitizer could empty the string and write the page
to ``wiki/.md``. A name that sanitizes to nothing (or to hyphens only) now
takes ``extract_feature_name``'s own fallback, ``Feature-<N>``, and runs of
hyphens are collapsed and stripped from the ends.

#3070: ``update_wiki_sidebar`` called a page listed when its name appeared
anywhere in the sidebar (``BoostGauge``, a word in prose), so the page was
never linked. Listed now means a link whose target is the page, ``](Page)``,
the form the function itself writes. The three-valued return (True, False,
None) was already met and is pinned here unchanged.

#3068: both generators linked the LLD as ``active/LLD-NNN.md``, rebuilt from
the issue number. Each now takes ``lld_path`` and links it relative to the
file it writes, omitting the line when there is no path or the path is
outside the repository; N8 passes ``state["original_lld_path"]`` (the
canonical LLD), never ``lld_path`` (the spec in this workflow).

Real files in pytest's ``tmp_path``; no mock, no model.
"""
from __future__ import annotations

import importlib
from pathlib import Path

import pytest

from assemblyzero.workflows.testing.templates.runbook import generate_runbook
from assemblyzero.workflows.testing.templates.wiki_page import (
    generate_wiki_page,
    update_wiki_sidebar,
)

# The nodes package re-exports the node FUNCTION under the module's name.
doc = importlib.import_module("assemblyzero.workflows.testing.nodes.document")

LLD = "# Test Feature\n\n## 1. Overview\n\nThis is a test feature for documentation.\n"

# The runbook needs prerequisites, a procedure and a verification (#3585):
# copied from test_testing_fixes_batch1_4301_4307.py's lld_multi.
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

# N8's LLD, copied from test_document_loud_failure.py: doc-scope full makes
# the wiki page, and its Prerequisites, Procedure and Verification make the
# runbook.
N8_LLD = (
    "# 99 - Widget workflow\n\n"
    "<!-- doc-scope: full -->\n<!-- update-readme: true -->\n\n"
    "A new feature: the widget workflow.\n\n"
    "## 1. Overview\n\nThe widget workflow turns widgets into reports.\n\n"
    "## Prerequisites\n\n- Python 3.11\n\n"
    "## Procedure\n\n1. Run the widget workflow.\n\n"
    "## Verification\n\n- The report is written.\n"
)

SPEC_NAME = "099-widget-implementation-spec.md"


def _wiki(tmp_path: Path, feature_name: str, **kwargs) -> Path:
    return generate_wiki_page(
        feature_name=feature_name,
        lld_content=LLD,
        issue_number=7,
        repo_root=tmp_path,
        **kwargs,
    )


def _runbook(tmp_path: Path, **kwargs) -> Path:
    return generate_runbook(
        feature_name="Widget Feature",
        lld_content=RUNBOOK_LLD,
        issue_number=7,
        repo_root=tmp_path,
        **kwargs,
    )


# --- #3069: the wiki filename cannot be empty --------------------------------


def test_3069_a_name_that_sanitizes_to_nothing_falls_back_to_feature_n(tmp_path):
    path = _wiki(tmp_path, "性能ゲージ")
    assert path == tmp_path / "wiki" / "Feature-7.md"
    assert path.is_file()
    assert not (tmp_path / "wiki" / ".md").exists()


def test_3069_a_name_that_sanitizes_to_hyphens_only_falls_back_to_feature_n(tmp_path):
    """"— (!) —" keeps only the two hyphens its spaces became."""
    path = _wiki(tmp_path, "— (!) —")
    assert path == tmp_path / "wiki" / "Feature-7.md"
    assert path.is_file()
    assert sorted(p.name for p in (tmp_path / "wiki").iterdir()) == ["Feature-7.md"]


@pytest.mark.parametrize("name", ["— draft —", "— (draft) —"])
def test_3069_leading_and_trailing_hyphens_are_stripped(tmp_path, name):
    assert _wiki(tmp_path, name) == tmp_path / "wiki" / "draft.md"


def test_3069_runs_of_hyphens_collapse_to_one(tmp_path):
    assert _wiki(tmp_path, "a   b  c") == tmp_path / "wiki" / "a-b-c.md"


@pytest.mark.parametrize(
    ("name", "expected"),
    [("Test Feature", "Test-Feature.md"), ("Dir/Sub Name", "Dir-Sub-Name.md")],
)
def test_3069_an_ordinary_name_is_unchanged(tmp_path, name, expected):
    path = _wiki(tmp_path, name)
    assert path == tmp_path / "wiki" / expected
    assert path.read_text(encoding="utf-8").startswith(f"# {name}\n")


def test_3069_the_sidebar_links_the_fallback_name_not_a_blank(tmp_path):
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    sidebar = wiki / "_Sidebar.md"
    sidebar.write_text("### Reference\n\n- [Home](Home)\n", encoding="utf-8")

    path = _wiki(tmp_path, "性能ゲージ")

    assert update_wiki_sidebar(path) is True
    text = sidebar.read_text(encoding="utf-8")
    assert "- [Feature 7](Feature-7)" in text
    assert "](.md)" not in text
    assert "]()" not in text


# --- #3070: the sidebar dedup matches a link, not a substring ----------------


def _gauge_wiki(tmp_path: Path, sidebar_text: str | None) -> tuple[Path, Path]:
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    page = wiki / "Gauge.md"
    page.write_text("# Gauge\n", encoding="utf-8")
    sidebar = wiki / "_Sidebar.md"
    if sidebar_text is not None:
        sidebar.write_text(sidebar_text, encoding="utf-8")
    return page, sidebar


def test_3070_a_longer_name_and_a_word_in_prose_are_not_a_link_to_the_page(tmp_path):
    page, sidebar = _gauge_wiki(
        tmp_path,
        "The Gauge renderer is documented elsewhere.\n\n"
        "### Reference\n\n- [BoostGauge](BoostGauge)\n",
    )

    assert update_wiki_sidebar(page) is True
    text = sidebar.read_text(encoding="utf-8")
    assert "- [Gauge](Gauge)" in text
    assert "- [BoostGauge](BoostGauge)" in text
    assert "The Gauge renderer is documented elsewhere." in text


def test_3070_a_page_already_linked_is_left_alone(tmp_path):
    page, sidebar = _gauge_wiki(tmp_path, "### Reference\n\n- [Gauge](Gauge)\n")
    before = sidebar.read_bytes()

    assert update_wiki_sidebar(page) is False
    assert sidebar.read_bytes() == before


def test_3070_a_link_with_spaces_inside_the_parentheses_counts_as_listed(tmp_path):
    page, sidebar = _gauge_wiki(tmp_path, "### Reference\n\n- [Gauge]( Gauge )\n")
    before = sidebar.read_bytes()

    assert update_wiki_sidebar(page) is False
    assert sidebar.read_bytes() == before


def test_3070_a_link_to_a_longer_page_only_is_not_a_link_to_the_page(tmp_path):
    page, sidebar = _gauge_wiki(
        tmp_path, "### Reference\n\n- [Gauge Renderer](GaugeRenderer)\n"
    )

    assert update_wiki_sidebar(page) is True
    text = sidebar.read_text(encoding="utf-8")
    assert "- [Gauge](Gauge)" in text
    assert "- [Gauge Renderer](GaugeRenderer)" in text


def test_3070_no_sidebar_is_none_and_no_sidebar_is_made(tmp_path):
    page, sidebar = _gauge_wiki(tmp_path, None)

    assert update_wiki_sidebar(page) is None
    assert not sidebar.exists()


# --- #3068: the generators link the LLD path they are given ------------------


@pytest.mark.parametrize("absolute", [True, False])
def test_3068_the_wiki_links_the_lld_path_relative_to_the_wiki_page(tmp_path, absolute):
    rel = "docs/lld/active/LLD-007.md"
    lld_path = str(tmp_path / rel) if absolute else rel

    text = _wiki(tmp_path, "Test Feature", lld_path=lld_path).read_text(encoding="utf-8")

    assert "- [LLD](../docs/lld/active/LLD-007.md)" in text


def test_3068_the_wiki_links_a_differently_named_lld_not_the_guess(tmp_path):
    text = _wiki(
        tmp_path, "Test Feature", lld_path="docs/lld/active/LLD-007-widget.md"
    ).read_text(encoding="utf-8")

    assert "- [LLD](../docs/lld/active/LLD-007-widget.md)" in text
    assert "LLD-007.md" not in text


def test_3068_the_wiki_writes_no_lld_line_without_a_path(tmp_path):
    text = _wiki(tmp_path, "Test Feature").read_text(encoding="utf-8")

    assert "docs/lld/" not in text
    assert "[LLD]" not in text
    assert text.endswith("## Related\n\n- [Issue #7](../issues/7)\n")


def test_3068_the_wiki_writes_no_lld_line_for_a_path_outside_the_repository(
    tmp_path, tmp_path_factory
):
    elsewhere = tmp_path_factory.mktemp("elsewhere") / "docs" / "lld" / "active" / "LLD-007.md"

    text = _wiki(tmp_path, "Test Feature", lld_path=str(elsewhere)).read_text(encoding="utf-8")

    assert "[LLD]" not in text
    assert "LLD-007" not in text
    assert text.endswith("## Related\n\n- [Issue #7](../issues/7)\n")


@pytest.mark.parametrize("absolute", [True, False])
def test_3068_the_runbook_links_the_lld_path_relative_to_docs_runbooks(tmp_path, absolute):
    rel = "docs/lld/active/LLD-007-widget.md"
    lld_path = str(tmp_path / rel) if absolute else rel

    text = _runbook(tmp_path, lld_path=lld_path).read_text(encoding="utf-8")

    assert "- [LLD-007](../lld/active/LLD-007-widget.md)" in text
    assert "LLD-007.md" not in text


def test_3068_the_runbook_writes_no_lld_line_without_a_path(tmp_path):
    text = _runbook(tmp_path).read_text(encoding="utf-8")

    assert "lld/active" not in text
    assert "[LLD-007]" not in text
    assert "## Related Documents\n\n- [Issue #7](https://github.com/issues/7)\n\n" in text


def test_3068_the_runbook_writes_no_lld_line_for_a_path_outside_the_repository(
    tmp_path, tmp_path_factory
):
    elsewhere = tmp_path_factory.mktemp("elsewhere") / "docs" / "lld" / "active" / "LLD-007.md"

    text = _runbook(tmp_path, lld_path=str(elsewhere)).read_text(encoding="utf-8")

    assert "[LLD-007]" not in text
    assert "lld/active" not in text


# --- #3068: N8 passes state["original_lld_path"], not the spec ---------------


def _n8_state(tmp_path: Path, **overrides) -> dict:
    audit = tmp_path / "audit"
    audit.mkdir(exist_ok=True)
    # The LLD asks for a README entry; a README with a Features section takes it.
    (tmp_path / "README.md").write_text(
        "# Widget\n\n## Features\n\n- Old\n", encoding="utf-8"
    )
    # lld_path holds the SPEC in this workflow (load_lld.py); it must never
    # be linked as the LLD.
    spec = tmp_path / "docs" / "lld" / "active" / SPEC_NAME
    spec.parent.mkdir(parents=True, exist_ok=True)
    spec.write_text("# spec\n", encoding="utf-8")
    state = {
        "issue_number": 99,
        "repo_root": str(tmp_path),
        "lld_content": N8_LLD,
        "lld_path": str(spec),
        "audit_dir": str(audit),
        "implementation_files": ["tools/widget.py"],
        "skip_cp_docs": True,
        "doc_scope": "full",
    }
    state.update(overrides)
    return state


def test_3068_n8_links_original_lld_path_from_the_wiki_page_and_the_runbook(tmp_path):
    lld = tmp_path / "docs" / "lld" / "active" / "widget-design.md"
    lld.parent.mkdir(parents=True, exist_ok=True)
    lld.write_text(N8_LLD, encoding="utf-8")

    result = doc.document(_n8_state(tmp_path, original_lld_path=str(lld)))

    wiki = Path(result["doc_wiki_path"]).read_text(encoding="utf-8")
    runbook = Path(result["doc_runbook_path"]).read_text(encoding="utf-8")
    assert "- [LLD](../docs/lld/active/widget-design.md)" in wiki
    assert "- [LLD-099](../lld/active/widget-design.md)" in runbook
    for text in (wiki, runbook):
        assert "LLD-099.md" not in text
        assert SPEC_NAME not in text


def test_3068_n8_writes_no_lld_line_without_original_lld_path(tmp_path):
    result = doc.document(_n8_state(tmp_path))

    wiki = Path(result["doc_wiki_path"]).read_text(encoding="utf-8")
    runbook = Path(result["doc_runbook_path"]).read_text(encoding="utf-8")
    assert "[LLD]" not in wiki
    assert "docs/lld/" not in wiki
    assert "[LLD-099]" not in runbook
    assert "lld/active" not in runbook
    for text in (wiki, runbook):
        assert SPEC_NAME not in text
