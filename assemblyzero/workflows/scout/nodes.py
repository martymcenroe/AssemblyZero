"""Node implementations for Scout workflow.

Implements Explorer, Extractor, Analyst, and Scribe nodes.
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
from pathlib import Path
from typing import Any

from github import Github, GithubException

from assemblyzero.core.alert import alert_operator
from assemblyzero.utils.shell import run_command
from assemblyzero.workflows.scout.budget import check_and_update_budget
from assemblyzero.workflows.scout.graph import ExternalRepo, ScoutState
from assemblyzero.workflows.scout.security import sanitize_external_content

logger = logging.getLogger(__name__)


def _node_error(
    state: ScoutState,
    msg: str,
    *,
    where: str,
    what: str,
    consequence: str = "scout workflow routed to HALT",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Log ERROR, alert operator, and build a HALT-routable node error update."""
    logger.error("%s", msg)
    print(f"ERROR: {msg}", file=sys.stderr)
    alert_operator(
        what=what,
        where=where,
        cause=msg,
        consequence=consequence,
    )
    errors = list(state.get("errors") or [])
    errors.append(msg)
    update: dict[str, Any] = {
        "halt_reason": msg,
        "errors": errors,
    }
    if extra:
        update.update(extra)
    return update


def _get_github_client() -> Github:
    """Get authenticated GitHub client using gh CLI token.

    Returns:
        Authenticated Github client.

    Raises:
        RuntimeError: If ``gh auth token`` exits non-zero or returns an empty token.
        subprocess.TimeoutExpired: If ``gh auth token`` times out.
        FileNotFoundError: If ``gh`` is not installed.
    """
    try:
        result = run_command(
            ["gh", "auth", "token"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError) as exc:
        logger.exception("Failed to run 'gh auth token'")
        print(
            f"ERROR: Failed to run 'gh auth token': {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        raise

    if result.returncode != 0:
        stderr = (result.stderr or "").strip()
        msg = f"gh auth token failed (rc={result.returncode}): {stderr or 'no stderr'}"
        logger.error("%s", msg)
        print(f"ERROR: {msg}", file=sys.stderr)
        raise RuntimeError(msg)

    token = (result.stdout or "").strip()
    if not token:
        msg = "gh auth token returned empty token"
        logger.error("%s", msg)
        print(f"ERROR: {msg}", file=sys.stderr)
        raise RuntimeError(msg)

    return Github(token)


def load_fixture(filename: str) -> Any:
    """Load fixture data for offline mode.

    Args:
        filename: Fixture filename.

    Returns:
        Parsed fixture data.

    Raises:
        FileNotFoundError: If the fixture file does not exist.
    """
    fixture_dir = Path(__file__).parent.parent.parent.parent / "tests" / "fixtures" / "scout"
    fixture_path = fixture_dir / filename

    if not fixture_path.exists():
        raise FileNotFoundError(
            f"Fixture '{filename}' not found at {fixture_path}. "
            f"Mock/offline mode requires fixture files to exist."
        )

    with open(fixture_path, encoding="utf-8") as f:
        return json.load(f)


def explorer_node(state: ScoutState) -> dict[str, Any]:
    """Search for repositories and apply hard limit.

    CRITICAL: Bounds results immediately after search to prevent
    downstream nodes from processing unbounded lists.

    Args:
        state: Current workflow state.

    Returns:
        State updates with found_repos or error_message routed to HALT.
    """
    topic = (state.get("topic") or "").strip()
    if not topic:
        msg = "Scout explorer_node requires a non-empty topic"
        return _node_error(
            state,
            msg,
            where="assemblyzero.workflows.scout.nodes:explorer_node",
            what="validate scout search topic",
        )

    min_stars = state.get("min_stars", 100)
    offline_mode = state.get("offline_mode", False)
    repo_limit = state.get("repo_limit", 3)

    repos: list[ExternalRepo] = []

    if offline_mode:
        # Load fixture data
        raw_repos = load_fixture("github_search_response.json")
        for repo in raw_repos:
            repos.append(
                ExternalRepo(
                    name=repo.get("full_name", ""),
                    url=repo.get("html_url", ""),
                    stars=repo.get("stargazers_count", 0),
                    description=repo.get("description", ""),
                    license_type="Unknown",
                    readme_summary="",
                    code_snippets="",
                )
            )
    else:
        # Real GitHub API search
        try:
            g = _get_github_client()
            query = f"{topic} stars:>={min_stars}"
            search_results = g.search_repositories(query, sort="stars", order="desc")

            # Limit iteration to avoid exhausting API calls
            for count, repo in enumerate(search_results):
                if count >= repo_limit * 2:  # Get extra to filter
                    break
                repos.append(
                    ExternalRepo(
                        name=repo.full_name,
                        url=repo.html_url,
                        stars=repo.stargazers_count,
                        description=repo.description or "",
                        license_type=repo.license.name if repo.license else "Unknown",
                        readme_summary="",
                        code_snippets="",
                    )
                )
        except GithubException as exc:
            msg = f"GitHub repository search failed for topic {topic!r}: {type(exc).__name__}: {exc}"
            return _node_error(
                state,
                msg,
                where="assemblyzero.workflows.scout.nodes:explorer_node",
                what=f"search GitHub repositories for topic {topic!r}",
            )

    # CRITICAL: Bound the results immediately
    # Sort by stars descending and take top N
    sorted_repos = sorted(repos, key=lambda x: x["stars"], reverse=True)
    top_repos = sorted_repos[:repo_limit]

    return {"found_repos": top_repos}


def extractor_node(state: ScoutState) -> dict[str, Any]:
    """Extract content from repositories with budget awareness.

    Args:
        state: Current workflow state.

    Returns:
        State updates with enriched repos and token usage, or error_message
        routed to HALT on fetch failure or budget exhaustion.
    """
    found_repos = state.get("found_repos", [])
    current_usage = state.get("current_token_usage", 0)
    max_tokens = state.get("max_tokens", 30000)
    offline_mode = state.get("offline_mode", False)

    updated_repos: list[ExternalRepo] = []

    for repo in found_repos:
        # Pre-fetch budget check
        if current_usage >= max_tokens:
            msg = (
                f"Token budget exhausted before fetching {repo['name']} "
                f"({current_usage}/{max_tokens} tokens used)"
            )
            return _node_error(
                state,
                msg,
                where="assemblyzero.workflows.scout.nodes:extractor_node",
                what=f"extract repository content for {repo['name']}",
                extra={
                    "found_repos": updated_repos,
                    "current_token_usage": current_usage,
                },
            )

        # Fetch content
        if offline_mode:
            content = load_fixture("github_content_response.json")
            readme = content.get("readme", "") if isinstance(content, dict) else ""
            license_type = (
                content.get("license", "Unknown") if isinstance(content, dict) else "Unknown"
            )
        else:
            # Real GitHub API content fetch
            try:
                g = _get_github_client()
                gh_repo = g.get_repo(repo["name"])
            except Exception as exc:
                msg = (
                    f"Failed to fetch repository metadata for {repo['name']}: "
                    f"{type(exc).__name__}: {exc}"
                )
                logger.exception("Failed to fetch repository %s", repo["name"])
                print(f"ERROR: {msg}", file=sys.stderr)
                alert_operator(
                    what=f"fetch GitHub repository {repo['name']}",
                    where="assemblyzero.workflows.scout.nodes:extractor_node",
                    cause=msg,
                    consequence="scout extraction halted without partial repository metadata",
                )
                errors = list(state.get("errors") or [])
                errors.append(msg)
                return {
                    "found_repos": updated_repos,
                    "current_token_usage": current_usage,
                    "halt_reason": msg,
                    "errors": errors,
                }

            try:
                readme_content = gh_repo.get_readme()
                readme = readme_content.decoded_content.decode("utf-8", errors="replace")
            except Exception as exc:
                msg = (
                    f"Failed to fetch README for {repo['name']}: "
                    f"{type(exc).__name__}: {exc}"
                )
                logger.exception("Failed to fetch README for %s", repo["name"])
                print(f"ERROR: {msg}", file=sys.stderr)
                alert_operator(
                    what=f"fetch README for GitHub repository {repo['name']}",
                    where="assemblyzero.workflows.scout.nodes:extractor_node",
                    cause=msg,
                    consequence="scout extraction halted without empty README substitute",
                )
                errors = list(state.get("errors") or [])
                errors.append(msg)
                return {
                    "found_repos": updated_repos,
                    "current_token_usage": current_usage,
                    "halt_reason": msg,
                    "errors": errors,
                }

            license_type = gh_repo.license.name if gh_repo.license else "Unknown"

        # Sanitize content
        clean_readme = sanitize_external_content(readme)

        # Update budget with safety buffer
        new_usage, ok = check_and_update_budget(current_usage, clean_readme, max_tokens)

        if ok:
            repo_copy = dict(repo)
            repo_copy["readme_summary"] = clean_readme
            repo_copy["license_type"] = license_type
            updated_repos.append(ExternalRepo(**repo_copy))
            current_usage = new_usage
        else:
            msg = (
                f"Token budget exceeded while extracting {repo['name']} "
                f"(needed {new_usage} > limit {max_tokens})"
            )
            return _node_error(
                state,
                msg,
                where="assemblyzero.workflows.scout.nodes:extractor_node",
                what=f"check token budget for {repo['name']}",
                extra={
                    "found_repos": updated_repos,
                    "current_token_usage": current_usage,
                },
            )

    return {
        "found_repos": updated_repos,
        "current_token_usage": current_usage,
    }


def gap_analyst_node(state: ScoutState) -> dict[str, Any]:
    """Analyze gaps between internal and external code.

    Args:
        state: Current workflow state.

    Returns:
        State updates with gap analysis or error_message routed to HALT.
    """
    internal_file_path = state.get("internal_file_path")
    internal_code = state.get("internal_code_content") or ""
    found_repos = state.get("found_repos", [])
    offline_mode = state.get("offline_mode", False)
    topic = state.get("topic", "")

    if internal_file_path and not internal_code:
        try:
            loaded = Path(internal_file_path).read_text(encoding="utf-8")
        except OSError as exc:
            msg = (
                f"Failed to load internal comparison file {internal_file_path!r}: "
                f"{type(exc).__name__}: {exc}"
            )
            logger.exception("Failed to read internal_file_path %s", internal_file_path)
            print(f"ERROR: {msg}", file=sys.stderr)
            alert_operator(
                what=f"read internal comparison file {internal_file_path}",
                where="assemblyzero.workflows.scout.nodes:gap_analyst_node",
                cause=msg,
                consequence="scout gap analysis halted rather than skipping internal comparison",
            )
            errors = list(state.get("errors") or [])
            errors.append(msg)
            return {"halt_reason": msg, "errors": errors}
        if not loaded.strip():
            msg = (
                f"Internal comparison file {internal_file_path!r} is empty; "
                "cannot perform gap analysis"
            )
            return _node_error(
                state,
                msg,
                where="assemblyzero.workflows.scout.nodes:gap_analyst_node",
                what=f"validate internal comparison file {internal_file_path}",
            )
        internal_code = loaded

    if offline_mode:
        # Return mock analysis for offline mode
        analysis = "## Gap Analysis (Offline Mode)\n\n"
        analysis += "This is a mock analysis generated in offline mode.\n"
        analysis += f"Analyzed {len(found_repos)} repositories.\n"
        return {"gap_analysis": analysis}

    # Build context from repos
    external_context = ""
    for repo in found_repos:
        external_context += f"\n### {repo['name']} ({repo['stars']} stars)\n"
        external_context += f"License: {repo['license_type']}\n"
        external_context += f"Description: {repo['description']}\n"
        if repo.get("readme_summary"):
            # Truncate to avoid context overflow
            readme = repo["readme_summary"][:3000]
            external_context += f"\nREADME:\n{readme}\n"

    # Build prompt
    prompt = f"""Analyze the following repositories related to "{topic}" and provide:

1. **Key Patterns**: What common patterns do these top repositories use?
2. **Best Practices**: What best practices can be learned?
3. **Innovations**: What innovative approaches are being used?
4. **Recommendations**: What should we consider adopting?

## External Repositories:
{external_context}
"""

    if internal_code:
        prompt += f"""
## Our Internal Implementation:
```
{internal_code[:2000]}
```

Please also identify GAPS between our implementation and the external best practices.
"""

    # #3563: the run profile's `scout.analyze` seat, through get_provider. A
    # bare GeminiClient() took REVIEWER_MODEL as its model, which was a Claude
    # id until #3552 and was never this seat's to choose.
    try:
        from assemblyzero.core.llm_provider import get_provider
        from assemblyzero.core.seats import resolve

        seat = resolve(state, "scout.analyze")
        client = get_provider(seat.spec, effort=seat.effort)
        system_instruction = (
            "You are a technical analyst reviewing open source repositories to "
            "identify best practices and innovation opportunities."
        )
        result = client.invoke(system_instruction, prompt)

        if not result.success:
            raise RuntimeError(result.error_message or "Unknown LLM error")
        analysis = (result.response or "").strip()
        if not analysis:
            raise RuntimeError("Scout gap analysis LLM returned an empty response")
    except Exception as exc:
        msg = f"Scout gap analysis failed for topic {topic!r}: {type(exc).__name__}: {exc}"
        logger.exception("Scout gap analysis LLM call failed for topic %r", topic)
        print(f"ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what=f"run scout gap analysis for topic {topic!r}",
            where="assemblyzero.workflows.scout.nodes:gap_analyst_node",
            cause=msg,
            consequence="scout workflow routed to HALT without fake analysis text",
        )
        errors = list(state.get("errors") or [])
        errors.append(msg)
        return {
            "halt_reason": msg,
            "errors": errors,
        }

    return {"gap_analysis": analysis}


def scribe_node(state: ScoutState) -> dict[str, Any]:
    """Generate the final Innovation Brief.

    Args:
        state: Current workflow state.

    Returns:
        State updates with final brief or error_message routed to HALT.
    """
    topic = state.get("topic", "")
    gap_analysis = (state.get("gap_analysis") or "").strip()
    found_repos = state.get("found_repos", [])

    if not gap_analysis:
        msg = f"Scout scribe_node cannot generate brief for topic {topic!r}: gap_analysis is empty"
        return _node_error(
            state,
            msg,
            where="assemblyzero.workflows.scout.nodes:scribe_node",
            what=f"generate Innovation Brief for topic {topic!r}",
        )

    brief = f"# Innovation Brief: {topic}\n\n"
    brief += "## Executive Summary\n\n"
    brief += f"Analyzed {len(found_repos)} top repositories.\n\n"

    brief += "## Repositories Analyzed\n\n"
    for repo in found_repos:
        brief += f"- [{repo['name']}]({repo['url']}) "
        brief += f"(* {repo['stars']}, License: {repo['license_type']})\n"

    brief += "\n## Gap Analysis\n\n"
    brief += gap_analysis

    return {"final_brief": brief}


def confirmation_node(state: ScoutState) -> dict[str, Any]:
    """Check for data privacy confirmation.

    Args:
        state: Current workflow state.

    Returns:
        State updates or error_message routed to HALT if not confirmed.
    """
    confirmed = state.get("confirmed", False)
    internal_file = state.get("internal_file_path")

    if internal_file and not confirmed:
        msg = "Data privacy confirmation required. Use --yes to confirm."
        return _node_error(
            state,
            msg,
            where="assemblyzero.workflows.scout.nodes:confirmation_node",
            what=f"confirm data privacy before sending {internal_file}",
        )

    return {}

