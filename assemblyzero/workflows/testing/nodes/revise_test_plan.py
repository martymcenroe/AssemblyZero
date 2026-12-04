"""N1.5: Revise Test Plan node — recover from BLOCKED at N1 (#1072).

When N1 (review_test_plan) returns BLOCKED, the workflow used to END.
With this node in the graph, the BLOCKED feedback is fed back to an
LLM revisor that produces a fresh Test Scenarios table; the loop then
returns to N1 for re-review, bounded by `MAX_REVISION_CYCLES` below.

The revisor is invoked via the same provider abstraction as N1 with
the #1071 retry policy, so transient failures during revision retry
in line with the operator's --retry-policy flag.

Mock mode produces deterministic scenarios from the requirements list,
identical to _mock_review_test_plan's coverage shape — used by tests.
"""
from __future__ import annotations

import logging
import re
import sys
from typing import Any

from assemblyzero.workflows.testing.state import TestingWorkflowState

logger = logging.getLogger(__name__)


# Maximum revision cycles before the budget ends the run. Hard cap prevents
# infinite loops when the LLM cannot fix the underlying issue.
#
# #1072 set this to 2 and nothing ever exercised the second cycle, because
# until #2775 the loop could not reach it: this node recorded a reason on the
# FIRST short revision, and a recorded reason routes to HALT. The cap was
# dead code for as long as it existed, so its number was never tested.
#
# 3 since #2815 (operator, 2026-09-05). With the loop actually running, the
# acceptance this work was scoped against is a plan that comes back short
# twice and complete on the third pass, which needs three cycles rather than
# two. `step_budget.recursion_limit` imports this constant instead of
# repeating it, so the graph's step allowance follows automatically.
MAX_REVISION_CYCLES = 3


# Pattern: T001 / T1 / 001 — captured by the same regex used in
# extract_test_scenarios (test_plan_validator.py). Mirroring that here
# so revisions produce IDs the validator will recognize.
_SCENARIO_ID_PATTERN = re.compile(r"^(?:T?\d+)$", re.IGNORECASE)

#: The five test types the revision prompt names (#3077). A revised row whose
#: type is not one of them is dropped, loudly, rather than passed through.
_SCENARIO_TYPES = ("unit", "integration", "e2e", "benchmark", "smoke")


def _loud(message: str) -> None:
    """N1.5's ERROR line on stderr, at the point of failure (ADR 0236)."""
    print(f"ERROR [N1.5] {message}", file=sys.stderr)


def _build_revision_prompt(
    lld_content: str,
    feedback: str,
    requirements: list[str],
) -> tuple[str, str]:
    """Build (system_prompt, user_prompt) for the test-plan revisor."""
    requirement_block = "\n".join(f"- {r}" for r in requirements) or "(none)"
    system_prompt = (
        "You are revising the Test Scenarios table in a Low-Level Design "
        "(LLD) document. The previous test plan was rejected with the "
        "feedback below. Output ONLY a markdown table with columns: "
        "ID | Scenario | Type | Requirements. Use IDs T001, T002, ... "
        "Use types: unit | integration | e2e | benchmark | smoke. "
        "Reference requirements as 'Req N' or 'REQ-N' in the Requirements "
        "column. Cover EVERY requirement listed; the table must have at "
        "least one row per requirement. Address every BLOCKING issue "
        "called out in the feedback. Do NOT add prose, explanations, or "
        "commentary — only the table."
    )
    user_prompt = (
        f"## Reviewer feedback (BLOCKED — must be addressed)\n\n"
        f"{feedback or '(no feedback provided)'}\n\n"
        f"## Requirements to cover\n\n"
        f"{requirement_block}\n\n"
        f"## Current LLD content (for context)\n\n"
        f"{lld_content[:8000]}"  # cap to avoid bloating the prompt
    )
    return system_prompt, user_prompt


