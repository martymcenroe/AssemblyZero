"""Unified state definition for Requirements Workflow.

Issue #101: Unified Requirements Workflow
Issue #248: Added open_questions_status field
Issue #334: Added is_directory flag to FileChange TypedDict

This TypedDict merges IssueWorkflowState and LLDWorkflowState to support
both workflow types through a single graph. Fields are organized by:
- Configuration (type, paths, modes)
- Input (workflow-type specific)
- Workflow tracking (common)
- Current artifacts (common)
- Routing (common)
- Output (workflow-type specific)
- Error handling (common)
"""

from enum import Enum
from typing import Literal, TypedDict
from assemblyzero.core.seats import default_spec


class WorkflowType(str, Enum):
    """Type of requirements workflow."""

    ISSUE = "issue"
    LLD = "lld"


class HumanDecision(str, Enum):
    """User choices at human gate nodes.

    Draft gate (after generation):
    - SEND: Send to Gemini review
    - REVISE: Return to drafter with feedback
    - MANUAL: Exit for manual handling

    Verdict gate (after review):
    - APPROVE: Accept verdict and finalize
    - REVISE: Return to drafter with feedback
    - WRITE_FEEDBACK: Re-read verdict + prompt for comments
    - MANUAL: Exit for manual handling
    """

    SEND = "S"
    APPROVE = "A"
    REVISE = "R"
    WRITE_FEEDBACK = "W"
    MANUAL = "M"


class SlugCollisionChoice(str, Enum):
    """User choices when slug collision detected (Issue workflow)."""

    RESUME = "R"
    NEW_NAME = "N"
    CLEAN = "C"
    ABORT = "A"


class FileChange(TypedDict, total=False):
    """A file change entry from LLD Section 2.1.

    Issue #334: Added is_directory flag for directory entries.

    Attributes:
        path: File or directory path.
        change_type: Normalized change type ("add", "modify", "delete").
        description: Brief description of the change.
        is_directory: True if path represents a directory (e.g., from "Add (Directory)").
    """

    path: str
    change_type: str
    description: str
    is_directory: bool


