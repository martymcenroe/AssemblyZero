"""Issue #2969: the exact row join must not accept a criterion that negates its row.

The exact join used substring containment, and a negation is a superstring of
the word it negates: "not evicted" contains "evicted", "unchanged" contains
"changed". Each test edits the synthetic exact-mode fixture so one criterion
states the opposite of its row, and the join must report it.
"""
from __future__ import annotations

from pathlib import Path

from assemblyzero.workflows.requirements import form_check as fc

IDS_EXACT = (
    Path(__file__).resolve().parents[2]
    / "tests" / "fixtures" / "requirements" / "ids-exact-mode.md"
)
E2_CRITERION = "- [ ] E2. Not pinned, over limit: the entry is evicted"


def _body() -> str:
    return IDS_EXACT.read_text(encoding="utf-8")


def _outcome_violations(body: str) -> list[str]:
    report = fc.check_form(body)
    return [
        v.detail
        for v in report.violations
        if v.kind == "row-criterion" and "does not carry its row's outcome" in v.detail
    ]


def test_the_fixture_joins_cleanly():
    """Control: every criterion carries its row's outcome."""
    report = fc.check_form(_body())
    assert report.ok, [v.detail for v in report.violations]
    assert report.tables[0].matched_rows == 4


def test_a_criterion_saying_not_the_outcome_is_refused():
    body = _body().replace(E2_CRITERION, E2_CRITERION.replace("is evicted", "is **not evicted**"))
    found = _outcome_violations(body)
    assert len(found) == 1 and "criterion E2" in found[0]


def test_a_criterion_saying_never_the_outcome_is_refused():
    body = _body().replace(E2_CRITERION, E2_CRITERION.replace("is evicted", "is never evicted"))
    found = _outcome_violations(body)
    assert len(found) == 1 and "criterion E2" in found[0]


def test_an_un_prefixed_outcome_is_refused():
    """Row says 'changed'; the criterion says 'unchanged', its opposite."""
    body = _body().replace("| E2 | no | yes | evicted |", "| E2 | no | yes | changed |")
    body = body.replace(E2_CRITERION, E2_CRITERION.replace("is evicted", "is unchanged"))
    found = _outcome_violations(body)
    assert len(found) == 1 and "criterion E2" in found[0]


def test_a_row_whose_outcome_is_itself_negative_still_joins():
    """Row says 'not evicted' and the criterion says the same: a match."""
    body = _body().replace("| E2 | no | yes | evicted |", "| E2 | no | yes | not evicted |")
    body = body.replace(E2_CRITERION, E2_CRITERION.replace("is evicted", "is not evicted"))
    report = fc.check_form(body)
    assert _outcome_violations(body) == []
    assert report.tables[0].matched_rows == 4
