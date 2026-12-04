"""Parameterized StateGraph for Requirements Workflow.

Issue #101: Unified Requirements Workflow
Issue #248: Add conditional edge for question-loop after review
Issue #277: Add mechanical validation node before human gate
Issue #334: Print validation errors in route_after_validate function
Issue #166: Add test plan validation node (N1b) after mechanical validation
Issue #401: Add codebase analysis node (N0b) between load_input and generate_draft

Creates a LangGraph StateGraph that connects:
- N0: load_input (brief or issue loading)
- N0b: analyze_codebase (codebase context analysis - Issue #401, LLD only)
- N1: generate_draft (pluggable drafter)
- N1.5: validate_lld_mechanical (mechanical validation - Issue #277)
- N1b: validate_test_plan (test plan coverage validation - Issue #166)
- N2: human_gate_draft (human checkpoint)
- N3: review (pluggable reviewer)
- N4: human_gate_verdict (human checkpoint)
- N5: finalize (issue filing or LLD saving)

Graph structure (LLD workflow):
    START -> N0 -> N0b -> N1 -> Ponder -> N1.5 -> N1b -> N2 -> N3 -> N4 -> N5 -> END
                          ^                                    |         |
                          |                                    v         |
                          +----------------<-------------------+---------+

Issue #248 addition: After N3 (review), if open questions are UNANSWERED,
loop back to N3 with a followup prompt. If HUMAN_REQUIRED, force N4.

Issue #277 addition: N1.5 validates LLD structure mechanically (paths, sections)
before any human or LLM review. Blocks on errors, warns on issues.

Issue #334 addition: Validation errors are now printed to console in
route_after_validate_mechanical for immediate user feedback.

Issue #166 addition: N1b validates test plan coverage, vague assertions,
and human delegation before Gemini review.

#2233 addition: N5 can loop back to N1 when finalize's own validation blocks.
The errors ride back as revision feedback and are repaired as edit blocks, so
a blocked finalize no longer fails the stage and costs the whole attempt.

Routing is controlled by:
- error_message: Non-empty routes to HALT, which alerts (#486, #3864; the
  human gates too since #3585)
- config_gates_*: Whether human gates are enabled
- next_node: Set by human gate nodes for routing decisions
- lld_status: Used for auto-routing when gates disabled
- open_questions_status: Used for question-loop routing (Issue #248)
"""

from typing import Literal

from langgraph.graph import END, START, StateGraph
from assemblyzero.telemetry import emit

from assemblyzero.workflows.requirements.nodes import (
    analyze_codebase,
    analyze_requirements,
    finalize,
    generate_draft,
    human_gate_draft,
    human_gate_verdict,
    load_input,
    ponder_stibbons_node,
    review,
    validate_lld_mechanical,
    validate_test_plan_node,
)
from assemblyzero.workflows.requirements.nodes.validate_mechanical import (
    print_validation_errors,
)
from assemblyzero.workflows.requirements.state import RequirementsWorkflowState
from assemblyzero.core.halt_node import create_halt_node

# #2042: lives beside the node whose final-iteration return carries it into
# the halt; re-exported here for the router's logging and existing importers.
from assemblyzero.workflows.requirements.nodes.validate_test_plan import (  # noqa: E402
    describe_validation_failure,
)




# =============================================================================
# Node Name Constants
# =============================================================================

N0_LOAD_INPUT = "N0_load_input"
N0B_ANALYZE_CODEBASE = "N0b_analyze_codebase"  # Issue #401
N0C_ANALYZE_REQUIREMENTS = "N0c_analyze_requirements"  # Issue #1899
N1_GENERATE_DRAFT = "N1_generate_draft"
N1_5_VALIDATE_MECHANICAL = "N1_5_validate_mechanical"  # Issue #277
N1B_VALIDATE_TEST_PLAN = "N1b_validate_test_plan"  # Issue #166
N_PONDER = "N_ponder_stibbons"  # Issue #307
N2_HUMAN_GATE_DRAFT = "N2_human_gate_draft"
N3_REVIEW = "N3_review"
N4_HUMAN_GATE_VERDICT = "N4_human_gate_verdict"
N5_FINALIZE = "N5_finalize"
HALT = "HALT"