class RequirementsWorkflowState(TypedDict, total=False):
    """Unified state for both Issue and LLD requirements workflows.

    CRITICAL PATH RULES (from LLD #101):
    - assemblyzero_root: ALWAYS set, NEVER empty. Where templates live.
    - target_repo: ALWAYS set, NEVER empty. Where outputs go.
    - Never use "" (empty string) for paths - it's falsy and causes auto-detection bugs.

    Attributes:
        # Configuration
        workflow_type: Either "issue" or "lld".
        assemblyzero_root: Path to AssemblyZero installation (for templates/prompts).
        target_repo: Path to target repository (for outputs/context).
        config_drafter: LLM provider spec for drafter.
        config_reviewer: LLM provider spec for reviewer.
        config_gates_draft: Whether draft gate is enabled.
        config_gates_verdict: Whether verdict gate is enabled.
        config_auto_mode: If True, skip VS Code and auto-progress.
        config_mock_mode: If True, use mock providers.

        # Input - Issue workflow
        brief_file: Path to user's ideation notes file.
        brief_content: Loaded brief text content.
        slug: Derived from brief filename, used for audit directory.
        source_idea: Path to original idea in ideas/active/ (for cleanup).

        # Input - LLD workflow
        issue_number: GitHub issue number to create LLD for.
        issue_title: Issue title from GitHub.
        issue_body: Issue body content from GitHub.
        context_files: Paths to additional context files.
        context_content: Assembled context from context_files.

        # Workflow tracking (common)
        audit_dir: Path to docs/lineage/active/{slug|issue#-lld}/.
        file_counter: Sequential number for audit files (001, 002, ...).
        iteration_count: Total loop iterations (displayed to user).
        draft_count: Number of drafts generated.
        verdict_count: Number of Gemini verdicts received.
        max_iterations: Maximum allowed iterations.

        # Current artifacts (common)
        current_draft_path: Path to latest draft file.
        current_draft: Latest draft content.
        current_verdict_path: Path to latest verdict file.
        current_verdict: Latest Gemini verdict content.
        verdict_history: List of all verdicts (cumulative, sent to drafter).
        user_feedback: Feedback when user selects Revise.

        # Open questions tracking (Issue #248)
        open_questions_status: Status of open questions after review.
            - "NONE": No open questions in draft
            - "RESOLVED": All questions answered by Gemini
            - "HUMAN_REQUIRED": Questions need human decision
            - "UNANSWERED": Questions exist but weren't answered

        # Routing (common)
        next_node: Routing decision from human nodes.

        # Output - Issue workflow
        issue_url: GitHub URL of the created issue.
        filed_issue_number: Issue number assigned by GitHub.

        # Output - LLD workflow
        final_lld_path: Path to approved LLD in docs/lld/active/.
        lld_status: Current LLD status (PENDING, APPROVED, BLOCKED).

        # Error handling (common)
        error_message: Last error message if any.
        requirements_unverified: Why N0c reached no verdict, when it reached
            none (#2474). Set only on the halt path, so its presence — not its
            value — is what routing keys on. Distinct from error_message
            because "the requirements contradict each other" and "I could not
            check the requirements" need opposite operator responses.

        # Git commit tracking (Issue #162)
        created_files: List of files created by workflow for commit.
        commit_sha: SHA of commit if successfully pushed.
        commit_error: Error message if commit/push failed.

        # Lineage tracking (Issue #334)
        lineage_path: Path to lineage folder for audit trail.
        draft_number: Current draft iteration number.
    """

    # Configuration
    workflow_type: Literal["issue", "lld"]
    assemblyzero_root: str  # ALWAYS set, NEVER empty
    target_repo: str  # ALWAYS set, NEVER empty
    repo_root: str  # #4268: mirrors target_repo for narration and telemetry emit()
    # Attempt-branch model (#1754): the integration branch the target repo
    # was standing on at invocation. LLD PRs target this branch, never a
    # hardcoded main. Empty string → consumer detects from target_repo.
    base_branch: str
    config_drafter: str
    config_reviewer: str
    config_effort: str  # Issue #773: Effort level for Claude reviewer
    model_profile: dict  # #3563: the run's model profile snapshot (core/seats.py)
    config_retry_policy: str  # Issue #1071: "default" | "aggressive" | "none"
    config_gates_draft: bool
    config_gates_verdict: bool
    config_auto_mode: bool
    config_mock_mode: bool
    #: #2573: how many independent initial drafts to generate and score by
    #: the mechanical gates. 1 is the serial path and the default.
    config_draft_candidates: int

    # Input - Issue workflow
    brief_file: str
    brief_content: str
    slug: str
    source_idea: str

    # Input - LLD workflow
    issue_number: int
    issue_title: str
    issue_body: str
    context_files: list[str]
    context_content: str

    # #1443: Revise-with-context — populated by orchestrator on retry so the
    # drafter can iterate on the prior attempt instead of starting fresh.
    # Empty on first attempt; non-empty when the orchestrator's stage runner
    # captures a prior failed sub_result and passes it into the next invoke.
    previous_draft_path: str
    previous_verdict_text: str

    # Workflow tracking
    audit_dir: str
    file_counter: int
    iteration_count: int
    draft_count: int
    verdict_count: int
    max_iterations: int
    # Closes #1467: per-run subdirectory ID for the audit_dir; load_input
    # generates one if absent so that successive workflow runs against the
    # same target don't interleave their lineage files.
    workflow_run_id: str

    # Current artifacts
    current_draft_path: str
    current_draft: str
    current_verdict_path: str
    current_verdict: str
    verdict_history: list[str]
    user_feedback: str

    # Open questions tracking (Issue #248)
    open_questions_status: Literal["NONE", "RESOLVED", "HUMAN_REQUIRED", "UNANSWERED"]

    # Routing
    next_node: str

    # Output - Issue workflow
    issue_url: str
    filed_issue_number: int

    # Output - LLD workflow
    final_lld_path: str
    # #1778: MUST be declared or LangGraph strips it from the graph result
    # and the orchestrator's cleanup stage never learns the LLD PR exists
    # (silently skipping the merge). Set by finalize's worktree+PR path.
    final_lld_pr_url: str
    lld_status: Literal["PENDING", "APPROVED", "BLOCKED"]

    # Error handling
    error_message: str

    # #2474: N0c could not reach a verdict, so the run halts rather than draft
    # against unverified requirements. Carries the reason; routing keys on
    # presence.
    requirements_unverified: str
    # #4485: whether the storm detector reported a capacity storm during the
    # gate's attempts. The recovery text names a storm only when it did.
    requirements_storm_seen: bool

    # Mechanical validation (Issue #277)
    validation_errors: list[str]
    validation_warnings: list[str]

    # Finalize repair loop (#2233). A blocked finalize hands the approved
    # draft back to the revision node instead of failing the stage, so these
    # two carry the request across the N5 -> N1 edge: the flag is what the
    # router reads, and the count is what stops the loop.
    finalize_repair_pending: bool
    finalize_repair_count: int

    # Test plan validation (Issue #166)
    test_plan_validation_result: dict | None
    test_plan_validation_attempts: int

    # Git commit tracking (Issue #162)
    created_files: list[str]
    commit_sha: str
    commit_error: str

    # Lineage tracking (Issue #334)
    lineage_path: str
    draft_number: int

    # Codebase context (Issue #401)
    codebase_context: dict

    # Tiphys: real interface surface for the drafter (Issue #1688)
    interface_map: dict

    # #4537: concept -> where the target builds it at runtime (N0b), read by
    # the drafter, mechanical validation and the reviewer
    runtime_homes: dict

    # Issue #476: API cost budget
    cost_budget_usd: float

    # Issue #486: Halt-and-Plan
    previous_review_feedback: str  # For two-strike stagnation detection
    recovery_plan_path: str
    state_snapshot_path: str

    # Issue #490: Cached repo structure (computed once, reused across iterations)
    repo_structure: str

    # Issue #491: Previous draft for diff-aware review
    previous_draft: str

    # Issue #511: Per-node LLM cost tracking
    node_costs: dict[str, float]  # node_name -> cumulative cost_usd
    node_tokens: dict[str, dict[str, int]]  # node_name -> {"input": N, "output": N}


