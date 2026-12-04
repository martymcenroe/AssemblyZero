"""N3: Review node for Requirements Workflow.

Issue #101: Unified Requirements Workflow
Issue #248: Add post-review open questions check
Issue #257: Update draft with resolved open questions after approval
Issue #775: Replace regex LLM output parsing with structured JSON schema

Uses the configured reviewer LLM to review the current draft.
Saves verdict to audit trail and updates verdict history.

#3585 (ADR 0236): a review that cannot reach a usable verdict returns
``error_message``, which routes to HALT, and HALT alerts. A failed reviewer
call is reported with the provider's own cause, never as an unreadable
response. The audit_dir and the target repository's structure are settled
before the reviewer is paid for. A REVISE verdict without its Tier sections
breaks the reviewer contract and halts. An APPROVED draft whose resolutions
cannot be applied stops rather than going forward without them.
"""

import difflib
import logging
import re
import sys
from pathlib import Path
from typing import Any

from assemblyzero.core.interface_surface import format_interface_map_section
from assemblyzero.core.llm_provider import get_cumulative_cost, get_provider
from assemblyzero.utils.cost_tracker import accumulate_node_cost, accumulate_node_tokens
from assemblyzero.core.verdict_schema import (
    FEEDBACK_SCHEMA,
    FeedbackResult,
    StructuredContractError,
    is_none_placeholder,
    parse_markdown_feedback,
    parse_structured_feedback,
    scan_open_questions_section,
)
from assemblyzero.workflows.requirements.audit import (
    load_review_prompt,
    next_file_number,
    save_audit_file,
)
from assemblyzero.workflows.requirements.runtime_homes import (
    format_runtime_homes_section,
    requirement_trace_brief,
)
from assemblyzero.workflows.requirements.state import RequirementsWorkflowState

logger = logging.getLogger(__name__)


class ReviewerCallError(RuntimeError):
    """The reviewer provider call itself failed (#3585).

    Distinct from ``StructuredContractError``, which is an answer that broke
    the contract: this is no answer at all, and its cause is the provider's.
    """


class DraftUpdateError(RuntimeError):
    """An APPROVED verdict's resolutions could not be applied (#3585)."""


def _loud(message: str) -> str:
    """One ERROR line on stderr and in the log (ADR 0236 property 1)."""
    logger.error("[N3] %s", message)
    print(f"ERROR [N3] {message}", file=sys.stderr, flush=True)
    return message


def _audit_dir_problem(state: RequirementsWorkflowState) -> str:
    """Why the run's audit_dir cannot take the verdict, or "" when it can.

    N0 makes every run's audit_dir; one that is unset or absent here meant the
    verdict was paid for and then not saved to lineage, without a word (#3585).
    """
    audit_dir = str(state.get("audit_dir", "") or "")
    if not audit_dir:
        return "the run has no audit_dir"
    if not Path(audit_dir).is_dir():
        return f"the audit_dir {audit_dir} does not exist"
    return ""


def _require_success(result: Any, which: str) -> None:
    """Raise ReviewerCallError when a reviewer call did not succeed (#3585).

    The failed call's empty response used to be parsed as an unreadable
    answer and re-asked, so the provider's own error never reached the halt.
    """
    if not getattr(result, "success", False):
        cause = getattr(result, "error_message", "") or "the provider gave no error message"
        raise ReviewerCallError(f"the {which} failed: {cause}")


# Closes #1511: lines under "## Tier 1: BLOCKING Issues" that mean "no
# real issues" — boilerplate subcategory placeholders the reviewer emits
# for Cost / Safety / Security / Legal when nothing is wrong.
_TIER1_PLACEHOLDER_PATTERNS = (
    "no issues found",
    "no blocking issues found",
)


_TIER1_CHECKBOX = re.compile(r"^\s*-\s*\[.\]\s*(.+)$")

# Markdown horizontal rules: they separate, they say nothing.
_TIER1_RULES = frozenset({"---", "***", "___"})


def _count_tier1_blocking_issues(rationale: str) -> int | None:
    """Count real Tier 1 BLOCKING issues in the reviewer's rationale.

    The reviewer emits a `## Tier 1: BLOCKING Issues` section containing
    one subsection per concern category (Cost, Safety, Security, Legal).
    When no blocking issues exist, each subcategory shows `- [ ] No issues
    found.` — those are placeholders, not real issues.

    Returns the count of real Tier 1 issue lines after filtering placeholders.
    Returns 0 if the Tier 1 section is absent or all lines are placeholders.

    Returns None when no real checkbox issue was found and the section holds a
    line that is none of a heading, a rule, a checkbox bullet, an indented
    note under one, or a placeholder (#2985): a numbered list, a plain bullet,
    a table or prose. The count only reads checkbox bullets, so such a section
    is unread, not empty, and the caller must not upgrade on it. It used to
    count 0, so a REVISE naming blocking issues in another shape was APPROVED.

    Closes #1511.
    """
    tier1_match = re.search(
        r"## Tier 1: BLOCKING Issues\s*\n(.*?)(?=\n## Tier 2|\Z)",
        rationale,
        re.DOTALL,
    )
    if not tier1_match:
        return 0

    real_issues: list[str] = []
    unread: list[str] = []
    in_checkbox_item = False
    for line in tier1_match.group(1).splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        checkbox = _TIER1_CHECKBOX.match(line)
        if checkbox:
            in_checkbox_item = True
            text = checkbox.group(1)
            if not any(p in text.lower() for p in _TIER1_PLACEHOLDER_PATTERNS):
                real_issues.append(text.strip())
            continue
        if stripped.startswith("#") or stripped in _TIER1_RULES:
            in_checkbox_item = False
            continue
        if in_checkbox_item and line[:1].isspace():
            continue  # a note indented under the checkbox item above it
        if any(p in stripped.lower() for p in _TIER1_PLACEHOLDER_PATTERNS):
            continue
        unread.append(stripped)

    if unread and not real_issues:
        return None
    return len(real_issues)