# =============================================================================
# Routing Functions
# =============================================================================


def route_after_analyze_requirements(
    state: RequirementsWorkflowState,
) -> Literal["N1_generate_draft", "HALT"]:
    """Route after the requirements-ambiguity gate (Issue #1899, #2474).

    A REQUIREMENTS CONFLICT halts before any generation spends tokens —
    no spec can satisfy contradictory criteria, so the ISSUE needs an
    operator ruling, not a roll.

    #2474: a gate that could not REACH a verdict halts too. The node used to
    return the same empty dict for "checked, and clean" and "could not check",
    so both arrived here as the same event and both proceeded to drafting —
    the run then spent drafter budget with the pipeline's highest-value gate
    skipped. ``requirements_unverified`` is the distinction the node now
    carries, and this is the edge that acts on it.

    The check is explicit rather than leaning on ``error_message`` being set
    alongside it. The two keys mean different things, and a halt that depends
    on a second field happening to be populated is the same implicit coupling
    that produced the defect.
    """
    if state.get("requirements_unverified"):
        return "HALT"
    if state.get("error_message"):
        return "HALT"
    return "N1_generate_draft"


def route_after_load_input(
    state: RequirementsWorkflowState,
) -> Literal["N0b_analyze_codebase", "N1_generate_draft", "HALT"]:
    """Route after load_input node.

    Issue #401: LLD workflows route through N0b (codebase analysis) first.
    Issue #486: Error routes to HALT instead of END.

    Routes to:
    - N0b_analyze_codebase: LLD workflow (Issue #401)
    - N1_generate_draft: Issue workflow
    - HALT: Error loading input

    Args:
        state: Current workflow state.

    Returns:
        Next node name.
    """
    if state.get("error_message"):
        return "HALT"
    # Issue #401: LLD workflows analyze codebase before drafting
    if state.get("workflow_type") == "lld":
        return "N0b_analyze_codebase"
    return "N1_generate_draft"


def route_after_generate_draft(
    state: RequirementsWorkflowState,
) -> Literal["N_ponder_stibbons", "N2_human_gate_draft", "N3_review", "HALT"]:
    """Route after generate_draft node.

    Routes to:
    - N_ponder_stibbons: LLD workflow — auto-fix before validation (#565)
    - N2_human_gate_draft: Issue workflow with gate enabled
    - N3_review: Issue workflow with gate disabled
    - HALT: Error generating draft (Issue #486)

    Issue #565: LLD workflows now route through Ponder (auto-fix) BEFORE
    mechanical validation, so fixes apply before validation loops back.

    Args:
        state: Current workflow state.

    Returns:
        Next node name.
    """
    if state.get("error_message"):
        return "HALT"

    # Issue #565: LLD workflows go through Ponder auto-fix first
    if state.get("workflow_type") == "lld":
        return "N_ponder_stibbons"

    # Issue workflows skip mechanical validation
    if state.get("config_gates_draft", True):
        return "N2_human_gate_draft"
    else:
        return "N3_review"


