"""Issue #2970: the feedback block states the run's real round and discloses a cut.

The heading's iteration number was derived from the summaries left after
truncation, so a round-7 run that dropped summaries was told it was on an
earlier round, and nothing in the block said history had been cut.
"""
from __future__ import annotations

from pathlib import Path

from assemblyzero.workflows.requirements.feedback_window import (
    build_feedback_block,
    count_tokens,
    format_summary_line,
    render_feedback_markdown,
)

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "verdict_analyzer"


def _history(rounds: int) -> list[str]:
    verdicts = [
        (FIXTURES / f"sample_verdict_iteration_{n}.json").read_text(encoding="utf-8")
        for n in (1, 2, 3)
    ]
    return [verdicts[i % 3] for i in range(rounds)]


def _budget_keeping(history: list[str], kept: int) -> int:
    """A budget that fits the latest verdict and exactly the newest ``kept`` summaries."""
    full = build_feedback_block(history, token_budget=10**9)
    lines = [format_summary_line(s) for s in full.prior_summaries]
    return count_tokens(history[-1]) + count_tokens("\n".join(lines[-kept:]))


def test_round_seven_with_three_summaries_dropped_says_round_seven():
    history = _history(7)
    window = build_feedback_block(history, token_budget=_budget_keeping(history, 3))
    assert len(window.prior_summaries) == 3
    assert window.iteration == 7
    assert window.summaries_dropped == 3

    rendered = render_feedback_markdown(window)
    assert rendered.splitlines()[0] == "## Review Feedback (Iteration 7)"
    assert "_3 earlier verdict summary(s) omitted for length._" in rendered


def test_latest_verdict_over_budget_still_says_its_round():
    history = _history(5)
    window = build_feedback_block(history, token_budget=count_tokens(history[-1]) - 1)
    assert window.prior_summaries == []
    assert window.iteration == 5
    assert window.summaries_dropped == 4

    rendered = render_feedback_markdown(window)
    assert rendered.splitlines()[0] == "## Review Feedback (Iteration 5)"
    assert "_4 earlier verdict summary(s) omitted for length._" in rendered


def test_an_untruncated_block_carries_no_disclosure():
    """Control: nothing dropped, so nothing is disclosed."""
    history = _history(3)
    window = build_feedback_block(history, token_budget=10**9)
    assert window.iteration == 3
    assert window.summaries_dropped == 0

    rendered = render_feedback_markdown(window)
    assert rendered.splitlines()[0] == "## Review Feedback (Iteration 3)"
    assert "omitted for length" not in rendered