def create_initial_state(
    workflow_type: Literal["issue", "lld"],
    assemblyzero_root: str,
    target_repo: str,
    base_branch: str = "",
    drafter: str | None = None,
    reviewer: str | None = None,
    gates_draft: bool = True,
    gates_verdict: bool = True,
    auto_mode: bool = False,
    mock_mode: bool = False,
    # #2573: 1 is the serial path exactly. Best-of-N is opt-in until
    # live-roll data says otherwise.
    draft_candidates: int = 1,
    max_iterations: int = 3,
    effort: str = "max",
    # Issue #1071: retry policy for transient LLM failures.
    retry_policy: str = "default",
    # Issue-specific
    brief_file: str = "",
    source_idea: str = "",
    # LLD-specific
    issue_number: int = 0,
    context_files: list[str] | None = None,
    # Lineage tracking (Issue #334)
    lineage_path: str = "",
) -> RequirementsWorkflowState:
    """Create initial state for requirements workflow.

    Args:
        workflow_type: Either "issue" or "lld".
        assemblyzero_root: Path to AssemblyZero installation.
        target_repo: Path to target repository.
        base_branch: Integration branch the target repo is standing on
            (#1754 attempt-branch model). Empty → consumer detects at use.
        drafter: LLM provider spec for drafter.
        reviewer: LLM provider spec for reviewer.
        gates_draft: Whether draft gate is enabled.
        gates_verdict: Whether verdict gate is enabled.
        auto_mode: Skip VS Code, auto-progress.
        mock_mode: Use mock providers.
        max_iterations: Maximum revision cycles.
        brief_file: Path to brief (issue workflow).
        source_idea: Path to source idea (issue workflow).
        issue_number: GitHub issue number (LLD workflow).
        context_files: Context file paths (LLD workflow).
        lineage_path: Path to lineage folder for audit trail (Issue #334).

    Returns:
        Initialized RequirementsWorkflowState.

    Raises:
        ValueError: If assemblyzero_root or target_repo is empty.
    """
    # CRITICAL: Never allow empty paths
    if not assemblyzero_root or not assemblyzero_root.strip():
        raise ValueError("assemblyzero_root must be set and non-empty")
    if not target_repo or not target_repo.strip():
        raise ValueError("target_repo must be set and non-empty")

    state: RequirementsWorkflowState = {
        # Configuration
        "workflow_type": workflow_type,
        "assemblyzero_root": assemblyzero_root,
        "target_repo": target_repo,
        "repo_root": target_repo,
        "base_branch": base_branch,
        "config_drafter": drafter or default_spec("requirements.draft"),
        "config_reviewer": reviewer or default_spec("requirements.review"),
        "config_effort": effort,
        "config_retry_policy": retry_policy,
        "config_gates_draft": gates_draft,
        "config_gates_verdict": gates_verdict,
        "config_auto_mode": auto_mode,
        "config_mock_mode": mock_mode,
        "config_draft_candidates": draft_candidates,
        # Workflow tracking
        "audit_dir": "",
        "file_counter": 0,
        "iteration_count": 0,
        "draft_count": 0,
        "verdict_count": 0,
        "max_iterations": max_iterations,
        # Current artifacts
        "current_draft_path": "",
        "current_draft": "",
        "current_verdict_path": "",
        "current_verdict": "",
        "verdict_history": [],
        "user_feedback": "",
        # Open questions tracking (Issue #248)
        "open_questions_status": "NONE",
        # Routing
        "next_node": "",
        # Error handling
        "error_message": "",
        # Mechanical validation (Issue #277)
        "validation_errors": [],
        "validation_warnings": [],
        # Finalize repair loop (#2233)
        "finalize_repair_pending": False,
        "finalize_repair_count": 0,
        # Test plan validation (Issue #166)
        "test_plan_validation_result": None,
        "test_plan_validation_attempts": 0,
        # Git commit tracking (Issue #162)
        "created_files": [],
        "commit_sha": "",
        "commit_error": "",
        # Lineage tracking (Issue #334)
        "lineage_path": lineage_path,
        "draft_number": 1,
        # Codebase context (Issue #401)
        "codebase_context": {},
        # Tiphys: real interface surface (Issue #1688)
        "interface_map": {},
        # #4537: where the issue's runtime concepts are built
        "runtime_homes": {},
        # Issue #476: API cost budget
        "cost_budget_usd": 0.0,
        # Issue #486: Halt-and-Plan
        "previous_review_feedback": "",
        "recovery_plan_path": "",
        "state_snapshot_path": "",
        # Issue #511: Per-node LLM cost tracking
        "node_costs": {},
        "node_tokens": {},
    }

    # Add workflow-type specific fields
    if workflow_type == "issue":
        state.update(
            {
                "brief_file": brief_file,
                "brief_content": "",
                "slug": "",
                "source_idea": source_idea,
                "issue_url": "",
                "filed_issue_number": 0,
            }
        )
    else:  # lld
        state.update(
            {
                "issue_number": issue_number,
                "issue_title": "",
                "issue_body": "",
                "context_files": context_files or [],
                "context_content": "",
                "final_lld_path": "",
                "final_lld_pr_url": "",
                "lld_status": "PENDING",
            }
        )

    return state