def _add_usage(usage: dict[str, int] | None, result) -> None:
    """Add one call's token counts into ``usage`` (#2984). A stub may omit them."""
    if usage is None:
        return
    usage["input"] = usage.get("input", 0) + (getattr(result, "input_tokens", 0) or 0)
    usage["output"] = usage.get("output", 0) + (getattr(result, "output_tokens", 0) or 0)


def _invoke_reviewer_with_feedback_schema(
    provider,
    prompt: str,
    system: str,
    *,
    usage: dict[str, int] | None = None,
) -> FeedbackResult:
    """Call reviewer with FEEDBACK_SCHEMA and parse structured response.

    Issue #775: Uses response_schema for Gemini, json_schema for all other
    providers (the Claude CLI among them).
    An answer in neither the JSON contract nor the review template is
    re-asked once, then rejected.

    #2984: when ``usage`` is given, each successful call's ``input``/``output``
    tokens are added into it, the first and any re-ask, so the spend is
    counted even when the answer is then rejected. A failed call raises
    ``ReviewerCallError`` before its counts are added; the caller then halts
    and reports no tokens.

    Raises:
        ReviewerCallError: the first call or the re-ask failed (#3585).
        StructuredContractError: both answers were unreadable.
    """
    result = provider.invoke(system, prompt, json_schema=FEEDBACK_SCHEMA)
    _require_success(result, "reviewer call")
    _add_usage(usage, result)
    # Issue #1843: the payload lives on .response — `.content` never existed,
    # so parses ran against the stringified dataclass and always fell back.
    raw = getattr(result, "response", None) or ""
    try:
        return parse_structured_feedback(raw)
    except StructuredContractError as first:
        # #2835: the Review Instructions hand the reviewer the 0702c markdown
        # template and the transport asks for JSON; when it follows the
        # template (run 14, 2026-09-05) the verdict is fully legible and is
        # read as our own format (standard 0028 §3).
        template = parse_markdown_feedback(raw)
        if template is not None:
            print(
                "    [N3] verdict read from the 0702c review template, not JSON "
                f"(#2835): {template['verdict']}"
            )
            return template
        # Neither shape. One re-ask, naming the defect; then the rejection.
        print(
            "    [N3] reviewer answered in neither the JSON contract nor the "
            "review template; asking once more for the JSON object (#2835)."
        )
        retry = provider.invoke(
            system + _REASK_FOR_JSON, prompt, json_schema=FEEDBACK_SCHEMA
        )
        _require_success(retry, "reviewer re-ask")
        _add_usage(usage, retry)
        raw_retry = getattr(retry, "response", None) or ""
        try:
            return parse_structured_feedback(raw_retry)
        except StructuredContractError as second:
            template = parse_markdown_feedback(raw_retry)
            if template is not None:
                print(
                    "    [N3] re-asked verdict read from the 0702c review template "
                    f"(#2835): {template['verdict']}"
                )
                return template
            raise StructuredContractError(
                "feedback",
                f"unreadable twice -- first: {first.reason}; re-ask: {second.reason}",
                raw_retry,
            ) from second


#: Appended to the system prompt for the one re-ask (#2835).
_REASK_FOR_JSON = (
    "\n\nYour previous answer was neither the JSON object the Response Format "
    "section requires nor the review template. Answer again with ONLY that "
    "JSON object: keys verdict (APPROVED, REVISE or DISCUSS), rationale, "
    "feedback_items, open_questions."
)


