"""#2985: a Tier 1 section the count cannot read is not a count of zero.

The #1511 upgrade turns a REVISE into APPROVED when the Tier 1 BLOCKING count
is zero, and the count only ever saw `- [ ]` checkbox bullets. A Tier 1 section
written as a numbered list, plain bullets or prose scored zero and shipped. The
node tests drive the real review node with a scripted provider object in place
of the reviewer: no model is called.
"""
from __future__ import annotations

import importlib
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from assemblyzero.core.llm_provider import LLMCallResult

rv = importlib.import_module("assemblyzero.workflows.requirements.nodes.review")

TIER2 = "\n## Tier 2: HIGH PRIORITY Issues\n\n### Quality\n- [ ] Name the log file.\n"

NUMBERED = (
    "## Tier 1: BLOCKING Issues\n\n"
    "1. Cost: the retry loop has no upper bound.\n"
    "2. Safety: the cleanup deletes outside the worktree.\n" + TIER2
)
PLAIN_BULLETS = (
    "## Tier 1: BLOCKING Issues\n\n"
    "### Safety\n"
    "- The cleanup deletes outside the worktree.\n" + TIER2
)
PROSE = (
    "## Tier 1: BLOCKING Issues\n\n"
    "The cleanup step deletes files outside the worktree, which must be fixed.\n"
    + TIER2
)
TABLE = (
    "## Tier 1: BLOCKING Issues\n\n"
    "| Category | Issue |\n|---|---|\n| Safety | Deletes outside the worktree |\n"
    + TIER2
)
PLACEHOLDERS_THEN_NUMBERED = (
    "## Tier 1: BLOCKING Issues\n\n"
    "### Cost\n- [ ] No issues found.\n\n"
    "### Safety\n1. The cleanup deletes outside the worktree.\n" + TIER2
)
PLACEHOLDERS_ONLY = (
    "## Tier 1: BLOCKING Issues\n"
    "No blocking issues found. LLD is approved for implementation.\n\n"
    "### Cost\n- [ ] No issues found.\n\n"
    "### Safety\n- [ ] No issues found.\n\n"
    "---\n" + TIER2
)
CHECKBOX_WITH_CONTINUATION = (
    "## Tier 1: BLOCKING Issues\n\n"
    "### Safety\n"
    "- [ ] **Unbounded delete:** the cleanup walks outside the worktree.\n"
    "    *   **Recommendation:** scope it to the worktree root.\n" + TIER2
)


@pytest.mark.parametrize(
    "rationale", [NUMBERED, PLAIN_BULLETS, PROSE, TABLE, PLACEHOLDERS_THEN_NUMBERED],
    ids=["numbered", "plain-bullets", "prose", "table", "placeholders-then-numbered"],
)
def test_r1_an_unparsed_tier1_section_counts_as_unknown(rationale):
    assert rv._count_tier1_blocking_issues(rationale) is None


def test_r2_placeholders_headings_and_rules_still_count_zero():
    assert rv._count_tier1_blocking_issues(PLACEHOLDERS_ONLY) == 0


def test_r2_a_checkbox_issue_with_an_indented_note_counts_one():
    assert rv._count_tier1_blocking_issues(CHECKBOX_WITH_CONTINUATION) == 1


# --- the node ---------------------------------------------------------------


def _verdict(rationale: str) -> str:
    return json.dumps({
        "verdict": "REVISE", "rationale": rationale,
        "feedback_items": [], "open_questions": [],
    })


def _result(response: str) -> LLMCallResult:
    return LLMCallResult(
        success=True, response=response, raw_response=response,
        error_message=None, provider="fake", model_used="fake-model",
        duration_ms=1, attempts=1,
    )


class _Reviewer:
    def __init__(self, result):
        self._result = result

    def invoke(self, *args, **kwargs):
        return self._result


def _state(tmp_path: Path) -> dict:
    root = tmp_path / "az"
    (root / "docs" / "skills").mkdir(parents=True, exist_ok=True)
    (root / "docs" / "skills" / "0702c-LLD-Review-Prompt.md").write_text(
        "Review the LLD.\n", encoding="utf-8",
    )
    target = tmp_path / "target"
    (target / "src").mkdir(parents=True, exist_ok=True)
    audit = tmp_path / "audit"
    audit.mkdir(exist_ok=True)
    return {
        "workflow_type": "lld", "assemblyzero_root": str(root),
        "target_repo": str(target), "audit_dir": str(audit),
        "current_draft": "# 42 - Feature: A widget\n\n## 1. Context\n\nText.\n",
        "issue_number": 42, "verdict_count": 0, "error_message": "",
    }


def _run(tmp_path: Path, rationale: str) -> dict:
    reviewer = _Reviewer(_result(_verdict(rationale)))
    with patch.object(rv, "get_provider", return_value=reviewer):
        return rv.review(_state(tmp_path))


@pytest.mark.parametrize(
    "rationale", [NUMBERED, PLAIN_BULLETS, PLACEHOLDERS_THEN_NUMBERED],
    ids=["numbered", "plain-bullets", "placeholders-then-numbered"],
)
def test_r3_a_revise_with_an_unparsed_tier1_section_is_not_approved(
    tmp_path, rationale, capsys
):
    out = _run(tmp_path, rationale)

    assert out["error_message"] == ""
    assert out["lld_status"] == "BLOCKED"
    assert "not in checkbox form" in capsys.readouterr().out


def test_r3_a_revise_with_placeholder_tier1_is_still_approved(tmp_path):
    out = _run(tmp_path, PLACEHOLDERS_ONLY)

    assert out["error_message"] == ""
    assert out["lld_status"] == "APPROVED"