def lineage_dir(state: dict) -> str:
    """The run's lineage folder: ``lineage_path`` if given, else ``audit_dir`` (#2992).

    ``load_input`` sets ``audit_dir`` on every real run and nothing sets
    ``lineage_path``, so a reader of ``lineage_path`` alone never wrote its
    audit record. "" means the state names no folder.
    """
    return state.get("lineage_path") or state.get("audit_dir") or ""


def lineage_draft_number(state: dict) -> int:
    """The draft an audit record belongs to (#2992).

    ``draft_count`` is the counter ``generate_draft`` keeps; ``draft_number``
    is set to 1 by ``create_initial_state`` and never moved, so it is only
    the fallback.
    """
    return state.get("draft_count") or state.get("draft_number") or 1


def validate_state(state: RequirementsWorkflowState) -> list[str]:
    """Validate workflow state and return list of errors.

    Args:
        state: State to validate.

    Returns:
        List of error messages. Empty if valid.
    """
    errors = []

    # Check required paths are set
    if not state.get("assemblyzero_root"):
        errors.append("assemblyzero_root must be set")
    if not state.get("target_repo"):
        errors.append("target_repo must be set")

    # Check workflow type is valid
    workflow_type = state.get("workflow_type")
    if workflow_type not in ("issue", "lld"):
        errors.append(f"Invalid workflow_type: {workflow_type}")

    # Type-specific validation
    if workflow_type == "issue":
        if not state.get("brief_file"):
            errors.append("brief_file must be set for issue workflow")
    elif workflow_type == "lld":
        if not state.get("issue_number"):
            errors.append("issue_number must be set for LLD workflow")

    return errors