def review(state: RequirementsWorkflowState) -> dict[str, Any]:
    """N3: Review draft using configured reviewer.

    Steps:
    1. Load review prompt from assemblyzero_root
    2. Build review content (draft + context)
    3. Call reviewer LLM
    4. Save verdict to audit trail
    5. Update verdict_count and verdict_history
    6. Determine lld_status from verdict
    7. Check for open questions resolution (Issue #248)
    8. Update draft with resolutions if APPROVED (Issue #257)

    Args:
        state: Current workflow state.

    Returns:
        State updates with current_verdict, verdict_count, verdict_history,
        open_questions_status, and updated_draft (if APPROVED).
    """
    workflow_type = state.get("workflow_type", "lld")
    assemblyzero_root = Path(state.get("assemblyzero_root", ""))
    audit_dir = Path(state.get("audit_dir", ""))
    current_draft = state.get("current_draft", "")
    verdict_history = list(state.get("verdict_history", []))

    verdict_count = state.get("verdict_count", 0) + 1
    print(f"\n[N3] Reviewing draft (review #{verdict_count})...")

    # #3585: before anything is spent; the verdict save used to be skipped.
    problem = _audit_dir_problem(state)
    if problem:
        return {"error_message": _loud(
            f"Reviewer not called: {problem}, so the verdict could not be "
            f"recorded in the run's lineage"
        )}

    # Determine review prompt path based on workflow type
    if workflow_type == "issue":
        prompt_path = Path("docs/skills/0701c-Issue-Review-Prompt.md")
    else:
        prompt_path = Path("docs/skills/0702c-LLD-Review-Prompt.md")

    # Load review prompt
    try:
        review_prompt = load_review_prompt(prompt_path, assemblyzero_root)
    except FileNotFoundError as e:
        return {"error_message": str(e)}

    # Get reviewer provider
    # Issue #773: Pass effort level to Claude reviewer. #3563: the reviewer
    # is the run profile's `requirements.review` seat (`mock:review` under the
    # mock profile), with the seat's effort.
    from assemblyzero.core.seats import resolve

    reviewer_spec = "(unresolved)"
    try:
        reviewer_seat = resolve(state, "requirements.review")
        reviewer_spec = reviewer_seat.spec
        reviewer = get_provider(reviewer_spec, effort=reviewer_seat.effort)
    except ValueError as e:
        return {"error_message": f"Invalid reviewer: {e}"}

    # System prompt for reviewing
    system_prompt = """You are a Principal Architect, Systems Engineer, and Test Plan Execution Guru.

Your role is to perform a strict gatekeeper review of design documents before implementation begins.

Key responsibilities:
- Answer any open questions in Section 1 with concrete recommendations
- Evaluate cost, safety, security, and legal concerns
- Verify test coverage meets requirements
- Provide a structured verdict: APPROVED or BLOCKED

Follow the Review Instructions exactly. Be specific about what needs to change for BLOCKED verdicts."""

    # Issue #491: Build review content with diff-aware support
    previous_draft = state.get("previous_draft", "")
    # #1441: Inject target_repo context so reviewer doesn't grade the LLD
    # against AssemblyZero's structure (cwd-bleed via Gemini CLI).
    try:
        target_repo_context = _build_target_repo_context(
            target_repo=state.get("target_repo", ""),
            assemblyzero_root=state.get("assemblyzero_root", ""),
        )
    except OSError as e:
        return {"error_message": _loud(
            f"Reviewer not called: the target repository's structure cannot be "
            f"listed for the reviewer ({type(e).__name__}: {e})"
        )}
    # #4500: the reviewer reads the design against the same real interfaces the
    # drafter had. It approved one in 15 s that listed the target's core module
    # as a new file, with no way to see that it was not.
    interface_section = format_interface_map_section(state.get("interface_map") or {})
    if interface_section:
        target_repo_context = f"{target_repo_context}{interface_section}\n\n"
    # #4537: the reviewer passed, in three lines, a plan whose requirements
    # described runtime behaviour no listed file could run. It now sees where
    # the issue's concepts are built, and is asked of every requirement which
    # listed file implements it; one that none can is a blocking finding.
    if workflow_type == "lld":
        homes_section = format_runtime_homes_section(state.get("runtime_homes") or {})
        if homes_section:
            target_repo_context = f"{target_repo_context}{homes_section}\n\n"
        trace_brief = requirement_trace_brief(current_draft)
        if trace_brief:
            review_prompt = f"{review_prompt}\n\n{trace_brief}"
    review_content = _build_review_content(
        current_draft=current_draft,
        review_prompt=review_prompt,
        previous_draft=previous_draft,
        target_repo_context=target_repo_context,
    )

    # Call reviewer
    print(f"    Reviewer: {reviewer_spec}")
    cost_before = get_cumulative_cost()

    # Issue #775: Use structured schema-passing helper (REQ-2).
    # _invoke_reviewer_with_feedback_schema passes FEEDBACK_SCHEMA to the
    # provider, then parses the response through parse_structured_feedback.
    # Standard 0028: a response that violates the contract is rejected —
    # the error return below hands it to the stage retry machinery, which
    # is the bounded re-ask. No degraded parse exists.
    reviewer_usage: dict[str, int] = {"input": 0, "output": 0}
    try:
        feedback_result = _invoke_reviewer_with_feedback_schema(
            reviewer, review_content, system_prompt, usage=reviewer_usage,
        )
    except StructuredContractError as e:
        msg = f"Reviewer response rejected: {e}"
        print(f"    ERROR: {msg}")
        return {"error_message": msg}
    except ReviewerCallError as e:
        return {"error_message": _loud(f"Reviewer {reviewer_spec} gave no verdict: {e}")}

    node_cost_usd = get_cumulative_cost() - cost_before

    # Issue #476: Budget check
    cumulative = get_cumulative_cost()
    budget = state.get("cost_budget_usd", 0.0)
    if budget > 0 and cumulative > budget:
        msg = f"[BUDGET] ${cumulative:.2f} exceeds ${budget:.2f} budget. Halting."
        print(f"    {msg}")
        return {"error_message": msg}

    # Keep `response` available for downstream code that reads the raw text
    # (e.g., logging, state snapshots). Raw text no longer primary; structured result is authoritative.
    response = ""
    verdict_status = feedback_result["verdict"]
    # #1766's UNKNOWN check is gone: under standard 0028 the parse either
    # yields a schema-valid verdict or raises StructuredContractError above
    # — UNKNOWN can no longer reach this point.
    # Backward compat: derive `structured` dict for any remaining callers
    structured = {"verdict": verdict_status, "rationale": feedback_result["rationale"]}

    # Closes #1511: REVISE means "there's something to address." Tier 1 =
    # BLOCKING (must fix). Tier 2 = HIGH PRIORITY (should fix but not a
    # release blocker). Conflating them halts pipelines when the writer
    # has converged on Tier 1 but the reviewer still has Tier 2 polish
    # items. When REVISE has zero Tier 1 issues AND the rationale is
    # well-formed (has both Tier sections), treat as APPROVED — Tier 2
    # feedback stays in the review log as known-issues but does not
    # block the spec stage.
    #
    # #3585: a REVISE whose rationale has no Tier 1 section breaks the
    # reviewer's contract, and halts naming it. It used to be set to BLOCKED
    # and looped back with no message, so the drafter revised against
    # feedback that did not say whether anything blocks. A Tier 1 section
    # with no Tier 2 section still says that much, so it is read as before:
    # BLOCKED, since approving needs the whole template (#1511).
    rationale_text = feedback_result.get("rationale", "")
    has_tier1 = "## Tier 1: BLOCKING Issues" in rationale_text
    well_formed_rationale = has_tier1 and "## Tier 2:" in rationale_text
    if verdict_status == "REVISE" and not has_tier1:
        return {"error_message": _loud(
            f"Reviewer response rejected: {reviewer_spec} returned REVISE "
            f"without the '## Tier 1: BLOCKING Issues' section the review "
            f"contract requires, so whether anything blocks cannot be told "
            f"(rationale: {rationale_text[:200]!r})"
        )}
    if verdict_status == "APPROVED":
        lld_status = "APPROVED"
    elif verdict_status == "REVISE":
        tier1_count = _count_tier1_blocking_issues(rationale_text)
        if tier1_count is None:
            # #2985: the count reads checkbox bullets only, so a Tier 1
            # section in another shape is unread, never an upgrade.
            lld_status = "BLOCKED"
            print(
                "    [VERDICT] REVISE with a Tier 1 section not in checkbox "
                "form — BLOCKED, not upgraded (#1511 counts `- [ ]` bullets "
                "only)."
            )
        elif well_formed_rationale and tier1_count == 0:
            lld_status = "APPROVED"
            print(
                "    [VERDICT] REVISE with no Tier 1 BLOCKING issues — "
                "treating as APPROVED (#1511). Tier 2 feedback retained "
                "in review log as known issues."
            )
        else:
            lld_status = "BLOCKED"
            print(
                f"    [VERDICT] REVISE with {tier1_count} Tier 1 "
                f"BLOCKING issue(s) — BLOCKED."
            )
    elif verdict_status == "DISCUSS":
        lld_status = "BLOCKED"
    else:
        lld_status = "BLOCKED"

    print(f"    Parsed structured verdict: {verdict_status}")

    # Build verdict_content for audit trail from feedback_result
    verdict_content = feedback_result.get("rationale", "")
    if not verdict_content:
        items = feedback_result.get("feedback_items", [])
        if items:
            verdict_content = "\n".join(f"- {item}" for item in items)

    # Save to audit trail
    file_num = next_file_number(audit_dir)
    audit_content = f"Verdict: {verdict_status}\n\nRationale: {feedback_result.get('rationale', '')}\n"
    if feedback_result.get("feedback_items"):
        audit_content += "\n## Feedback Items\n"
        for item in feedback_result["feedback_items"]:
            audit_content += f"- {item}\n"
    # #3585: the audit_dir was checked before the reviewer was called.
    verdict_path = save_audit_file(audit_dir, file_num, "verdict.md", audit_content)

    # Issue #248: Check open questions resolution status
    # #2199: hand over the structured verdict — audit_content is rendered
    # without the open-questions field, so re-parsing it can never find
    # the reviewer's answer.
    open_questions_status = _check_open_questions_status(
        current_draft, audit_content, feedback_result
    )

    # Issue #257: Update draft with resolutions if APPROVED
    updated_draft = current_draft
    if lld_status == "APPROVED":
        try:
            updated_draft = _update_draft_with_verdict(current_draft, audit_content)
        except DraftUpdateError as e:
            return {"error_message": _loud(
                f"Reviewer APPROVED the draft, but its resolutions could not be "
                f"applied, so the draft would go forward without them: {e} "
                f"(verdict saved at {verdict_path})"
            )}
        if updated_draft != current_draft:
            print("    Draft updated with resolved open questions")

    # Issue #506: Extract actionable feedback — store structured data in state,
    # full prose stays in the audit trail file only.
    actionable_feedback = _extract_actionable_feedback(
        response, lld_status, structured, feedback_result=feedback_result
    )

    feedback_lines = len(actionable_feedback.splitlines()) if actionable_feedback else 0
    print(f"    Verdict: {lld_status} ({feedback_lines} lines in feedback)")
    print(f"    Open Questions: {open_questions_status}")
    print(f"    Saved: {verdict_path.name}")

    # Issue #506: Store extracted feedback in verdict_history, not full prose
    verdict_history.append(actionable_feedback)

    # Issue #511: Accumulate per-node cost
    node_costs = accumulate_node_cost(
        dict(state.get("node_costs", {})), "review", node_cost_usd,
    )
    node_tokens = accumulate_node_tokens(
        dict(state.get("node_tokens", {})),
        "review",
        reviewer_usage["input"],
        reviewer_usage["output"],
    )

    return {
        "current_verdict": actionable_feedback,  # Issue #506: structured feedback only
        "current_verdict_path": str(verdict_path),
        "verdict_count": verdict_count,
        "verdict_history": verdict_history,
        "file_counter": file_num,
        "lld_status": lld_status,
        "open_questions_status": open_questions_status,
        "current_draft": updated_draft,  # Issue #257: Return updated draft
        "error_message": "",
        "node_costs": node_costs,  # Issue #511
        "node_tokens": node_tokens,  # Issue #511
        "test_plan_validation_attempts": 0,  # Issue #567: reset after review
    }


