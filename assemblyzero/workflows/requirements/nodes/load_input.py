"""N0: Load input node for Requirements Workflow.

Issue #101: Unified Requirements Workflow
Issue #169: Add repo provenance to lineage issue files

Handles loading input for both workflow types:
- Issue workflow: Load brief file content
- LLD workflow: Fetch GitHub issue via gh CLI

Creates audit directory and saves initial input to audit trail.
Issue files now include YAML frontmatter with repo provenance.

#3585 (ADR 0236): an issue with no body halts before anything drafts from
it, and the provenance is looked up or the run halts. A failed lookup used to
write "unknown/unknown" into the frontmatter without a word. A mock run is an
offline rehearsal and looks nothing up.
"""

from assemblyzero.utils.shell import run_command
import datetime
import json
import logging
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict

logger = logging.getLogger(__name__)


class RepoNameError(RuntimeError):
    """The target repo's origin remote could not be read (#3585)."""


def _loud(message: str) -> str:
    """One ERROR line on stderr and in the log (ADR 0236 property 1)."""
    logger.error("[N0] %s", message)
    print(f"ERROR [N0] {message}", file=sys.stderr, flush=True)
    return message

from assemblyzero.workflows.requirements.audit import (
    assemble_context,
    create_audit_dir,
    generate_slug,
    get_repo_structure,
    make_run_id,
    next_file_number,
    save_audit_file,
)
from assemblyzero.workflows.requirements.state import RequirementsWorkflowState


# Timeout for gh CLI commands
GH_TIMEOUT_SECONDS = 30

# Retry configuration for gh CLI
GH_MAX_RETRIES = 3
GH_BACKOFF_BASE_SECONDS = 1.0
GH_BACKOFF_MAX_SECONDS = 10.0


def load_input(state: RequirementsWorkflowState) -> Dict[str, Any]:
    """N0: Load input based on workflow type.

    For issue workflow:
    - Loads brief file content
    - Generates slug from filename
    - Creates audit directory
    - Saves brief to audit trail

    For LLD workflow:
    - Fetches issue from GitHub via gh CLI
    - Assembles context from context_files
    - Creates audit directory
    - Saves issue content to audit trail

    Args:
        state: Current workflow state.

    Returns:
        State updates with input content and audit_dir.
    """
    workflow_type = state.get("workflow_type", "lld")

    if workflow_type == "issue":
        return _load_brief(state)
    else:
        return _load_issue(state)


def _load_brief(state: RequirementsWorkflowState) -> Dict[str, Any]:
    """Load brief file for issue workflow.

    Args:
        state: Current workflow state.

    Returns:
        State updates with brief_content, slug, and audit_dir.
    """
    brief_file = state.get("brief_file", "")
    target_repo = Path(state.get("target_repo", ""))

    if not brief_file:
        return {"error_message": "No brief file specified"}

    brief_path = Path(brief_file)
    if not brief_path.is_absolute():
        brief_path = target_repo / brief_path

    if not brief_path.exists():
        return {"error_message": f"Brief file not found: {brief_path}"}

    # Load content
    try:
        brief_content = brief_path.read_text(encoding="utf-8")
    except OSError as e:
        return {"error_message": f"Failed to read brief: {e}"}

    # Generate slug
    slug = generate_slug(str(brief_file))

    # Closes #1467: scope this run's lineage to its own subdirectory so
    # successive workflow runs against the same target don't interleave.
    run_id = state.get("workflow_run_id", "") or make_run_id()

    # Create audit directory
    audit_dir = create_audit_dir(
        workflow_type="issue",
        slug=slug,
        target_repo=target_repo,
        run_id=run_id,
    )

    # Save brief to audit trail
    file_num = next_file_number(audit_dir)
    save_audit_file(audit_dir, file_num, "brief.md", brief_content)

    # Issue #490: Compute repo structure once, cache in state
    repo_structure = get_repo_structure(target_repo) if target_repo else ""

    return {
        "repo_root": str(target_repo),
        "brief_content": brief_content,
        "slug": slug,
        "audit_dir": str(audit_dir),
        "file_counter": file_num,
        "repo_structure": repo_structure,
        "workflow_run_id": run_id,
        "error_message": "",
    }


