"""N8 names the feature from the LLD's first heading, not its first hash (#3025).

``extract_feature_name`` gives the wiki page title, the runbook title, the c/p
``tool_name`` and the README entry. It used to take the text after the first
``#`` anywhere in the LLD, so ``Closes #93`` or a colour literal named the
feature. A heading is now a line that opens with one to three ``#`` and a
space or tab; with none, the ``Feature-{issue_number}`` fallback is reached.
"""
from __future__ import annotations

import importlib

import pytest

# The nodes package re-exports the node FUNCTION under the module's name.
doc = importlib.import_module("assemblyzero.workflows.testing.nodes.document")


def _name(lld: str, issue_number: int = 93) -> str:
    return doc.extract_feature_name(
        {"issue_number": issue_number, "lld_content": lld}
    )


def test_a_hash_in_a_plain_first_line_does_not_name_the_feature():
    """(a) The module docstring's own first line, then a real heading."""
    lld = (
        "Issue #93: N8 Documentation Node\n\n"
        "# 93 - Real Title\n\n"
        "Body text.\n"
    )
    assert _name(lld) == "Real Title"


def test_an_issue_reference_is_not_a_heading():
    """(b) The only hash is ``Closes #93`` in a paragraph."""
    lld = "Some opening prose.\n\nThis change Closes #93 in a paragraph.\n"
    assert _name(lld, 93) == "Feature-93"


def test_a_colour_literal_is_not_a_heading():
    """(c) The only hash is a colour literal."""
    lld = "The badge colour is #F73923 on every page.\n"
    assert _name(lld, 93) == "Feature-93"


def test_a_level_two_heading_keeps_the_prefix_strip():
    """(d) ``## LLD: ...`` gives the text after the stripped prefix."""
    assert _name("## LLD: Something Long\n\nBody.\n") == "Something Long"


@pytest.mark.parametrize(
    "lld",
    [
        "# 93 - Title\n\nBody.\n",
        "# 93 – Title\n\nBody.\n",
    ],
    ids=["hyphen", "en-dash"],
)
def test_the_issue_number_and_its_dash_are_dropped(lld):
    """(e) Both the hyphen and the en dash after the number."""
    assert _name(lld) == "Title"


def test_a_hash_with_no_space_after_it_is_not_a_heading():
    """(f) ``#Title`` is not a markdown heading."""
    assert _name("#Title with no space\n\nBody text here.\n", 7) == "Feature-7"


def test_a_four_hash_line_is_not_a_title_heading():
    """(g) The pattern accepts the heading levels an LLD uses, one to three."""
    assert _name("#### Deep Heading Here\n\nBody.\n", 8) == "Feature-8"


def test_a_number_and_dash_with_nothing_after_do_not_promote_the_next_line():
    """(h) ``# 42 -`` then a body line: the body line is not the title,
    because the pattern never crosses a newline."""
    name = _name("# 42 -\nBody line that is long enough\n", 42)
    assert "Body" not in name


def test_a_too_short_first_heading_falls_back_rather_than_to_the_next():
    """The first heading wins; text of three characters or fewer gives the
    fallback, not the second heading (kept from before)."""
    assert _name("# Abc\n\n# A Longer Second Title\n", 5) == "Feature-5"


@pytest.mark.parametrize(
    "lld,expected",
    [
        ("# Feature: Widget workflow\n", "Widget workflow"),
        ("# Issue: Widget workflow\n", "Widget workflow"),
        ("### LLD Widget workflow\n", "Widget workflow"),
    ],
)
def test_the_prefix_strip_applies_to_the_heading_text(lld, expected):
    """Requirement 2: the Issue/LLD/Feature prefix is still stripped."""
    assert _name(lld) == expected


def test_no_hash_at_all_reaches_the_fallback():
    """Requirement 3: no heading gives ``Feature-{issue_number}``."""
    assert _name("Plain text with no title at all.\n", 12) == "Feature-12"