def _build_target_repo_context(
    target_repo: str,
    assemblyzero_root: str,
) -> str:
    """Build a TARGET REPOSITORY CONTEXT block for the reviewer.

    #1441: The Gemini CLI reads cwd's project context (AssemblyZero) and
    judges the LLD against AssemblyZero's structure. When the target is a
    different repo (e.g., Chiron), the reviewer flags correct LLD paths
    as "Path Structure Mismatch" because they don't match AssemblyZero's.

    This block tells the reviewer explicitly: the LLD is for a DIFFERENT
    repo at the given path, the LLD's file paths refer to the TARGET's
    conventions (per the issue spec), and AssemblyZero's structure is
    NOT the comparison target.

    When target_repo == assemblyzero_root (orchestrator self-build), no
    block is needed — reviewer's cwd context is correct.

    Args:
        target_repo: Absolute path to the target repository.
        assemblyzero_root: Absolute path to AssemblyZero root.

    Returns:
        Markdown block for prepending to review content, or empty string
        when no context override is needed.

    Raises:
        NotADirectoryError: the target is not a directory (#3585).
        OSError: the target cannot be listed (#3585). Both used to put
            "structure could not be enumerated" in front of the reviewer and
            review on; an empty target is said to be empty.
    """
    if not target_repo or target_repo == assemblyzero_root:
        return ""

    target_path = Path(target_repo)
    target_name = target_path.name

    # Compute top-level structure of the target repo (dirs + key root files).
    # This grounds the reviewer in the actual target, not the cwd.
    if not target_path.is_dir():
        raise NotADirectoryError(
            f"the target repository {target_path} is not a directory"
        )
    structure_lines: list[str] = []
    for entry in sorted(target_path.iterdir()):
        if entry.name.startswith("."):
            continue
        if entry.is_dir():
            structure_lines.append(f"- `{entry.name}/`")
        elif entry.suffix in (".md", ".toml", ".yaml", ".yml", ".cfg", ".ini", ".txt"):
            structure_lines.append(f"- `{entry.name}`")

    structure_block = (
        "\n".join(structure_lines) if structure_lines else "_(no top-level entries)_"
    )

    return (
        f"## TARGET REPOSITORY CONTEXT (READ FIRST)\n\n"
        f"The LLD you are about to review is for the TARGET REPOSITORY at:\n"
        f"`{target_repo}`\n\n"
        f"This is a SEPARATE codebase from AssemblyZero (the orchestrator's "
        f"home). All file paths, module names, and structural conventions in "
        f"the LLD refer to **`{target_name}`**'s structure as defined by "
        f"`{target_name}`'s issue body and the existing files in "
        f"`{target_name}`. The authoritative source for what paths the LLD "
        f"SHOULD use is the issue body that the LLD was generated from, NOT "
        f"AssemblyZero's structure.\n\n"
        f"### `{target_name}`'s top-level structure (ground truth)\n\n"
        f"{structure_block}\n\n"
        f"**Do NOT flag the LLD as having a 'Path Structure Mismatch' on "
        f"the grounds that its paths don't match AssemblyZero's "
        f"`assemblyzero/` layout. That comparison is incorrect — the target "
        f"is `{target_name}`, not AssemblyZero.** A real path issue would "
        f"be: the LLD specifies a path that conflicts with `{target_name}`'s "
        f"existing structure shown above, OR the LLD's path violates the "
        f"issue body's explicit file specification.\n\n"
        f"---\n\n"
    )