def route_after_validate_mechanical(
    state: RequirementsWorkflowState,
) -> Literal["N1b_validate_test_plan", "N1_generate_draft", "HALT"]:
    """Route after validate_lld_mechanical node.

    Issue #277: Routes based on validation result.
    Issue #334: Prints validation errors to console for immediate feedback.
    Issue #166: On pass, routes to N1b (test plan validation) instead of N2.
    Issue #486: Max iteration exits route to HALT.

    Routes to:
    - N1b_validate_test_plan: Validation passed (Issue #166)
    - N1_generate_draft: Validation failed (BLOCKED), return to drafter
    - HALT: Max iterations reached

    Args:
        state: Current workflow state.

    Returns:
        Next node name.
    """
    # Check for validation failure (BLOCKED status)
    if state.get("lld_status") == "BLOCKED":
        # Issue #334: Print validation errors to console for user visibility
        validation_errors = state.get("validation_errors", [])
        if validation_errors:
            print_validation_errors(validation_errors)

        # Check max iterations before looping back
        iteration_count = state.get("iteration_count", 0)
        max_iterations = state.get("max_iterations", 3)
        if iteration_count >= max_iterations:
            print(f"    [ROUTING] Max iterations ({max_iterations}) reached with validation errors - halting")
            emit("workflow.halt_and_plan", repo=state.get("repo_root") or state.get("target_repo", ""), metadata={"reason": "max_iterations_mechanical", "issue": state.get("issue_number")})
            return "HALT"
        print("    [ROUTING] Mechanical validation failed - returning to drafter")
        return "N1_generate_draft"

    # #3864: an error that is not a BLOCKED validation (which carries its own
    # error_message into the retry above) used to go on to N1b as a pass.
    if state.get("error_message"):
        return "HALT"

    # Issue #166: Validation passed - proceed to test plan validation
    return "N1b_validate_test_plan"


def route_after_validate_test_plan(
    state: RequirementsWorkflowState,
) -> Literal["N2_human_gate_draft", "N3_review", "N1_generate_draft", "HALT"]:
    """Route after validate_test_plan node.

    Issue #166: Routes based on test plan validation result.
    Issue #565: Pass now routes to N2/N3 (Ponder already ran before validation).
    Issue #486: Error/max-iteration routes to HALT.

    Routes to:
    - N2_human_gate_draft: Validation passed, gate enabled
    - N3_review: Validation passed, gate disabled
    - N1_generate_draft: Validation failed, return to drafter
    - HALT: Error or max iterations reached

    Args:
        state: Current workflow state.

    Returns:
        Next node name.
    """
    if state.get("error_message"):
        return "HALT"

    # Check if test plan validation failed (lld_status set to BLOCKED by node)
    result = state.get("test_plan_validation_result")
    if result and not result.get("passed", False):
        # Check max iterations before looping back
        iteration_count = state.get("iteration_count", 0)
        max_iterations = state.get("max_iterations", 3)
        if iteration_count >= max_iterations:
            # #2042: say what could not be fixed. This halt reported
            # `Error: unknown` with an empty message, so a run that stopped here
            # gave no way to tell WHICH check failed -- characterising one took
            # two runs and re-executing the checker by hand. The detail is right
            # there in the result and was simply never carried out.
            summary = describe_validation_failure(result)
            print(
                f"    [ROUTING] Max iterations ({max_iterations}) reached with "
                f"test plan errors - halting"
            )
            print(f"    [ROUTING] Unfixed: {summary}")
            # The node has already put this summary in error_message on its
            # final-iteration return; a router's state writes are discarded at
            # the graph boundary (#2018's channel rule), so nothing is set here.
            return "HALT"
        print("    [ROUTING] Test plan validation failed - returning to drafter")
        return "N1_generate_draft"

    # Issue #565: Validation passed — proceed to human gate or review
    if state.get("config_gates_draft", True):
        return "N2_human_gate_draft"
    else:
        return "N3_review"


def route_after_analyze_codebase(
    state: RequirementsWorkflowState,
) -> Literal["N0c_analyze_requirements", "HALT"]:
    """Route after N0b analyze_codebase.

    #3864: the N0b -> N0c edge was unconditional, so an N0b error (the LLD arc
    worktree could not be cut) ran N0c's model calls before anything halted.
    """
    if state.get("error_message"):
        return "HALT"
    return "N0c_analyze_requirements"


def route_after_ponder(
    state: RequirementsWorkflowState,
) -> Literal["N1_5_validate_mechanical", "HALT"]:
    """Route after Ponder Stibbons auto-fix node.

    Issue #565: Ponder now runs BEFORE validation, so fixes are validated
    immediately at N1.5. #3864: a Ponder error routes to HALT; the edge used
    to be unconditional. N1 clears error_message on success, so a BLOCKED
    validation's message from the previous round never reaches this check.

    Args:
        state: Current workflow state.

    Returns:
        Next node name.
    """
    if state.get("error_message"):
        return "HALT"
    return "N1_5_validate_mechanical"


