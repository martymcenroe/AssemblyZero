"""#2995: the last-resort open-question matcher scores whole words and refuses a guess.

Pattern 4 took the first unchecked line containing the question's first three
words longer than three characters, as substrings, with no stopword filter. It
could write one question's answer onto another and tick its box. These tests
run the real `update_draft` on real draft text.
"""
from __future__ import annotations

import pytest

from assemblyzero.workflows.requirements.parsers.draft_updater import update_draft
from assemblyzero.workflows.requirements.parsers.verdict_parser import (
    ResolvedQuestion,
    VerdictParseResult,
)


def _draft(*questions: str) -> str:
    lines = "\n".join(f"- [ ] {q}" for q in questions)
    return f"# 42 - Feature\n\n### Open Questions\n\n{lines}\n\n## 2. Changes\n\nText.\n"


def _resolve(draft: str, question: str, answer: str = "Yes.") -> str:
    verdict = VerdictParseResult(
        verdict_status="APPROVED",
        resolutions=[ResolvedQuestion(question_text=question, resolution_text=answer)],
        suggestions=[], raw_verdict="", parse_warnings=[],
    )
    updated, _warnings = update_draft(draft, verdict)
    return updated


def test_r1_substrings_and_stopwords_do_not_pick_the_wrong_question():
    """Old keys were should/test/token: "test" sat inside "latest"."""
    draft = _draft(
        "Should the latest token value be cached between runs?",
        "Should the test token value be configurable per repo?",
    )

    updated = _resolve(draft, "Should test token value be configurable", "Per repo, in TOML.")

    assert "- [ ] Should the latest token value be cached between runs?" in updated
    assert (
        "- [x] Should the test token value be configurable per repo? "
        "**RESOLVED:** Per repo, in TOML." in updated
    )


def test_r2_a_substring_only_match_is_reported_not_applied():
    """Old keys test/config/value all sat inside the one line as substrings."""
    draft = _draft("Should the latest config values be reloaded?")

    with pytest.raises(ValueError, match="no question in the draft"):
        _resolve(draft, "test config value reload")


def test_r2_stopwords_are_not_evidence():
    """Old keys should/threshold/value: two of the three were not the question."""
    draft = _draft("Which threshold should the value checker use?")

    with pytest.raises(ValueError, match="no question in the draft"):
        _resolve(draft, "Should the threshold value be configurable?")


def test_r3_two_equally_good_lines_are_refused_not_guessed():
    draft = _draft(
        "Should the cache directory be configurable for the worker?",
        "Should the cache directory be configurable for the server?",
    )

    with pytest.raises(ValueError, match="no question in the draft"):
        _resolve(draft, "cache directory configurable")


def test_r4_a_paraphrase_with_every_significant_word_still_matches():
    draft = _draft(
        "Should we implement authentication using OAuth or JWT tokens?",
        "Should the backup run nightly?",
    )

    updated = _resolve(draft, "implement authentication OAuth JWT", "JWT.")

    assert (
        "- [x] Should we implement authentication using OAuth or JWT tokens? "
        "**RESOLVED:** JWT." in updated
    )
    assert "- [ ] Should the backup run nightly?" in updated


def test_r4_a_plural_is_the_same_word():
    draft = _draft("Should threshold values be configurable per stage?")

    updated = _resolve(draft, "threshold value configurable stage", "Per stage.")

    assert "- [x] Should threshold values be configurable per stage?" in updated