def _build_review_content(
    current_draft: str,
    review_prompt: str,
    previous_draft: str = "",
    target_repo_context: str = "",
) -> str:
    """Build review content, optionally using diff format for revisions.

    Issue #491: When previous_draft exists and changes are <20% of total,
    send diff format instead of full draft. This reduces token usage
    significantly on revision reviews.

    Issue #1441: Optionally prepends target_repo_context to ground the
    reviewer in the target repository's structure rather than cwd's.

    Args:
        current_draft: Current draft to review.
        review_prompt: Review instructions.
        previous_draft: Previous draft for diff comparison.
        target_repo_context: Optional TARGET REPOSITORY CONTEXT block
            from _build_target_repo_context. Prepended to all return paths.

    Returns:
        Formatted review content string.
    """
    if not previous_draft:
        # First review — send full draft
        return f"{target_repo_context}## Document to Review\n\n{current_draft}\n\n## Review Instructions\n\n{review_prompt}"

    # Calculate diff
    prev_lines = previous_draft.splitlines(keepends=True)
    curr_lines = current_draft.splitlines(keepends=True)
    diff = list(difflib.unified_diff(prev_lines, curr_lines, n=3))

    if not diff:
        # No changes — send full draft (shouldn't happen in practice)
        return f"{target_repo_context}## Document to Review\n\n{current_draft}\n\n## Review Instructions\n\n{review_prompt}"

    # Count changed lines in current (additions only, exclude diff headers)
    changed_lines = sum(
        1 for line in diff
        if line.startswith("+")
        and not line.startswith("+++")
    )
    total_lines = max(len(curr_lines), 1)
    change_ratio = changed_lines / total_lines

    if change_ratio > 0.20:
        # Too many changes — diff won't help, send full draft
        return f"{target_repo_context}## Document to Review\n\n{current_draft}\n\n## Review Instructions\n\n{review_prompt}"

    # Send diff format with context
    diff_text = "".join(diff)
    return (
        f"{target_repo_context}"
        f"## CHANGES SINCE LAST REVIEW (unified diff)\n\n"
        f"Focus your review on these changes. The rest of the document is unchanged.\n\n"
        f"```diff\n{diff_text}```\n\n"
        f"## Full Document (for reference)\n\n{current_draft}\n\n"
        f"## Review Instructions\n\n{review_prompt}"
    )