def _load_issue(state: RequirementsWorkflowState) -> Dict[str, Any]:
    """Load GitHub issue for LLD workflow.

    Args:
        state: Current workflow state.

    Returns:
        State updates with issue content and audit_dir.
    """
    issue_number = state.get("issue_number", 0)
    target_repo = Path(state.get("target_repo", ""))
    context_files = state.get("context_files", [])

    if not issue_number:
        return {"error_message": "No issue number specified"}

    # Check for mock mode
    if state.get("config_mock_mode"):
        return _mock_load_issue(state)

    # Fetch issue via gh CLI with exponential backoff retry
    issue_data = None
    last_error = ""

    for attempt in range(1, GH_MAX_RETRIES + 1):
        try:
            result = run_command(
                ["gh", "issue", "view", str(issue_number), "--json", "title,body"],
                capture_output=True,
                text=True,
                encoding="utf-8",  # Fix for Unicode handling on Windows
                timeout=GH_TIMEOUT_SECONDS,
                cwd=str(target_repo),
            )

            if result.returncode != 0:
                last_error = f"Issue #{issue_number} not found: {result.stderr.strip()}"
                # Non-zero return code is likely a permanent error (issue doesn't exist)
                break

            if not result.stdout:
                last_error = f"Empty response from gh issue view #{issue_number} (attempt {attempt}/{GH_MAX_RETRIES})"
                # Empty response is transient - retry with backoff
                if attempt < GH_MAX_RETRIES:
                    delay = min(
                        GH_BACKOFF_BASE_SECONDS * (2 ** (attempt - 1)),
                        GH_BACKOFF_MAX_SECONDS,
                    )
                    time.sleep(delay)
                    continue
                break

            issue_data = json.loads(result.stdout)
            break  # Success - exit retry loop

        except subprocess.TimeoutExpired:
            last_error = f"Timeout fetching issue #{issue_number} (attempt {attempt}/{GH_MAX_RETRIES})"
            if attempt < GH_MAX_RETRIES:
                delay = min(
                    GH_BACKOFF_BASE_SECONDS * (2 ** (attempt - 1)),
                    GH_BACKOFF_MAX_SECONDS,
                )
                time.sleep(delay)
                continue
            break
        except json.JSONDecodeError as e:
            last_error = f"Failed to parse issue data: {e}"
            # JSON parse error on non-empty response is likely permanent
            break

    if issue_data is None:
        return {"error_message": last_error}

    issue_title = issue_data.get("title", "")
    issue_body = issue_data.get("body") or ""
    # #3585: an empty body went on to drafting, and the drafter designed from
    # the title alone.
    if not issue_body.strip():
        return {"error_message": _loud(
            f"Issue #{issue_number} has no body in {target_repo}, so there are "
            f"no requirements to design from"
        )}

    # Repo provenance for the lineage frontmatter (Issue #169). #3585: a
    # lookup that fails halts before anything is written.
    try:
        repo_name = _get_repo_name(str(target_repo))
    except RepoNameError as e:
        return {"error_message": f"Issue #{issue_number}: {e}"}

    # Assemble context
    context_content = ""
    if context_files:
        context_content = assemble_context(context_files, target_repo)

    # Closes #1467: per-run subdirectory.
    run_id = state.get("workflow_run_id", "") or make_run_id()

    # Create audit directory
    audit_dir = create_audit_dir(
        workflow_type="lld",
        issue_number=issue_number,
        target_repo=target_repo,
        run_id=run_id,
    )

    # Save issue to audit trail with provenance frontmatter (Issue #169)
    issue_content = f"# Issue #{issue_number}: {issue_title}\n\n{issue_body}"
    if context_content:
        issue_content += f"\n\n---\n\n# Context Files\n\n{context_content}"

    # Add YAML frontmatter with repo provenance
    frontmatter = _create_issue_frontmatter(repo_name, issue_number)
    issue_content_with_frontmatter = frontmatter + issue_content

    file_num = next_file_number(audit_dir)
    save_audit_file(audit_dir, file_num, "issue.md", issue_content_with_frontmatter)

    # Issue #490: Compute repo structure once, cache in state
    repo_structure = get_repo_structure(str(target_repo))

    return {
        "repo_root": str(target_repo),
        "issue_title": issue_title,
        "issue_body": issue_body,
        "context_content": context_content,
        "audit_dir": str(audit_dir),
        "file_counter": file_num,
        "repo_structure": repo_structure,
        "workflow_run_id": run_id,
        "error_message": "",
    }