def _parse_scenarios_from_table(table_md: str) -> list[dict[str, Any]]:
    """Parse a revised scenarios table into [scenario] dicts.

    Parses the four-column table N1.5's own prompt asks for
    (``ID | Scenario | Type | Requirements``, see
    ``_build_revision_prompt``) into the scenario shape the gate logic at
    N1 reads, whether the scenarios came from the LLD or from a revision.

    #3077: a row is read only when it starts and ends with a pipe. One
    outer pipe on each side is stripped and empty cells are KEPT, so a
    blank cell does not shift the columns after it. The requirement comes
    from the Requirements column alone, and the type must be one of
    ``_SCENARIO_TYPES``. A scenario row with fewer than four cells, without
    its closing pipe, or with a type outside the five is dropped and named
    on stderr; cells past the fourth are ignored.

    Each row produces:

        {
            "name": "T001_short_name",
            "test_type": "unit",
            "requirement_ref": "REQ-1",  # primary req for fast-path
            "description": "...",
            "assertions": [],
            "mock_needed": False,
        }
    """
    scenarios: list[dict[str, Any]] = []
    for raw_line in table_md.splitlines():
        line = raw_line.strip()
        if not line.startswith("|"):
            continue
        if not line.endswith("|"):
            # A scenario row without its closing pipe is a cut-off answer:
            # said, not parsed and not swallowed. Prose stays silent.
            first_cell = line[1:].split("|", 1)[0].strip()
            if _SCENARIO_ID_PATTERN.match(first_cell):
                _loud(
                    f"Revised scenario row {first_cell} does not end with "
                    f"'|'; row skipped: {line[:120]!r}"
                )
            continue
        # Strip one outer pipe on each side and keep empty cells (#3077).
        cells = [c.strip() for c in line[1:-1].split("|")]
        # Skip separator rows (an empty cell passes this test too)
        if all(set(c) <= set("-: ") for c in cells):
            continue
        # Skip header rows
        if cells[0].lower() in ("id", "test id", "#"):
            continue
        if not _SCENARIO_ID_PATTERN.match(cells[0]):
            continue
        if len(cells) < 4:
            _loud(
                f"Revised scenario row {cells[0]} has {len(cells)} cell(s); "
                f"the table needs 4 (ID | Scenario | Type | Requirements), "
                f"row skipped: {line[:120]!r}"
            )
            continue

        raw_id, description, test_type, requirements_cell = cells[:4]
        test_type = test_type.lower()
        if test_type not in _SCENARIO_TYPES:
            _loud(
                f"Revised scenario {raw_id} has test type {test_type!r}, not "
                f"one of {' | '.join(_SCENARIO_TYPES)}; row dropped"
            )
            continue

        scenario_id = raw_id.upper()
        if not scenario_id.startswith("T"):
            scenario_id = f"T{scenario_id.zfill(3)}"

        # The requirement comes from the Requirements column only (#3077)
        req_match = re.search(
            r"\b(?:req(?:uirement)?)\s*[-.]?\s*(\d+)\b",
            requirements_cell,
            re.IGNORECASE,
        )
        requirement_ref = f"REQ-{req_match.group(1)}" if req_match else ""

        # Build a name out of the ID + a slug of the description
        slug = re.sub(r"[^a-zA-Z0-9]+", "_", description).strip("_").lower()
        slug = (slug[:40]) if slug else "scenario"
        name = f"{scenario_id.lower()}_{slug}"

        scenarios.append({
            "name": name,
            "test_type": test_type,
            "requirement_ref": requirement_ref,
            "description": description,
            "assertions": [],
            "mock_needed": False,
        })
    return scenarios


def _mock_revise(state: TestingWorkflowState) -> dict[str, Any]:
    """Deterministic revision used in test mode.

    Produces one scenario per requirement, satisfying both the gate-3
    (scenario count >= requirement count) and the fast-path (100%
    coverage by requirement_ref) checks.
    """
    requirements = state.get("requirements", [])
    revision_count = state.get("test_plan_revision_count", 0) + 1

    scenarios: list[dict[str, Any]] = []
    table_lines = ["| ID | Scenario | Type | Requirements |", "|---|---|---|---|"]
    for i, req_text in enumerate(requirements, start=1):
        sid = f"T{i:03d}"
        # Extract REQ-N from the requirement string if present
        req_match = re.match(r"(req-[\w.]+)", req_text.strip(), re.IGNORECASE)
        req_ref = req_match.group(1).upper() if req_match else f"REQ-{i}"
        scenarios.append({
            "name": f"{sid.lower()}_revised",
            "test_type": "unit",
            "requirement_ref": req_ref,
            "description": f"Revised scenario for {req_ref}",
            "assertions": [],
            "mock_needed": False,
        })
        table_lines.append(
            f"| {sid} | Revised scenario for {req_ref} | unit | {req_ref} |"
        )

    return {
        "test_plan_status": "PENDING",
        "test_plan_section": "\n".join(table_lines),
        "test_scenarios": scenarios,
        "test_plan_revision_count": revision_count,
        "error_message": "",
        "gemini_feedback": "",
    }