def _update_draft_with_verdict(draft: str, verdict_content: str) -> str:
    """Update draft with resolutions and suggestions from verdict.

    Issue #257: After APPROVED verdict, update the draft with:
    - Resolved open questions (mark as [x] with resolution text)
    - Tier 3 suggestions (add new section)

    Args:
        draft: Current draft content.
        verdict_content: The APPROVED verdict from reviewer.

    Returns:
        Updated draft content.

    Raises:
        DraftUpdateError: a resolution or suggestion could not be applied, or
            the parser or updater raised (#3585). They used to print a warning
            (or nothing, for a missing parser module) and hand back the
            unmodified draft, which then went on as APPROVED.
    """
    from assemblyzero.workflows.requirements.parsers.draft_updater import update_draft
    from assemblyzero.workflows.requirements.parsers.verdict_parser import parse_verdict

    try:
        verdict_result = parse_verdict(verdict_content)
        updated_draft, warnings = update_draft(draft, verdict_result)
    except Exception as e:
        raise DraftUpdateError(
            f"applying the verdict to the draft raised {type(e).__name__}: {e}"
        ) from e
    if warnings:
        raise DraftUpdateError("; ".join(warnings))
    return updated_draft


# #3585: `_parse_verdict_status` is gone. It defaulted to BLOCKED on a verdict
# it could not read, and nothing in the package called it; the verdict parser
# module keeps its own.