def route_from_human_gate_draft(
    state: RequirementsWorkflowState,
) -> Literal["N3_review", "N1_generate_draft", "END", "HALT"]:
    """Route from human_gate_draft node.

    Routes based on next_node set by the gate:
    - N3_review: Send to review
    - N1_generate_draft: Revise draft
    - END: Manual handling (normal exit, not error — no HALT needed)
    - HALT: a decision the gate never makes (#3864); it used to end the run
      as if the human had chosen manual handling. And a gate that stopped
      with an error (#3585), whatever next_node it names: this router read
      next_node alone.

    Args:
        state: Current workflow state.

    Returns:
        Next node name.
    """
    if state.get("error_message"):
        return "HALT"
    next_node = state.get("next_node", "")

    if next_node == "N3_review":
        return "N3_review"
    elif next_node == "N1_generate_draft":
        return "N1_generate_draft"
    elif next_node == "END":
        return "END"
    return "HALT"


def route_after_review(
    state: RequirementsWorkflowState,
) -> Literal["N4_human_gate_verdict", "N5_finalize", "N1_generate_draft", "N3_review", "HALT"]:
    """Route after review node.

    Issue #248: Extended routing for open questions loop.
    Issue #486: Error routes to HALT. Two-strike stagnation detection.

    Routes to:
    - N4_human_gate_verdict: Gate enabled OR open questions HUMAN_REQUIRED
    - N5_finalize: Gate disabled and approved
    - N1_generate_draft: Gate disabled and blocked (if iterations remain)
    - N3_review: Open questions UNANSWERED (loop back for followup)
    - HALT: Error in review, max iterations, or two-strike stagnation

    Args:
        state: Current workflow state.

    Returns:
        Next node name.
    """
    if state.get("error_message"):
        return "HALT"

    # Issue #248: Check open questions status first
    open_questions_status = state.get("open_questions_status", "NONE")

    # If HUMAN_REQUIRED, force human gate regardless of gate config
    if open_questions_status == "HUMAN_REQUIRED":
        print("    [ROUTING] Open questions marked HUMAN REQUIRED - escalating to human gate")
        return "N4_human_gate_verdict"

    # If UNANSWERED, loop back to review (not draft - this is a review followup)
    # But respect max_iterations to prevent infinite loops.
    # Closes #1509: gate on verdict_count (incremented exactly once per N3
    # review in review.py:86), NOT iteration_count (bumped by N1, Ponder,
    # N1B etc. on every state-touching node — exhausts max before the
    # first revise round can fire).
    if open_questions_status == "UNANSWERED":
        verdict_count = state.get("verdict_count", 0)
        max_iterations = state.get("max_iterations", 3)
        if verdict_count >= max_iterations:
            # #3864: this used to hand the unanswered questions to the verdict
            # gate, which in auto mode finalizes; the cap is a failure.
            print(f"    [ROUTING] Max iterations ({max_iterations}) reached with unanswered questions - halting")
            emit("workflow.halt_and_plan", repo=state.get("repo_root") or state.get("target_repo", ""), metadata={"reason": "max_iterations_open_questions", "issue": state.get("issue_number")})
            return "HALT"
        print("    [ROUTING] Open questions unanswered - looping back to drafter for revision")
        return "N1_generate_draft"

    # Normal routing
    if state.get("config_gates_verdict", True):
        return "N4_human_gate_verdict"
    else:
        # Auto-route based on verdict
        lld_status = state.get("lld_status", "PENDING")
        if lld_status == "APPROVED":
            return "N5_finalize"
        else:
            # Issue #486: Two-strike stagnation detection
            if lld_status == "BLOCKED" and state.get("previous_review_feedback"):
                current_feedback = state.get("current_verdict", "")
                previous_feedback = state.get("previous_review_feedback", "")
                # Issue #503: Structured two-strike comparison
                from assemblyzero.core.verdict_schema import same_blocking_issues
                if same_blocking_issues(current_feedback, previous_feedback):
                    print("    [HALT] Two consecutive BLOCKED verdicts with same issues. Halting.")
                    emit("workflow.halt_and_plan", repo=state.get("repo_root") or state.get("target_repo", ""), metadata={"reason": "stagnation", "issue": state.get("issue_number")})
                    return "HALT"

            # Check max iterations before looping back.
            # Closes #1509: gate on verdict_count (one increment per N3
            # review) so the revise loop can actually fire. iteration_count
            # is bumped by N1, Ponder, N1B, etc. and exhausts the cap on
            # the first forward pass — that gated the revise loop closed
            # before the first reviewer verdict could trigger a re-draft.
            verdict_count = state.get("verdict_count", 0)
            max_iterations = state.get("max_iterations", 3)
            if verdict_count >= max_iterations:
                # #3864: the cap reached with a draft that is still not
                # APPROVED used to go to N5 and finalize it; it halts.
                print(f"    [ROUTING] Max iterations ({max_iterations}) reached with verdict {lld_status} - halting")
                emit("workflow.halt_and_plan", repo=state.get("repo_root") or state.get("target_repo", ""), metadata={"reason": "max_iterations_review", "issue": state.get("issue_number")})
                return "HALT"
            return "N1_generate_draft"