def revise_test_plan(state: TestingWorkflowState) -> dict[str, Any]:
    """N1.5: Revise the test plan based on BLOCKED feedback.

    Args:
        state: Current workflow state. Reads `gemini_feedback`,
            `lld_content`, `requirements`, `test_plan_revision_count`,
            `model_profile` (the `impl.test_plan.revise` seat, #3563),
            `config_retry_policy`, `mock_mode`.

    Returns:
        Dict of state updates:
        - On success (parseable revision): clears test_plan_status to
          PENDING, replaces test_scenarios + test_plan_section,
          increments revision count, clears error / feedback.
        - On a SHORT revision (fewer scenarios than requirements) below
          `MAX_REVISION_CYCLES`: increments the count, hands back the
          short table and records NO reason, so N1 re-reviews and the
          N1 <-> N1.5 loop runs. At the cap it records a reason naming
          the budget, which is what ends the run (#2775).
        - On failure (LLM error, bad revisor spec, no requirements):
          increments revision count + sets error_message, which
          `route_after_revision` sends to HALT, which alerts (#2775). These
          are not bounded by the revision cap -- asking again cannot fix a
          missing credential or an absent requirements list.

        Every recorded reason is also an ERROR line on stderr where it
        happens (ADR 0236; ledger 0908 lines 226, 246, 266, 307).
    """
    revision_count = state.get("test_plan_revision_count", 0) + 1
    print(f"\n[N1.5] Revising test plan (cycle {revision_count}/{MAX_REVISION_CYCLES})")

    if state.get("mock_mode", False):
        return _mock_revise(state)

    feedback = state.get("gemini_feedback", "") or ""
    lld_content = state.get("lld_content", "") or ""
    requirements = state.get("requirements", []) or []

    if not requirements:
        # Without requirements, can't produce scenario rows. The reason
        # routes to HALT.
        _loud("Test plan revision blocked: no requirements available")
        return {
            "test_plan_revision_count": revision_count,
            "error_message": (
                "Test plan revision blocked: no requirements available "
                "to map scenarios against."
            ),
        }

    # Lazy imports — keeps the test surface trivial when mock_mode is on.
    from assemblyzero.core.llm_provider import get_provider
    from assemblyzero.core.seats import resolve
    from assemblyzero.utils.retry import get_policy, with_retry

    # #3563: the run profile's `impl.test_plan.revise` seat.
    revisor_spec = "(unresolved)"
    try:
        revisor_seat = resolve(state, "impl.test_plan.revise")
        revisor_spec = revisor_seat.spec
        revisor = get_provider(revisor_spec, effort=revisor_seat.effort)
    except ValueError as e:
        _loud(f"Test plan revision: invalid revisor spec {revisor_spec}: {e}")
        return {
            "test_plan_revision_count": revision_count,
            "error_message": f"Test plan revision: invalid revisor spec: {e}",
        }

    system_prompt, user_prompt = _build_revision_prompt(
        lld_content, feedback, requirements,
    )

    retry_policy = get_policy(state.get("config_retry_policy", "default"))
    result = with_retry(
        lambda: revisor.invoke(
            system_prompt=system_prompt,
            content=user_prompt,
        ),
        policy=retry_policy,
        description=f"N1.5 test plan revision #{revision_count}",
    )

    if not result.success:
        _loud(f"Test plan revision LLM call failed ({revisor_spec}): {result.error_message}")
        return {
            "test_plan_revision_count": revision_count,
            "error_message": (
                f"Test plan revision LLM call failed: {result.error_message}"
            ),
        }

    revised_table = (result.response or "").strip()
    scenarios = _parse_scenarios_from_table(revised_table)

    if len(scenarios) < len(requirements):
        shortfall = f"{len(scenarios)}/{len(requirements)}"
        if revision_count < MAX_REVISION_CYCLES:
            # #2775: the comment that stood here promised a router decision
            # the `error_message` beneath it prevented. Since #2793 a
            # recorded reason routes to HALT, so a reason set on the FIRST
            # short revision ended the run before `route_after_review` could
            # send it back here, and MAX_REVISION_CYCLES was unreachable in
            # this branch -- the cap was dead code for as long as it existed.
            #
            # Under the cap the revision is incomplete but the allowance is
            # not spent. Hand back the short table with NO reason recorded;
            # N1 re-reviews it with the scenarios parsed from it, and BLOCKED
            # there routes to N1.5 again. That cycle is what
            # MAX_REVISION_CYCLES was written to bound. #3076: N1's gates
            # read `test_scenarios`, not the table, so the parsed list goes
            # back with it, and the BLOCKED status and the old feedback are
            # cleared as on success; an empty parse hands back [] and Gate 1
            # names it.
            print(
                f"    [REVISE] Revised plan covers only {shortfall} "
                f"requirements after cycle {revision_count}/"
                f"{MAX_REVISION_CYCLES} -- asking again"
            )
            return {
                "test_plan_revision_count": revision_count,
                "test_plan_section": revised_table,
                "test_scenarios": scenarios,
                "test_plan_status": "PENDING",
                "gemini_feedback": "",
                "error_message": "",
            }

        # At the cap. What ends the run here is the allowance running out,
        # not a verdict on the drafter's output, so the message names the
        # budget and the row judges `budget` (#2723 ruling 1). The count is
        # still reported, because the shortfall is what a reader needs to
        # know which side to repair.
        _loud(
            f"Test plan revision budget spent: {MAX_REVISION_CYCLES} revisions "
            f"produced a plan covering only {shortfall} requirements"
        )
        return {
            "test_plan_revision_count": revision_count,
            "test_plan_section": revised_table,
            "error_message": (
                f"Test plan revision budget spent: {MAX_REVISION_CYCLES} "
                f"revisions produced a plan covering only {shortfall} "
                f"requirements. Repair the LLD's requirements list or its "
                f"Test Scenarios table, then resume."
            ),
        }

    # Success: hand back the revised plan and clear the BLOCKED state.
    print(f"    Parsed {len(scenarios)} revised scenarios from revision.")
    return {
        "test_plan_status": "PENDING",
        "test_plan_section": revised_table,
        "test_scenarios": scenarios,
        "test_plan_revision_count": revision_count,
        "error_message": "",
        "gemini_feedback": "",
    }