def _mock_load_issue(state: RequirementsWorkflowState) -> Dict[str, Any]:
    """Mock implementation for testing.

    Args:
        state: Current workflow state.

    Returns:
        State updates with mock issue content.
    """
    issue_number = state.get("issue_number", 42)
    target_repo = Path(state.get("target_repo", ""))

    mock_title = f"Mock Issue #{issue_number}"
    mock_body = """## Requirements

This is a mock issue for testing.

## Acceptance Criteria

- [ ] Feature implemented
- [ ] Tests passing
"""

    # Closes #1467: per-run subdirectory.
    run_id = state.get("workflow_run_id", "") or make_run_id()

    # #3510: a mock run's lineage goes under the mock output root, not the
    # checkout's docs/lineage/, where it would sit beside (and be shifted
    # with) a real run's lineage for the same issue number.
    from assemblyzero.workflows.requirements.git_operations import mock_output_root

    audit_dir = create_audit_dir(
        workflow_type="lld",
        issue_number=issue_number,
        target_repo=mock_output_root(target_repo, issue_number),
        run_id=run_id,
    )

    # Save to audit with provenance frontmatter (Issue #169). #3585: a mock
    # run is an offline rehearsal and looks nothing up; its provenance names
    # the rehearsal, and its lineage lives under the mock output root. The
    # lookup it used to make fell back to "unknown/unknown" on any failure.
    repo_name = f"mock/{target_repo.name or 'repo'}"
    frontmatter = _create_issue_frontmatter(repo_name, issue_number)
    issue_content = f"# Issue #{issue_number}: {mock_title}\n\n{mock_body}"

    file_num = next_file_number(audit_dir)
    save_audit_file(
        audit_dir, file_num, "issue.md",
        frontmatter + issue_content
    )

    # Issue #490: Compute repo structure once, cache in state
    repo_structure = get_repo_structure(str(target_repo))

    return {
        "repo_root": str(target_repo),
        "issue_title": mock_title,
        "issue_body": mock_body,
        "context_content": "",
        "audit_dir": str(audit_dir),
        "file_counter": file_num,
        "repo_structure": repo_structure,
        "workflow_run_id": run_id,
        "error_message": "",
    }


def _get_repo_name(target_repo: str) -> str:
    """Extract owner/repo from git remote.

    Args:
        target_repo: Path to the target repository.

    Returns:
        Repository name in format 'owner/repo'.

    Raises:
        RepoNameError: git exits non-zero (with its stderr), cannot be run
            (#3585), or origin is not a parseable GitHub URL (#4262).
    """
    try:
        result = run_command(
            ["git", "-C", target_repo, "remote", "get-url", "origin"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
        )
    except Exception as exc:
        raise RepoNameError(_loud(
            f"cannot read the origin remote of {target_repo} for the lineage "
            f"provenance: {type(exc).__name__}: {exc}"
        )) from exc
    if result.returncode != 0:
        raise RepoNameError(_loud(
            f"cannot read the origin remote of {target_repo} for the lineage "
            f"provenance: git exited {result.returncode}: "
            f"{(result.stderr or '').strip()}"
        ))
    url = result.stdout.strip()
    # Parse: https://github.com/owner/repo.git or git@github.com:owner/repo.git
    # #4262: strip only the exact '.git' suffix (not trailing . / g / i / t
    # characters) and raise on unparseable/non-GitHub origins instead of
    # returning 'unknown/unknown'.
    if "github.com" in url:
        path_part = url.split("github.com", 1)[-1].lstrip("/:")
        path_part = path_part.rstrip("/").removesuffix(".git")
        segments = [seg for seg in path_part.split("/") if seg]
        if len(segments) == 2:
            return f"{segments[0]}/{segments[1]}"
    raise RepoNameError(_loud(
        f"cannot parse GitHub owner/repo from origin remote {url!r} of "
        f"{target_repo} for the lineage provenance"
    ))


def _create_issue_frontmatter(repo_name: str, issue_number: int) -> str:
    """Create YAML frontmatter with repo provenance.

    Args:
        repo_name: Repository name in format 'owner/repo'.
        issue_number: The GitHub issue number.

    Returns:
        YAML frontmatter string including trailing newlines.
    """
    timestamp = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None).isoformat()
    return f"""---
repo: {repo_name}
issue: {issue_number}
url: https://github.com/{repo_name}/issues/{issue_number}
fetched: {timestamp}Z
---

"""
