"""State definition for TDD Testing Workflow.

Issue #101: Test Plan Reviewer
Issue #102: TDD Initialization
Issue #93: N8 Documentation Node
Issue #335: Scaffold validation fields
Issue #147: Completeness gate fields (completeness_verdict, completeness_issues, review_materials)
Issue #292: pytest_exit_code for exit code routing
Issue #180: N9 Cleanup node fields (pr_url, pr_merged, learning_summary_path, cleanup_skipped_reason)
Issue #381: Multi-framework TDD support (framework_config, test_run_result, total_scenarios)

This TypedDict travels through nodes N0-N8, tracking the testing workflow
from LLD loading through test generation, implementation, E2E validation,
documentation generation, and post-implementation cleanup.
"""

from enum import Enum
from typing import Literal, TypedDict

#: #2344: the single source of truth for the implementation loop's iteration
#: cap. Every reader imports this rather than inlining a fallback.
#:
#: It existed as two inline defaults -- 5 where N5 built its progress message,
#: 3 where the router decided whether to loop -- with the key itself never
#: seeded into state. run-issue7-231606 therefore printed "Iteration 2/5"
#: while being capped at 3: the freeze branch's instruction to revise was
#: discarded, the run ended with an empty error_message, and the stage
#: reported passed while holding 31 passed / 1 failed.
DEFAULT_MAX_ITERATIONS = 5

#: #2841: the hard ceiling the green loop may be granted up to, one iteration
#: at a time, while each iteration improves on the last (more tests passing,
#: or the same tests at higher coverage). The base cap above stays the budget;
#: this is how far a loop that is still converging may be carried past it.
#: Run 15 climbed 29, 35, 45, 47 passing and met the base cap at 47 of 51.
GREEN_ITERATION_CEILING = 10


class HumanDecision(str, Enum):
    """User choices at human gate nodes."""

    APPROVE = "A"  # Approve and proceed
    REVISE = "R"  # Return to previous step with feedback
    SKIP = "S"  # Skip E2E (for fast mode)
    MANUAL = "M"  # Exit for manual handling


class TestScenario(TypedDict):
    __test__ = False
    """A single test scenario extracted from the LLD."""

    name: str  # Test name (e.g., "test_login_success")
    description: str  # What the test verifies
    requirement_ref: str  # Reference to LLD requirement (e.g., "REQ-1.1")
    test_type: str  # unit, integration, e2e, etc.
    mock_needed: bool  # Whether mocking is required
    assertions: list[str]  # Expected assertions


