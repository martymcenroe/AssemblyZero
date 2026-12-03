"""LangGraph state and workflow definition for Scout.

Defines the ScoutState and workflow graph structure with HALT routing.
"""

from __future__ import annotations

import logging
import sys
from typing import Any, NotRequired, TypedDict

from langgraph.graph import END, StateGraph

from assemblyzero.core.alert import alert_operator

logger = logging.getLogger(__name__)


class ExternalRepo(TypedDict):
    """External repository data."""

    name: str  # "owner/repo"
    url: str  # html_url
    stars: int
    description: str
    license_type: str  # e.g., "MIT", "Apache-2.0", "Unknown"
    readme_summary: str  # Summarized content (truncated)
    code_snippets: str  # Relevant code content (truncated) - Optional


class ScoutState(TypedDict):
    """State for Scout workflow."""

    topic: str
    internal_file_path: str | None
    internal_code_content: str | None
    min_stars: int
    max_tokens: int  # Budget limit
    current_token_usage: int  # Running total
    found_repos: list[ExternalRepo]
    repo_limit: int  # Hard limit on number of repos to analyze (default 3)
    gap_analysis: str | None
    final_brief: str
    errors: list[str]
    halt_reason: NotRequired[str | None]
    offline_mode: bool  # Flag for dev/testing
    confirmed: bool  # User confirmed data privacy


def create_initial_state(
    topic: str,
    internal_file_path: str | None = None,
    min_stars: int = 100,
    max_tokens: int = 30000,
    repo_limit: int = 3,
    offline_mode: bool = False,
    confirmed: bool = False,
) -> ScoutState:
    """Create initial Scout workflow state.

    Args:
        topic: Search topic.
        internal_file_path: Optional internal file to compare against.
        min_stars: Minimum stars for repo search.
        max_tokens: Maximum token budget.
        repo_limit: Maximum repos to analyze.
        offline_mode: Use fixtures instead of API.
        confirmed: User confirmed data privacy.

    Returns:
        Initial ScoutState.
    """
    return ScoutState(
        topic=topic,
        internal_file_path=internal_file_path,
        internal_code_content=None,
        min_stars=min_stars,
        max_tokens=max_tokens,
        current_token_usage=0,
        found_repos=[],
        repo_limit=repo_limit,
        gap_analysis=None,
        final_brief="",
        errors=[],
        halt_reason=None,
        offline_mode=offline_mode,
        confirmed=confirmed,
    )


def route_after_node(next_node: str):
    """Return a conditional edge router that sends any error to HALT."""

    def _router(state: ScoutState) -> str:
        if state.get("halt_reason") or state.get("errors"):
            return "HALT"
        return next_node

    return _router


def scout_halt_node(state: ScoutState) -> dict[str, Any]:
    """Terminal HALT node for Scout workflow — logs ERROR and alerts operator."""
    halt_reason = (state.get("halt_reason") or "").strip()
    errors = list(state.get("errors") or [])
    if not halt_reason:
        halt_reason = (
            "; ".join(str(err) for err in errors)
            if errors
            else "Scout workflow halted without an explicit halt_reason"
        )
    if halt_reason not in errors:
        errors.append(halt_reason)

    topic = state.get("topic") or "(unspecified)"
    logger.error("Scout workflow HALT (topic=%r): %s", topic, halt_reason)
    print(
        f"ERROR: Scout workflow HALT (topic={topic!r}): {halt_reason}",
        file=sys.stderr,
    )
    alert_operator(
        what=f"scout workflow halted for topic {topic!r}",
        where="assemblyzero.workflows.scout.graph:HALT",
        cause=halt_reason,
        consequence="scout workflow stopped before generating an Innovation Brief",
    )
    return {
        "halt_reason": halt_reason,
        "errors": errors,
    }


def build_scout_graph():
    """Build and compile the Scout LangGraph with conditional HALT routing."""
    from assemblyzero.workflows.scout.nodes import (
        confirmation_node,
        explorer_node,
        extractor_node,
        gap_analyst_node,
        scribe_node,
    )

    workflow = StateGraph(ScoutState)
    workflow.add_node("confirmation", confirmation_node)
    workflow.add_node("explorer", explorer_node)
    workflow.add_node("extractor", extractor_node)
    workflow.add_node("gap_analyst", gap_analyst_node)
    workflow.add_node("scribe", scribe_node)
    workflow.add_node("HALT", scout_halt_node)

    workflow.set_entry_point("confirmation")
    workflow.add_conditional_edges(
        "confirmation",
        route_after_node("explorer"),
        {"explorer": "explorer", "HALT": "HALT"},
    )
    workflow.add_conditional_edges(
        "explorer",
        route_after_node("extractor"),
        {"extractor": "extractor", "HALT": "HALT"},
    )
    workflow.add_conditional_edges(
        "extractor",
        route_after_node("gap_analyst"),
        {"gap_analyst": "gap_analyst", "HALT": "HALT"},
    )
    workflow.add_conditional_edges(
        "gap_analyst",
        route_after_node("scribe"),
        {"scribe": "scribe", "HALT": "HALT"},
    )
    workflow.add_conditional_edges(
        "scribe",
        route_after_node(END),
        {END: END, "HALT": "HALT"},
    )
    workflow.add_edge("HALT", END)

    return workflow.compile()

