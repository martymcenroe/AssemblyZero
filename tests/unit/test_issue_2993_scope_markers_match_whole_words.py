"""#2993: ADR 0228's scope markers match whole words, not substrings.

"per " sat inside "proper", "upper", "super" and "paper", and "see " inside
"foresee" and "oversee", so any of those words scoped every universal in the
criterion and clause 3 reported nothing. The condition markers had the same
shape: "where " sat inside "anywhere", "elsewhere" and "nowhere".
"""
from __future__ import annotations

import pytest

from assemblyzero.workflows.requirements import ownership_check as oc


def _hits(text: str) -> list[str]:
    return oc._unscoped_universals(oc._norm(text))


@pytest.mark.parametrize(
    "word", ["proper", "upper", "super", "paper", "wrapper", "foresee", "oversee"]
)
def test_r1_a_word_that_contains_an_exception_marker_does_not_scope(word):
    text = f"S4 - the config is written with {word} care and nothing else is touched"

    assert _hits(text) == ["nothing"]


def test_r1_the_issue_example_reports_its_unscoped_universal():
    text = "S4 - the config is written with proper permissions and nothing else is touched"

    assert _hits(text) == ["nothing"]


@pytest.mark.parametrize(
    "word", ["anywhere", "elsewhere", "somewhere", "nowhere", "meanwhile", "motif"]
)
def test_r2_a_word_that_contains_a_condition_marker_does_not_scope(word):
    text = f"S5 - files {word} are never rewritten by the tool"

    assert _hits(text) == ["never"]


@pytest.mark.parametrize(
    "text",
    [
        "S1 - only hand-changed keys are written, per the operator's ruling",
        "S2 - only hand-changed keys are written; see ADR 0228",
        "S3 - only hand-changed keys are written unless the user resets the config",
        "S4 - only hand-changed keys are written, except the version stamp",
        "S5 - only hand-changed keys are written, with the exception of the version stamp",
        "S6 - only the logger writes here, other than at install",
    ],
)
def test_r3_a_real_exception_marker_still_scopes(text):
    assert _hits(text) == []


@pytest.mark.parametrize(
    "text",
    [
        "S1 - when the app exits, only hand-changed keys are written",
        "S2 - whenever the app exits, only hand-changed keys are written",
        "S3 - if the app exits, only hand-changed keys are written",
        "S4 - where a key is pinned, nothing else rewrites it",
    ],
)
def test_r3_a_real_leading_condition_still_scopes(text):
    assert _hits(text) == []


def test_r3_a_hyphenated_per_does_not_scope():
    """"per " never matched "per-key"; whole-word matching keeps that."""
    assert _hits("S7 - only the per-key owner writes it") == ["only"]