def _same_blocking_issues(current_feedback: str, previous_feedback: str) -> bool:
    """Check if two BLOCKED verdicts have overlapping blocking issues.

    Issue #486: Two-strike stagnation detection.
    Uses simple substring overlap heuristic: if >50% of lines from the
    current feedback appear in the previous feedback, it's stagnation.
    """
    if not current_feedback or not previous_feedback:
        return False

    current_lines = {
        line.strip().lower()
        for line in current_feedback.splitlines()
        if line.strip() and len(line.strip()) > 10  # Skip short/empty lines
    }
    previous_lines = {
        line.strip().lower()
        for line in previous_feedback.splitlines()
        if line.strip() and len(line.strip()) > 10
    }

    if not current_lines:
        return False

    overlap = current_lines & previous_lines
    overlap_ratio = len(overlap) / len(current_lines)
    return overlap_ratio > 0.5


def route_from_human_gate_verdict(
    state: RequirementsWorkflowState,
) -> Literal["N5_finalize", "N1_generate_draft", "END", "HALT"]:
    """Route from human_gate_verdict node.

    Routes based on next_node set by the gate:
    - N5_finalize: Approve and finalize
    - N1_generate_draft: Revise draft
    - END: Manual handling
    - HALT: a decision the gate never makes (#3864), or a gate that stopped
      with an error, whatever next_node it names (#3585)

    Args:
        state: Current workflow state.

    Returns:
        Next node name.
    """
    if state.get("error_message"):
        return "HALT"
    next_node = state.get("next_node", "")

    if next_node == "N5_finalize":
        return "N5_finalize"
    elif next_node == "N1_generate_draft":
        return "N1_generate_draft"
    elif next_node == "END":
        return "END"
    return "HALT"


def route_after_finalize(
    state: RequirementsWorkflowState,
) -> Literal["N1_generate_draft", "END", "HALT"]:
    """Route after finalize node.

    #2233: a finalize validation failure goes back to the revision node with
    the named errors as feedback — the same destination a mechanical-validation
    failure already takes, and for the same reason. It is a mechanical defect
    in a finished document, so it is repaired as edits (#2200) rather than
    paid for again: the run that motivated this discarded an APPROVED draft,
    re-ran every validated stage, and reached the identical block.

    #3864: a finalize that stopped with an error routes to HALT. It used to end
    the workflow at END, leaving the orchestrator to read ``error_message``
    with no HALT record and no alert.

    Routes to:
    - N1_generate_draft: finalize blocked and repair budget remains (#2233)
    - HALT: finalize stopped with an error
    - END: workflow complete

    Args:
        state: Current workflow state.

    Returns:
        Next node name.
    """
    if state.get("finalize_repair_pending"):
        print(
            "    [ROUTING] Finalize validation failed - returning to the "
            "revision node with the errors as feedback (#2233)"
        )
        return "N1_generate_draft"
    if state.get("error_message"):
        return "HALT"
    return "END"