def _extract_actionable_feedback(
    verdict_content: str,
    lld_status: str,
    structured: dict | None,
    feedback_result: FeedbackResult | None = None,
) -> str:
    """Extract actionable feedback from verdict, discarding boilerplate.

    Issue #506: Store only actionable feedback in state, not full prose.
    Full prose stays in the audit trail file. This saves ~2,000 tokens
    per iteration in the revision prompt.

    Issue #775: Prefer structured feedback_items when available.

    For structured JSON verdicts (Issue #492): extracts summary,
    blocking_issues, and suggestions.

    For unstructured verdicts: regex-extracts Tier 1, Tier 2, Suggestions,
    and Questions sections. Discards identity confirmation, pre-flight gate,
    and coverage tables (already validated mechanically).

    Args:
        verdict_content: Full raw verdict text from reviewer.
        lld_status: Parsed verdict status (APPROVED/BLOCKED).
        structured: Parsed structured verdict dict, or None.
        feedback_result: Structured FeedbackResult from parse_structured_feedback, or None.

    Returns:
        Concise actionable feedback string.
    """
    # Issue #775: Prefer structured feedback_items when available.
    #
    # #2872: the 0702c template path (#2835, source "markdown_template") is
    # the same case -- its feedback_items ARE the Tier 1 and Tier 2 bullets.
    # Left out of this branch, the template path fell through to the bare
    # `Verdict: BLOCKED` below (response is "" there, and `structured` is a
    # shell with no items), so the drafter's revision prompt carried no
    # issues and the two-strike rule compared two identical one-liners and
    # halted a loop that had just gone from three blocking issues to one.
    if feedback_result and feedback_result["source"] in ("structured", "markdown_template"):
        items = feedback_result["feedback_items"]
        if items:
            return "\n".join(f"- {item}" for item in items)
        if feedback_result["source"] == "structured":
            return ""
        # A template with no Tier bullets still has a Review Summary and
        # Tier sections worth more than the bare status: read them below
        # from the whole text, which the template reader keeps as rationale.
        verdict_content = verdict_content or feedback_result.get("rationale", "")
        structured = None

    if not verdict_content or not verdict_content.strip():
        return f"Verdict: {lld_status}"

    # Path 1: Structured JSON verdict
    if structured:
        parts: list[str] = []
        summary = structured.get("summary", "")
        if summary:
            parts.append(f"**Summary:** {summary}")

        blocking = structured.get("blocking_issues", [])
        if blocking:
            parts.append("## Blocking Issues")
            for issue in blocking:
                severity = issue.get("severity", "HIGH")
                section = issue.get("section", "")
                desc = issue.get("issue", "")
                parts.append(f"- [{severity}] {section}: {desc}")

        suggestions = structured.get("suggestions", [])
        if suggestions:
            parts.append("## Suggestions")
            for s in suggestions:
                parts.append(f"- {s}")

        if parts:
            return "\n".join(parts)
        return f"Verdict: {lld_status}"

    # Path 2: Unstructured markdown verdict — extract actionable sections
    if lld_status == "APPROVED":
        # For APPROVED, only suggestions and open questions matter
        suggestions = _extract_section(verdict_content, "Tier 3")
        if not suggestions:
            suggestions = _extract_section(verdict_content, "SUGGESTIONS")
        oq = _extract_section(verdict_content, "Open Questions Resolved")
        parts = []
        if oq:
            parts.append(f"## Open Questions Resolved\n{oq}")
        if suggestions:
            parts.append(f"## Suggestions\n{suggestions}")
        if parts:
            return "Verdict: APPROVED\n\n" + "\n\n".join(parts)
        return "Verdict: APPROVED. No changes needed."

    # For BLOCKED/REVISE: extract all actionable feedback
    feedback_parts: list[str] = []

    # Summary is useful context
    summary = _extract_section(verdict_content, "Review Summary")
    if summary:
        feedback_parts.append(f"## Review Summary\n{summary}")

    # Tier 1 blocking issues
    tier1 = _extract_section(verdict_content, "Tier 1")
    if tier1:
        feedback_parts.append(f"## Tier 1: BLOCKING Issues\n{tier1}")

    # Tier 2 high priority
    tier2 = _extract_section(verdict_content, "Tier 2")
    if tier2:
        feedback_parts.append(f"## Tier 2: HIGH PRIORITY Issues\n{tier2}")

    # Suggestions
    tier3 = _extract_section(verdict_content, "Tier 3")
    if not tier3:
        tier3 = _extract_section(verdict_content, "SUGGESTIONS")
    if tier3:
        feedback_parts.append(f"## Suggestions\n{tier3}")

    # Questions for orchestrator
    questions = _extract_section(verdict_content, "Questions for Orchestrator")
    if questions:
        feedback_parts.append(f"## Questions for Orchestrator\n{questions}")

    # Open questions resolved
    oq = _extract_section(verdict_content, "Open Questions Resolved")
    if oq:
        feedback_parts.append(f"## Open Questions Resolved\n{oq}")

    if feedback_parts:
        return "\n\n".join(feedback_parts)

    # Fallback: if no sections could be extracted, return the full content
    # (e.g., for non-standard verdict formats from non-Gemini reviewers)
    return verdict_content


def _extract_section(content: str, section_name: str) -> str:
    """Extract content from a named markdown section.

    Issue #506: Shared section extraction for actionable feedback.

    Args:
        content: Full markdown content.
        section_name: Name of the section to extract (without ## prefix).

    Returns:
        Section content (without the heading), or empty string if not found.
    """
    # Match section heading (## or ###) with the section name
    pattern = (
        rf"^##\s*#?\s*{re.escape(section_name)}[^\n]*\n"
        rf"(.*?)"
        rf"(?=^##\s|\Z)"
    )
    match = re.search(pattern, content, re.MULTILINE | re.DOTALL)
    if match:
        return match.group(1).strip()
    return ""


