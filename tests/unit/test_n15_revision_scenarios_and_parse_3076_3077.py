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
    _parse_scenarios_from_table,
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
            (
                "Only 1 scenario(s) for 2 requirement(s) — coverage ratio 50% "
                "is below 100%"
            )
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


# ---------------------------------------------------------------------------
# #3077: the parser reads the four real columns
# ---------------------------------------------------------------------------


class TestTheParserKeepsEmptyCells:
    def test_a_blank_scenario_cell_shifts_nothing(self):
        """(f) `| T001 |  | unit | REQ-1 |`."""
        parsed = _parse_scenarios_from_table(HEADER + "| T001 |  | unit | REQ-1 |\n")
        assert len(parsed) == 1
        assert parsed[0]["description"] == ""
        assert parsed[0]["test_type"] == "unit"
        assert parsed[0]["requirement_ref"] == "REQ-1"

    def test_a_blank_requirements_cell_gives_no_reference(self):
        """(g) `| T001 | adds | unit |  |`."""
        parsed = _parse_scenarios_from_table(HEADER + "| T001 | adds | unit |  |\n")
        assert len(parsed) == 1
        assert parsed[0]["requirement_ref"] == ""
        assert parsed[0]["test_type"] == "unit"
        assert parsed[0]["description"] == "adds"

    def test_blank_scenario_and_blank_requirements_in_one_row(self):
        """(i) `| T001 |  | unit |  |`."""
        parsed = _parse_scenarios_from_table(HEADER + "| T001 |  | unit |  |\n")
        assert len(parsed) == 1
        assert parsed[0]["test_type"] == "unit"
        assert parsed[0]["requirement_ref"] == ""
        assert parsed[0]["description"] == ""

    def test_indented_rows_still_parse(self):
        """(l) Tables inside an indented triple-quoted string."""
        md = """
        | ID | Scenario | Type | Requirements |
        |---|---|---|---|
        | T001 | adds | unit | REQ-1 |
        """
        parsed = _parse_scenarios_from_table(md)
        assert [s["requirement_ref"] for s in parsed] == ["REQ-1"]


class TestTheRequirementComesFromItsColumn:
    def test_a_requirement_named_in_the_description_does_not_win(self):
        """(h) The description names requirement 2 and REQ-7; the column says REQ-1."""
        row = (
            "| T001 | verify requirement 2 is not violated when REQ-7 fires "
            "| unit | REQ-1 |\n"
        )
        parsed = _parse_scenarios_from_table(HEADER + row)
        assert len(parsed) == 1
        assert parsed[0]["requirement_ref"] == "REQ-1"


class TestMalformedRowsAreSkippedAloud:
    def test_a_three_cell_scenario_row_is_skipped_and_named(self, capsys):
        """(j) Too few columns: skipped by rule, and said, so a table the
        model cut short is not swallowed. Header and separator are silent."""
        md = (
            "| ID | Scenario | Type |\n"
            "|---|---|---|\n"
            "| ID | Scenario | Type | Requirements |\n"
            "|---|---|---|---|\n"
            "| T001 | adds | unit |\n"
        )
        parsed = _parse_scenarios_from_table(md)
        lines = _err_lines(capsys)

        assert parsed == []
        assert len(lines) == 1, lines
        assert lines[0].startswith("ERROR [N1.5]")
        assert "T001" in lines[0]
        assert "3 cell" in lines[0]

    def test_a_row_with_five_cells_keeps_the_first_four(self, capsys):
        """(n) Extra cells past the fourth are ignored, not an error."""
        md = HEADER + "| T001 | adds | unit | REQ-1 |  | note REQ-9 |\n"
        parsed = _parse_scenarios_from_table(md)

        assert len(parsed) == 1
        assert parsed[0]["description"] == "adds"
        assert parsed[0]["test_type"] == "unit"
        assert parsed[0]["requirement_ref"] == "REQ-1"
        assert _err_lines(capsys) == []

    def test_a_scenario_row_without_a_closing_pipe_is_skipped_and_named(
        self, capsys
    ):
        """(n) A row must start and end with a pipe. A scenario row that does
        not end with one (a cut-off answer) is skipped and named; prose is not."""
        md = (
            "Here is the table.\n"
            + HEADER
            + "| T001 | adds | unit | REQ-1 |\n"
            + "| T002 | refuses None | unit | REQ-2\n"
        )
        parsed = _parse_scenarios_from_table(md)
        lines = _err_lines(capsys)

        assert [s["requirement_ref"] for s in parsed] == ["REQ-1"]
        assert len(lines) == 1, lines
        assert lines[0].startswith("ERROR [N1.5]")
        assert "T002" in lines[0]


class TestTheTypeIsOneOfTheFive:
    def test_a_type_outside_the_five_is_dropped_and_named(self, capsys):
        """(k) `fuzz` and an empty type are not passed through."""
        md = (
            HEADER
            + "| T001 | adds | fuzz | REQ-1 |\n"
            + "| T002 | adds |  | REQ-2 |\n"
            + "| T003 | adds | unit | REQ-3 |\n"
        )
        parsed = _parse_scenarios_from_table(md)
        lines = _err_lines(capsys)

        assert [s["name"][:4] for s in parsed] == ["t003"]
        assert len(lines) == 2, lines
        t001 = [ln for ln in lines if "T001" in ln]
        t002 = [ln for ln in lines if "T002" in ln]
        assert len(t001) == 1 and "'fuzz'" in t001[0]
        assert len(t002) == 1 and "''" in t002[0]
        assert all(ln.startswith("ERROR [N1.5]") for ln in lines)

    def test_case_and_spacing_of_a_valid_type_are_normalised(self, capsys):
        """(k) `Unit` and ` UNIT ` are the unit type."""
        md = HEADER + "| T001 | a | Unit | REQ-1 |\n| T002 | b |  UNIT  | REQ-2 |\n"
        parsed = _parse_scenarios_from_table(md)

        assert [s["test_type"] for s in parsed] == ["unit", "unit"]
        assert _err_lines(capsys) == []

    def test_all_five_types_the_prompt_names_are_accepted(self, capsys):
        """(k) unit | integration | e2e | benchmark | smoke."""
        five = ["unit", "integration", "e2e", "benchmark", "smoke"]
        rows = "".join(
            f"| T{i:03d} | s{i} | {t} | REQ-{i} |\n" for i, t in enumerate(five, 1)
        )
        parsed = _parse_scenarios_from_table(HEADER + rows)

        assert [s["test_type"] for s in parsed] == five
        assert _err_lines(capsys) == []


class TestEndToEndThroughTheNode:
    def test_a_blank_description_row_comes_back_with_the_right_fields(
        self, monkeypatch
    ):
        """(m) A revision with one blank-description row and one clean row."""
        table = (
            HEADER
            + "| T001 |  | unit | REQ-1 |\n"
            + "| T002 | combine refuses None | integration | REQ-2 |\n"
        )
        _install_revisor(monkeypatch, [table])
        result = revise_test_plan(_state(0))

        scenarios = result["test_scenarios"]
        assert [s["requirement_ref"] for s in scenarios] == ["REQ-1", "REQ-2"]
        assert [s["test_type"] for s in scenarios] == ["unit", "integration"]
        assert [s["description"] for s in scenarios] == ["", "combine refuses None"]
        assert result["test_plan_status"] == "PENDING"