# =============================================================================
# Graph Creation
# =============================================================================


def create_requirements_graph(start_at: str = N0_LOAD_INPUT) -> StateGraph:
    """Create the requirements workflow graph.

    Graph structure (LLD workflow):
        START -> N0 -> N0b -> N1 -> N1.5 -> N1b -> N2 -> N3 -> N4 -> N5 -> END
                              ^                          |         |
                              |                          v         |
                              +----------<---------------+---------+

    Issue #248: N3 can now loop back to N1 when open questions are
    unanswered, or force N4 when questions require human decision.

    Issue #166: N1b validates test plan coverage after structural validation.

    Issue #401: N0b analyzes target codebase for context (LLD workflows only).

    Args:
        start_at: The node START enters. A resumed review (#536) enters at
            N3 with its draft already in state, and every route after it is
            this graph's own. #3237: it used to hand-build a second copy of
            the graph, whose routes drifted from these.

    Returns:
        Uncompiled StateGraph.

    Raises:
        ValueError: start_at is not a node of this graph.
    """
    # Create graph with state schema
    graph = StateGraph(RequirementsWorkflowState)

    # #2158: every node narrates its graph position on entry, sourced from
    # the atlas (#2157) so the lines can never drift from the real graph.
    from assemblyzero.workflows.narration import narrated
    from assemblyzero.workflows.requirements.atlas import ATLAS, TOTAL_STEPS

    def _add(name, fn):
        graph.add_node(name, narrated(name, fn, ATLAS, TOTAL_STEPS, stage="lld"))

    # Add nodes
    _add(N0_LOAD_INPUT, load_input)
    _add(N0B_ANALYZE_CODEBASE, analyze_codebase)  # Issue #401
    _add(N0C_ANALYZE_REQUIREMENTS, analyze_requirements)  # Issue #1899
    _add(N1_GENERATE_DRAFT, generate_draft)
    _add(N1_5_VALIDATE_MECHANICAL, validate_lld_mechanical)  # Issue #277
    _add(N1B_VALIDATE_TEST_PLAN, validate_test_plan_node)  # Issue #166
    _add(N_PONDER, ponder_stibbons_node)  # Issue #307
    _add(N2_HUMAN_GATE_DRAFT, human_gate_draft)
    _add(N3_REVIEW, review)
    _add(N4_HUMAN_GATE_VERDICT, human_gate_verdict)
    _add(N5_FINALIZE, finalize)
    _add(HALT, create_halt_node("requirements"))  # Issue #486

    # Add edges
    # START -> N0, or the node a resumed run enters at (#3237)
    if start_at not in graph.nodes:
        raise ValueError(
            f"start_at={start_at!r} is not a node of the requirements graph; "
            f"its nodes are {sorted(graph.nodes)}"
        )
    graph.add_edge(START, start_at)

    # HALT -> END (Issue #486: HALT processes error, then terminates)
    graph.add_edge(HALT, END)

    # N0 -> N0b (LLD) or N1 or HALT (on error)
    # Issue #401: LLD workflows go through codebase analysis
    graph.add_conditional_edges(
        N0_LOAD_INPUT,
        route_after_load_input,
        {
            "N0b_analyze_codebase": N0B_ANALYZE_CODEBASE,
            "N1_generate_draft": N1_GENERATE_DRAFT,
            "HALT": HALT,
        },
    )

    # N0b -> N0c (Issue #1899: requirements-ambiguity gate before any
    # generation spends tokens) -> N1 or HALT. #3864: N0b's error (the arc
    # worktree could not be cut) used to run N0c's model calls first.
    graph.add_conditional_edges(
        N0B_ANALYZE_CODEBASE,
        route_after_analyze_codebase,
        {
            "N0c_analyze_requirements": N0C_ANALYZE_REQUIREMENTS,
            "HALT": HALT,
        },
    )
    graph.add_conditional_edges(
        N0C_ANALYZE_REQUIREMENTS,
        route_after_analyze_requirements,
        {
            "N1_generate_draft": N1_GENERATE_DRAFT,
            "HALT": HALT,
        },
    )

    # N1 -> Ponder (LLD) or N2 or N3 or HALT (based on workflow type, gates, error)
    # Issue #565: LLD workflows go through Ponder auto-fix first
    graph.add_conditional_edges(
        N1_GENERATE_DRAFT,
        route_after_generate_draft,
        {
            "N_ponder_stibbons": N_PONDER,
            "N2_human_gate_draft": N2_HUMAN_GATE_DRAFT,
            "N3_review": N3_REVIEW,
            "HALT": HALT,
        },
    )

    # N1.5 -> N1b or N1 or HALT (based on validation result)
    # Issue #277: Mechanical validation routes based on BLOCKED status
    # Issue #166: On pass, routes to N1b (test plan validation)
    graph.add_conditional_edges(
        N1_5_VALIDATE_MECHANICAL,
        route_after_validate_mechanical,
        {
            "N1b_validate_test_plan": N1B_VALIDATE_TEST_PLAN,
            "N1_generate_draft": N1_GENERATE_DRAFT,
            "HALT": HALT,
        },
    )

    # N1b -> N2 or N3 or N1 or HALT (based on test plan validation)
    # Issue #565: Pass goes to N2/N3 (Ponder already ran before validation)
    graph.add_conditional_edges(
        N1B_VALIDATE_TEST_PLAN,
        route_after_validate_test_plan,
        {
            "N2_human_gate_draft": N2_HUMAN_GATE_DRAFT,
            "N3_review": N3_REVIEW,
            "N1_generate_draft": N1_GENERATE_DRAFT,
            "HALT": HALT,
        },
    )

    # Ponder -> N1.5 (Issue #565: auto-fix before validation)
    graph.add_conditional_edges(
        N_PONDER,
        route_after_ponder,
        {
            "N1_5_validate_mechanical": N1_5_VALIDATE_MECHANICAL,
            "HALT": HALT,  # #3864
        },
    )

    # N2 -> N3 or N1 or END (based on human decision), or HALT (#3864)
    graph.add_conditional_edges(
        N2_HUMAN_GATE_DRAFT,
        route_from_human_gate_draft,
        {
            "N3_review": N3_REVIEW,
            "N1_generate_draft": N1_GENERATE_DRAFT,
            "END": END,
            "HALT": HALT,
        },
    )

    # N3 -> N4 or N5 or N1 or N3 or HALT (based on gates, verdict, open questions, stagnation)
    # Issue #248: Added N3_review as possible target for open questions loop
    # Issue #486: Added HALT for error/stagnation
    graph.add_conditional_edges(
        N3_REVIEW,
        route_after_review,
        {
            "N4_human_gate_verdict": N4_HUMAN_GATE_VERDICT,
            "N5_finalize": N5_FINALIZE,
            "N1_generate_draft": N1_GENERATE_DRAFT,
            "N3_review": N3_REVIEW,
            "HALT": HALT,
        },
    )

    # N4 -> N5 or N1 or END (based on human decision), or HALT (#3864)
    graph.add_conditional_edges(
        N4_HUMAN_GATE_VERDICT,
        route_from_human_gate_verdict,
        {
            "N5_finalize": N5_FINALIZE,
            "N1_generate_draft": N1_GENERATE_DRAFT,
            "END": END,
            "HALT": HALT,
        },
    )

    # N5 -> N1 or END
    # #2233: a blocked finalize is repaired as an edit-script revision, never
    # by regenerating the attempt. This edge is what makes that possible; the
    # unconditional N5 -> END it replaces is what forced the orchestrator to
    # re-pay for an approved draft.
    graph.add_conditional_edges(
        N5_FINALIZE,
        route_after_finalize,
        {
            "N1_generate_draft": N1_GENERATE_DRAFT,
            "END": END,
            "HALT": HALT,  # #3864
        },
    )

    return graph