def _check_open_questions_status(
    draft_content: str,
    verdict_content: str,
    feedback_result: dict | None = None,
) -> str:
    """Check whether open questions have been resolved.

    Issue #248: After Gemini review, check if:
    1. Questions were answered (all [x] in verdict's "Open Questions Resolved" section)
    2. Questions marked as HUMAN REQUIRED
    3. Questions remain unanswered

    #2199: when the reviewer's verdict parsed structured, its
    ``open_questions`` field IS the answer — consume it directly. The old
    path re-parsed ``verdict_content``, which the caller re-renders from the
    parsed verdict WITHOUT the open-questions field, so the extraction found
    nothing and every question-bearing draft was ruled UNANSWERED even when
    the reviewer had APPROVED — twelve approved LLDs were discarded that way
    in the boostgauge campaign. The markdown/regex path survives only for
    verdicts that genuinely failed structured parsing.

    Args:
        draft_content: The draft that was reviewed.
        verdict_content: Gemini's verdict (rendered audit text).
        feedback_result: The structured parse of the reviewer's raw response
            (FeedbackResult-shaped dict), when the caller has one.

    Returns:
        One of:
        - "RESOLVED": All open questions answered
        - "HUMAN_REQUIRED": One or more questions need human decision
        - "UNANSWERED": Questions exist but weren't answered
        - "NONE": No open questions in the draft
    """
    # Check if draft has open questions
    draft_has_questions = _draft_has_open_questions(draft_content)
    if not draft_has_questions:
        return "NONE"

    # Check for HUMAN REQUIRED in verdict
    if _verdict_has_human_required(verdict_content):
        return "HUMAN_REQUIRED"

    # #2199: structured verdict first — the parsed object in hand outranks
    # any re-parse of rendered text. An unresolved item listed by the
    # reviewer is a real UNANSWERED; none listed means the reviewer stands
    # behind the draft as reviewed, which is RESOLVED.
    if feedback_result is not None and feedback_result.get("source") == "structured":
        unresolved = [
            q for q in (feedback_result.get("open_questions") or [])
            if isinstance(q, dict) and not q.get("resolved")
        ]
        return "UNANSWERED" if unresolved else "RESOLVED"

    # Check if verdict has "Open Questions Resolved" section with answers
    if _verdict_has_resolved_questions(verdict_content):
        return "RESOLVED"

    # Standard 0028: verdict_content is the pipeline's own rendered text, so
    # this is a document scan, not a parse of model output.
    dq_result = scan_open_questions_section(verdict_content)
    unchecked = [q["text"] for q in dq_result["open_questions"] if not q["resolved"]]
    checked = [q["text"] for q in dq_result["open_questions"] if q["resolved"]]

    if checked and not unchecked:
        return "RESOLVED"

    # Questions exist but weren't answered
    return "UNANSWERED"


def _draft_has_open_questions(content: str) -> bool:
    """Check if draft has unchecked open questions.

    Args:
        content: Draft content.

    Returns:
        True if unchecked open questions exist.
    """
    if not content:
        return False

    # Extract Open Questions section
    pattern = r"(?:^##?#?\s*Open Questions\s*\n)(.*?)(?=^##|\Z)"
    match = re.search(pattern, content, re.MULTILINE | re.DOTALL)

    if not match:
        return False

    open_questions_section = match.group(1)

    # Check for unchecked boxes, filtering out "None" placeholders
    # Drafters write "- [ ] None" to mean "no open questions"
    unchecked_lines = re.findall(
        r"^- \[ \] ?(.*)", open_questions_section, re.MULTILINE
    )
    # #2232: the placeholder test is the shared `is_none_placeholder` rather
    # than a local regex. This detector and finalize's scan disagreed about
    # "- [ ] None" for months and an APPROVED draft died in the gap; one
    # predicate, imported by every caller, is what keeps them aligned. It also
    # widens the vocabulary the local regex missed, notably "n/a".
    real_questions = [q for q in unchecked_lines if not is_none_placeholder(q)]
    return len(real_questions) > 0


def _verdict_has_human_required(verdict_content: str) -> bool:
    """Check if verdict contains HUMAN REQUIRED marker.

    Args:
        verdict_content: The verdict text.

    Returns:
        True if HUMAN REQUIRED is present.
    """
    # Look for HUMAN REQUIRED (case insensitive) in various formats
    patterns = [
        r"HUMAN\s+REQUIRED",
        r"\*\*HUMAN\s+REQUIRED\*\*",
        r"REQUIRES?\s+HUMAN",
        r"NEEDS?\s+HUMAN\s+DECISION",
        r"ESCALATE\s+TO\s+HUMAN",
    ]
    verdict_upper = verdict_content.upper()
    for pattern in patterns:
        if re.search(pattern, verdict_upper):
            return True
    return False


def _verdict_has_resolved_questions(verdict_content: str) -> bool:
    """Check if verdict has resolved open questions.

    Looks for the "Open Questions Resolved" section and checks if
    all items are marked as [x] with RESOLVED.

    Args:
        verdict_content: The verdict text.

    Returns:
        True if questions were resolved.
    """
    # Look for "Open Questions Resolved" section
    pattern = r"(?:##\s*Open Questions Resolved\s*\n)(.*?)(?=^##|\Z)"
    match = re.search(pattern, verdict_content, re.MULTILINE | re.DOTALL)

    if not match:
        # No explicit section - check if "RESOLVED:" appears in verdict
        return "RESOLVED:" in verdict_content.upper()

    resolved_section = match.group(1)

    # Check for resolved markers: [x] followed by ~~question~~ **RESOLVED:
    resolved_count = len(re.findall(r"\[x\].*?RESOLVED:", resolved_section, re.IGNORECASE))

    # Check for any unchecked items still in the section
    unchecked_count = len(re.findall(r"^- \[ \]", resolved_section, re.MULTILINE))

    # If we have resolutions and no unchecked items, questions are resolved
    return resolved_count > 0 and unchecked_count == 0