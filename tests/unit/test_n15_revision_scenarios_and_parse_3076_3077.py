"""N1.5 hands back the scenarios it parsed, and parses the columns it asked for.

Two defects in `revise_test_plan.py`, node N1.5 of the testing workflow.

#3076: under the cap, a short revision handed back the revised table but not
the scenarios parsed from it. N1's mechanical gates read `test_scenarios`, not
the table, so every N1 -> N1.5 -> N1 cycle re-measured the plan the revision
replaced. The short branch now returns the parsed list, `test_plan_status`
PENDING and the reviewer's feedback cleared, as the success branch does.

#3077: `_parse_scenarios_from_table` dropped every empty cell before reading
columns by position, so one blank cell shifted every field after it, and it
took the requirement reference from the whole row, so a description that
named a requirement won over the Requirements column. It now strips one
outer pipe on each side, keeps empty cells, reads the four columns the
revision prompt asks for, takes the requirement from its own column, and
drops a row whose type is not one of the five the prompt names, loudly.

Guards that already pin the rest of the short branch live in
`test_test_plan_revision_budget.py::TestTheNodeItself` (the three keys it
always returned, the at-cap budget reason, the full revision's list) and are
not repeated here.

The revisor below is a scripted answer installed at the provider factory, as
the budget test does; the node, its parser, N1's gates and the router run for
real.
"""

from __future__ import annotations

from assemblyzero.core.llm_provider import LLMCallResult
from assemblyzero.workflows.testing.graph import route_after_revision
from assemblyzero.workflows.testing.nodes.review_test_plan import (
    _run_mechanical_gates,
)
from assemblyzero.workflows.testing.nodes.revise_test_plan import (
    MAX_REVISION_CYCLES,
    revise_test_plan,
)

#: Two requirements, so a one-row table is short and a two-row table is not.
REQUIREMENTS = ["REQ-1 the widget adds", "REQ-2 the widget refuses None"]

HEADER = "| ID | Scenario | Type | Requirements |\n|---|---|---|---|\n"

SHORT_TABLE = HEADER + "| T001 | combine adds | unit | REQ-1 |\n"


class _Revisor:
    """A reviser that reads its answers off a script and counts its calls."""

    def __init__(self, tables: list[str]) -> None:
        self._tables = tables
        self.calls = 0

    def invoke(self, system_prompt: str, content: str) -> LLMCallResult:
        table = self._tables[min(self.calls, len(self._tables) - 1)]
        self.calls += 1
        return LLMCallResult(
            success=True,
            response=table,
            raw_response=table,
            error_message="",
            provider="gemini",
            model_used="test-double",
            duration_ms=0,
            attempts=1,
        )


def _install_revisor(monkeypatch, tables: list[str]) -> _Revisor:
    """Patch the provider factory `revise_test_plan` imports at call time."""
    revisor = _Revisor(tables)
    monkeypatch.setattr(
        "assemblyzero.core.llm_provider.get_provider",
        lambda *a, **k: revisor,
    )
    return revisor


def _state(revision_count: int) -> dict:
    return {
        "requirements": list(REQUIREMENTS),
        "lld_content": "# LLD\n",
        "gemini_feedback": "not every requirement is covered",
        "test_plan_revision_count": revision_count,
        "issue_number": 4242,
    }


def _err_lines(capsys) -> list[str]:
    return [ln for ln in capsys.readouterr().err.splitlines() if ln.strip()]


# ---------------------------------------------------------------------------
# #3076: the under-cap short branch returns what it parsed
# ---------------------------------------------------------------------------


class TestShortRevisionHandsBackItsScenarios:
    def test_a_short_revision_returns_the_scenarios_it_parsed(self, monkeypatch):
        """(a) The parsed list is in the return, not discarded."""
        _install_revisor(monkeypatch, [SHORT_TABLE])
        result = revise_test_plan(_state(0))

        assert result["error_message"] == "", "still under the cap"
        scenarios = result["test_scenarios"]
        assert len(scenarios) == 1
        assert scenarios[0]["requirement_ref"] == "REQ-1"
        assert scenarios[0]["name"].startswith("t001_")

    def test_a_short_revision_clears_blocked_and_the_old_feedback(self, monkeypatch):
        """(b) Status PENDING and the reviewer's feedback cleared, as on success."""
        _install_revisor(monkeypatch, [SHORT_TABLE])
        result = revise_test_plan(_state(0))

        assert result["test_plan_status"] == "PENDING"
        assert result["gemini_feedback"] == ""

    def test_n1s_gate_three_counts_the_revised_plan_not_the_old_one(
        self, monkeypatch
    ):
        """(c) The loop's point: N1's own gate measures the revision.

        The state N1 left holds two old scenarios and BLOCKED. The short
        revision has one. After N1.5's return is applied, Gate 3 must count
        one, not two.
        """
        _install_revisor(monkeypatch, [SHORT_TABLE])
        old = [
            {"name": "t001_old_one", "requirement_ref": "REQ-1"},
            {"name": "t002_old_two", "requirement_ref": "REQ-2"},
        ]
        state = {
            **_state(0),
            "test_scenarios": old,
            "test_plan_status": "BLOCKED",
        }
        result = revise_test_plan(state)
        merged = {**state, **result}

        errors = _run_mechanical_gates(merged)
        gate3 = [e for e in errors if e.startswith("Only ")]
        assert gate3 == [
            "Only 1 scenario(s) for 2 requirement(s) — coverage ratio 50% "
            "is below 100%"
        ], errors
        assert merged["test_plan_status"] == "PENDING"

    def test_an_unparseable_revision_returns_an_empty_list_and_still_loops(
        self, monkeypatch
    ):
        """(e) A revision with no table hands back [] and goes to N1, where
        Gate 1 names the empty plan instead of the old list masking it."""
        _install_revisor(monkeypatch, ["I could not produce a table this time."])
        state = {
            **_state(0),
            "test_scenarios": [{"name": "t001_old", "requirement_ref": "REQ-1"}],
        }
        result = revise_test_plan(state)
        merged = {**state, **result}

        assert result["test_scenarios"] == []
        assert result["error_message"] == ""
        assert route_after_revision(merged) == "N1_review_test_plan"
        errors = _run_mechanical_gates(merged)
        assert errors and errors[0].startswith("No test scenarios found"), errors

    def test_the_cap_is_still_above_the_first_revision(self):
        """The tests above call at revision_count 0, under the cap; this pins
        that they are, so a cap of 1 cannot turn them into at-cap tests."""
        assert MAX_REVISION_CYCLES > 1