class TestingWorkflowState(TypedDict, total=False):
    """State for the TDD testing workflow.

    Attributes:
        # Input
        issue_number: GitHub issue number (links to LLD).
        lld_path: Path to the approved LLD file.
        repo_root: Target repository root path (for cross-repo workflows).
        worktree_path: Path to git worktree (if created for this workflow).
        original_repo_root: Original repository root before worktree switch.

        # LLD content (populated by N0)
        lld_content: Full LLD content.
        test_plan_section: Extracted Section 10 (Test Plan).
        test_scenarios: Parsed test scenarios from test plan.
        detected_test_types: Types of tests detected (unit, integration, etc.).
        coverage_target: Target coverage percentage, of the lines the run
            added or changed (ADR 0207, #4436).
        requirements: List of requirements from LLD.

        # Workflow tracking
        audit_dir: Path to docs/lineage/active/{issue}-testing/.
        file_counter: Sequential number for audit files (001, 002, ...).
        iteration_count: Total loop iterations.
        max_iterations: Maximum N5 measurement rounds (DEFAULT_MAX_ITERATIONS;
            a converging loop may be carried to GREEN_ITERATION_CEILING, #2841).

        # Test artifacts
        test_files: List of generated test file paths.
        implementation_files: List of generated implementation file paths.
        completed_files: List of (filepath, content) tuples for context accumulation (#272).
        red_phase_output: Pytest output from red phase verification.
        green_phase_output: Pytest output from green phase verification.
        coverage_achieved: Coverage of the lines the run changed; whole-file
            coverage when it changed none (#4436).
        e2e_output: E2E test output.

        # Review artifacts
        test_plan_review_prompt: Prompt sent to Gemini for test plan review.
        test_plan_verdict: Extracted verdict summary (not raw prose). Full response in audit trail.
        test_plan_status: APPROVED or BLOCKED.
        gemini_feedback: Feedback from Gemini if BLOCKED.

        # Routing
        next_node: Routing decision from nodes.

        # Output
        test_report_path: Path to generated test report.
        implementation_report_path: Path to implementation report.

        # Error handling
        error_message: Last error message if any.

        # Context injection (Issue #288)
        context_files: List of context file paths from --context flag.
        context_content: Concatenated content from validated context files.

        # Mode flags (from CLI)
        auto_mode: If True, skip human gates and auto-approve.
        mock_mode: If True, use fixtures instead of real APIs.
        skip_e2e: If True, skip E2E validation (fast mode).
        scaffold_only: If True, stop after scaffolding tests.
        green_only: If True, only run green phase verification.

        # E2E configuration
        sandbox_repo: Path to sandbox repository for E2E tests.
        e2e_max_issues: Maximum issues to create in E2E (safety limit).
        e2e_max_prs: Maximum PRs to create in E2E (safety limit).

        # Documentation outputs (N8)
        doc_wiki_path: Path to generated wiki page.
        doc_runbook_path: Path to generated runbook.
        doc_lessons_path: Path to lessons learned file.
        doc_readme_updated: Whether README was updated.
        doc_cp_paths: Paths to c/p documentation files.

        # Documentation control
        skip_docs: CLI flag to skip documentation generation.
        doc_scope: Documentation scope ("full", "minimal", "auto", "none").

        # Issue #147: Completeness gate (N4b)
        completeness_verdict: Result of completeness analysis ("PASS", "WARN", "BLOCK", or "").
        completeness_issues: List of completeness issues detected by AST analysis.
        review_materials: Materials prepared for Gemini Layer 2 semantic review.

        # Issue #180: N9 Cleanup node
        pr_url: GitHub PR URL.
        pr_merged: Set by N9 after checking PR merge status.
        learning_summary_path: Absolute path to generated learning summary.
        cleanup_skipped_reason: Reason cleanup was skipped.
    """

    #: Not a test class, whatever its name says. #3010: it stands below the
    #: docstring, so the docstring above is the class's `__doc__`.
    __test__ = False

    # Input
    issue_number: int
    lld_path: str  # legacy name: in this workflow it holds the SPEC (#2024)
    # #2024: the canonical LLD. Must stay declared -- an undeclared key is
    # discarded by LangGraph at the node boundary and never reaches the reader
    # (#2018 lost the implementation PR exactly that way).
    original_lld_path: str
    repo_root: str

    # Worktree isolation (for multi-branch safety)
    worktree_path: str  # Path to worktree if created
    original_repo_root: str  # Original repo root (for reference)
    #: #4436: the integration branch the run was cut from. N5 measures what
    #: the run changed from where its history left this branch. MUST stay
    #: declared (#2018): an undeclared key is discarded at the invoke boundary.
    base_branch: str
    #: #4436: the base commit, frozen by the launcher for a run that works in
    #: place on a branch its own checkpoints move, where a merge-base would
    #: read as nothing changed. Empty when `base_branch` answers.
    base_commit: str

    # LLD content
    lld_content: str
    test_plan_section: str
    test_scenarios: list[TestScenario]
    #: #2316: executable test functions lifted verbatim from the spec's
    #: Section 10 code block: {"imports": str, "functions": [{name, source}]}.
    #: Empty when the spec ships none, which routes the scaffolder back to
    #: generating from scenario metadata.
    spec_test_suite: dict
    detected_test_types: list[str]
    coverage_target: int
    #: #4266: where `coverage_target` came from, in words the run prints:
    #: the operator's flag, the document that declares it, or ADR 0207.
    coverage_target_source: str
    requirements: list[str]
    # #2552: why `requirements` is empty, when it is — "no requirements
    # declared" vs "requirements unreadable" naming the searched path. ""
    # when requirements were found. N1's guard and the N4b gate quote it,
    # so a zero denominator halts with its cause named instead of
    # certifying vacuously.
    requirements_empty_reason: str
    files_to_modify: list[dict]  # Files from LLD Section 2.1

    # Workflow tracking
    audit_dir: str
    file_counter: int
    iteration_count: int

    # Test artifacts
    test_files: list[str]
    implementation_files: list[str]
    completed_files: list[tuple[str, str]]  # Issue #272: (filepath, content) for context accumulation
    #: What N5 measured, in `--cov` form. #4436: N4c's vetting run measures the
    #: same scope, so it can say which of the uncovered lines it reached.
    coverage_module: str | list[str]
    red_phase_output: str
    green_phase_output: str
    coverage_achieved: float
    #: #4436: False when the run changed no executable line, so coverage
    #: judged nothing and `coverage_achieved` is the whole-file figure.
    coverage_judged: bool
    #: #4436: the changed lines no test reached, by repository path: what N4c
    #: writes tests for, and nothing else. MUST stay declared (#2018).
    uncovered_changed_lines: dict[str, list[int]]
    #: #2344: how many N5 measurement rounds the implementation loop may take.
    #: MUST be seeded into state at invoke time. It used to be absent, and the
    #: two readers guessed differently -- N5 printed "Iteration 2/5" while the
    #: router capped at 3 -- so a freeze branch's loop-back was silently
    #: dropped and the stage reported passed holding a failing test.
    max_iterations: int
    #: #2327: how many rounds of coverage-targeting test additions have run.
    #: Bounds N4c so an LLM that cannot reach the gate is not asked forever,
    #: and so the shortfall never falls through to implementation revision.
    coverage_augment_attempts: int
    #: #4246: which framework's coverage fell short when N5 routed to N4c
    #: ("pytest", "vitest", ...). N4c writes pytest tests only, so a gap in
    #: any other framework halts there. MUST stay declared (#2018).
    coverage_gap_framework: str
    previous_coverage: float  # Previous iteration coverage for stagnation detection
    previous_passed: int  # Previous iteration pass count for stagnation detection
    e2e_output: str
    #: N6's E2E outcome, from pytest's return code; N7's summary and test
    #: report and N8's lessons file render it (#3034). N6 writes "passed"
    #: (exit 0, and the mock run), "failed" (exit 1: the loop back to N4, the
    #: iteration cap, the circuit breaker), "not_run" (nothing collected and
    #: no E2E file named, #3030) and "skipped" (skip_e2e). "" when no N6
    #: branch that goes on wrote one; N7 renders that as "Unknown".
    e2e_verdict: Literal["passed", "failed", "not_run", "skipped", ""]
    previous_e2e_passed: int  # Previous E2E pass count for stagnation detection
    previous_e2e_failures: list[str]  # Issue #504: Previous E2E failed test names for identity comparison
    previous_green_failures: list[str]  # Issue #501: Previous green phase failed test names for identity comparison
    # #2050: the best (passed, coverage) iteration's metrics and file
    # snapshots. MUST stay declared -- an undeclared key is discarded at the
    # node boundary (#2018) and the hill-climb would silently never engage.
    best_iteration: dict | None
    # #2062: consecutive identical nonzero pass counts (three-strike plateau).
    count_plateau_strikes: int
    # #2064: consecutive identical failing SETS, and the symmetry-break flag --
    # when True, N4 must not rewrite test files; they are the frozen contract.
    identity_plateau_strikes: int
    freeze_tests: bool
    # #2905: the tests that passed at the measurement the worktree reflects --
    # the best iteration's after a hill-climb restore, else the latest run's.
    # N4 keeps each of them as written when it revises a test file. Empty
    # means "read the latest green output". Each entry is a pytest node id
    # with the parametrization dropped, `tests/x.py::TestA::test_b` (#3041),
    # never a bare name.
    contract_tests: list[str]
    # #2546: green-phase iterations where pytest collected ZERO tests. A zero
    # needs a denominator: one zero-collection routes to the implement loop
    # as a named collection-repair task; a second halts naming the collection
    # error, never "coverage stagnant". MUST stay declared (#2018).
    zero_collected_strikes: int
    test_failure_summary: str  # Issue #498: Structured test failure feedback for N4
    e2e_failure_summary: str  # Issue #498: Structured E2E failure feedback for N4
    full_suite_validated: bool  # Issue #842: True after full test suite passes regression check
    full_suite_regressions: list[str]  # Issue #842: Failed test names from last full suite run (for stagnation)
    # #4696: Vitest projects skipped at the full-suite gate because their include globs matched no files
    full_suite_skipped_projects: list[str]
    # #2920: repair passes a full-suite regression found after green has been
    # granted past the targeted loop's cap; the cap holds again at the limit.
    full_suite_repair_passes: int

    # Review artifacts
    test_plan_review_prompt: str
    test_plan_verdict: str
    test_plan_status: Literal["PENDING", "APPROVED", "BLOCKED"]
    gemini_feedback: str

    # Routing
    next_node: str
    last_node: str  # #4517: the node that ran last, which a halt reports
    nothing_changed: str  # #4515: why N4's last revision changed no file
    #: #4694: {planned path: [declining file, reason]} for a NO-EDIT whose
    #: named file N4 had already passed; the next iteration offers it first
    declined_routes: dict
    #: #4694: [declining file, named file] for a NO-EDIT naming an unplanned file
    declines_outside_plan: list
    #: #4522: each Modify file's lines N4 changed outside the spec's hunks
    unrequested_changes: dict
    #: #4523: files written after N5 that the final suite found failing
    late_failures: list
    implementation_exists: bool

    # Output
    test_report_path: str
    implementation_report_path: str
    #: Explicit terminal verdict: "" while running, "completed" when N7
    #: finalize ran. Set in exactly one place, and the orchestrator's impl
    #: stage requires it (#2677).
    #:
    #: Completion must be as explicit as failure. The stage used to pass on
    #: `not error_message`, so a workflow that ended anywhere without setting
    #: an error read as one that had done its job -- run-issue384-044442
    #: stopped at N2.5 on an exhausted scaffolder and was recorded `impl
    #: passed 3.5s`, with the red phase, the implementation loop, the green
    #: phase and the regression check all never run, and a PR of an
    #: assertion-free stub opened and merged from it. #1779 and #2344 each
    #: added one more negative check after one more escape; this asks the
    #: workflow to say it finished, which is #2297's reading in the positive
    #: direction.
    workflow_status: str

    # Error handling
    error_message: str

    # Context injection (Issue #288)
    context_files: list[str]
    context_content: str

    # Mode flags
    config_reviewer: str  # Issue #773: Reviewer LLM spec (e.g., "gemini:3.1-pro"); the seat table (core/seats.py) chooses it
    config_effort: str  # Issue #779: Effort level for Claude reviewer
    config_retry_policy: str  # Issue #1071: "default" | "aggressive" | "none"
    config_drafter: str  # Issue #1072: drafter spec for test-plan revision
    model_profile: dict  # #3563: the run's model profile snapshot (core/seats.py)
    test_plan_policy: str  # Issue #1072: "revise" (default) | "auto" | "strict"
    test_plan_revision_count: int  # Issue #1072: incremented per revision cycle
    auto_mode: bool
    mock_mode: bool
    #: #2926: N7.5's outputs. Undeclared until 2026-09-24, they were dropped
    #: at the LangGraph boundary (#2018) on the way OUT of the node, so no
    #: report, status file or PR body could ever say what the adversarial
    #: review did -- which is how it skipped itself for two months unseen.
    adversarial_verdict: str
    adversarial_error: str | None
    adversarial_test_count: int
    adversarial_skipped_reason: str | None
    generated_test_files: dict[str, str]
    #: #1941: RESUMED or REGENERATED, set by the orchestrator on a stage retry;
    #: #2845 sets RESUMED when the worktree was carved from a preserved
    #: attempt. MUST stay declared (#2847): it was sent from the day #1941
    #: landed and never arrived, because an undeclared key is discarded by
    #: LangGraph at the invoke boundary (#2018). `is_regeneration` always read
    #: None, and the red phase refused #2845's recovered worktree as
    #: green-at-red on run-issue4-113418 because `_implementation_already_exists`
    #: gates on this field and saw it empty.
    retry_mode: str
    skip_e2e: bool
    scaffold_only: bool
    green_only: bool
    issue_only: bool  # Issue #287: Use issue body as spec, skip LLD search

    # E2E configuration
    sandbox_repo: str
    e2e_max_issues: int
    e2e_max_prs: int

    # Documentation outputs (N8)
    doc_wiki_path: str
    doc_runbook_path: str
    doc_lessons_path: str
    doc_readme_updated: bool
    doc_cp_paths: list[str]

    # Documentation control
    skip_docs: bool
    doc_scope: Literal["full", "minimal", "auto", "none"]
    skip_cp_docs: bool  # Issue #1627: suppress the 907/908 c/p docs for external-repo builds

    # Issue #335: Scaffold validation
    generated_tests: str  # Generated test file content
    parsed_scenarios: dict  # a "scenarios" list parsed from Section 10.0; read by the mechanical validator
    validation_result: dict  # TestValidationResult from mechanical validation
    scaffold_attempts: int  # Number of scaffold regeneration attempts
    scaffold_validation_errors: list[str]  # Issue #500: errors from last validation
    previous_scaffold_hash: str  # Issue #502: SHA-256 of last scaffold output
    # #2679: the routing decision the node computed and carried (#2676). Not
    # declaring it here is why the #2678 repair shipped inert: the TypedDict
    # is the graph's merge schema, and an undeclared key is dropped between
    # the node's return and the router's read.
    scaffold_route: str  # "continue" | "regenerate" | "escalate"
    # #4508: set by `--resume` for its first pass from the top of the graph,
    # and cleared by N2.5. N2 skipping on that pass sets `scaffold_reused`, so
    # N2.5 neither compares the suite with its own hash nor counts a scaffold
    # that was never generated.
    resume_pass: bool
    # #4689: True for a `--resume` run, surviving past N2.5's clearing of
    # `resume_pass` so N3 knows a resumed run on iteration 0 is a later attempt
    # and consults the red marker and planned-file signals.
    is_resumed_run: bool
    scaffold_reused: bool

    # Issue #147: Completeness gate (N4b) - Anti-stub detection
    completeness_verdict: Literal["PASS", "WARN", "BLOCK", ""]
    completeness_issues: list[dict]  # List of CompletenessIssue dicts
    previous_completeness_issues: list[list]  # Issue #505: Previous issue IDs for stagnation detection
    review_materials: dict | None  # ReviewMaterials for Gemini Layer 2

    # Issue #292: Pytest exit code routing
    pytest_exit_code: int  # Last pytest return code (0-5, -1 for timeout)

    # Circuit breaker / token budget
    token_budget: int  # Max estimated tokens (0 = unlimited)
    estimated_tokens_used: int  # Running estimate of tokens consumed

    # Issue #476: API cost budget
    cost_budget_usd: float

    # Issue #381: Multi-framework TDD support
    framework_config: dict | None   # FrameworkConfig from runner_registry (None = pytest default)
    framework_configs: list[dict] | None # Issue #3677: multiple frameworks
    # Issue #4437: what the project has beyond `framework_configs`. N5 runs each one's whole suite.
    gate_only_framework_configs: list[dict] | None
    test_run_result: dict | None    # TestRunResult from runner (non-pytest frameworks)
    total_scenarios: int            # For scenario-based coverage (Playwright)

    # === N9: Cleanup (Issue #180) ===
    pr_url: str                    # GitHub PR URL (e.g., "https://github.com/org/repo/pull/42")
    pr_merged: bool                # Set by N9 after checking PR merge status
    learning_summary_path: str     # Absolute path to generated learning summary
    cleanup_skipped_reason: str    # Reason cleanup was skipped (e.g., "PR not merged")

    # Issue #486: Halt-and-Plan
    recovery_plan_path: str
    state_snapshot_path: str

    # Issue #511: Per-node LLM cost tracking
    node_costs: dict[str, float]  # node_name -> cumulative cost_usd
    node_tokens: dict[str, dict[str, int]]  # node_name -> {"input": N, "output": N}