"""Unit tests for Requirements Workflow Nodes.

Issue #101: Unified Requirements Workflow

Tests for:
- load_input (brief or issue loading)
- generate_draft (pluggable drafter)
- human_gate (unified human interaction)
- review (pluggable reviewer)
- finalize (issue filing or LLD saving)
"""

from pathlib import Path
from unittest.mock import Mock, patch

import pytest


@pytest.fixture
def write_root_is_target(monkeypatch):
    """#3510: N5 writes into the LLD worktree. The finalize tests below are
    about what finalize saves and in what order, not where the tree is, so
    the write root is the test's own target directory rather than a worktree
    cut in a directory that is not a git repo. `test_lld_writes_only_worktree`
    tests where the files land."""
    import importlib

    fz = importlib.import_module(
        "assemblyzero.workflows.requirements.nodes.finalize"
    )
    monkeypatch.setattr(
        fz, "lld_write_root", lambda state: Path(state.get("target_repo", "."))
    )


@pytest.fixture
def landing_is_out_of_scope(monkeypatch):
    """#3585: a landing that fails now halts finalize, and these targets are
    not git repos. The tests that use this are about what finalize saves, so
    the landing is a no-op; `TestFinalizeNodeAdditional` tests the landing."""
    import importlib

    fz = importlib.import_module(
        "assemblyzero.workflows.requirements.nodes.finalize"
    )
    monkeypatch.setattr(fz, "_commit_and_push_files", lambda state: state)


class TestLoadInputNode:
    """Tests for load_input node."""

    def test_loads_brief_for_issue_workflow(self, tmp_path):
        """Test loading brief content for issue workflow."""
        from assemblyzero.workflows.requirements.nodes.load_input import load_input
        from assemblyzero.workflows.requirements.state import create_initial_state

        # Create brief file
        brief_file = tmp_path / "ideas" / "active" / "my-feature.md"
        brief_file.parent.mkdir(parents=True)
        brief_file.write_text("# My Feature\n\nDescription of the feature.")

        state = create_initial_state(
            workflow_type="issue",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            brief_file=str(brief_file),
        )

        result = load_input(state)

        assert result.get("error_message", "") == ""
        assert "My Feature" in result.get("brief_content", "")
        assert result.get("slug") == "my-feature"

    @patch("subprocess.run")
    def test_loads_issue_for_lld_workflow(self, mock_run, tmp_path):
        """Test loading issue content for LLD workflow."""
        from assemblyzero.workflows.requirements.nodes.load_input import load_input
        from assemblyzero.workflows.requirements.state import create_initial_state

        # Mock gh CLI response and git origin remote
        mock_run.side_effect = [
            Mock(
                returncode=0,
                stdout='{"title": "Add authentication", "body": "## Requirements\\n\\n- OAuth support"}',
            ),
            Mock(returncode=0, stdout="https://github.com/owner/repo.git\n"),
        ]

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
        )

        result = load_input(state)

        assert result.get("error_message", "") == ""
        assert result.get("issue_title") == "Add authentication"
        assert "OAuth" in result.get("issue_body", "")

    def test_creates_audit_dir(self, tmp_path):
        """Test that audit directory is created."""
        from assemblyzero.workflows.requirements.nodes.load_input import load_input
        from assemblyzero.workflows.requirements.state import create_initial_state

        brief_file = tmp_path / "brief.md"
        brief_file.write_text("# Brief")

        state = create_initial_state(
            workflow_type="issue",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            brief_file=str(brief_file),
        )

        result = load_input(state)

        audit_dir = result.get("audit_dir", "")
        assert audit_dir != ""
        assert Path(audit_dir).exists()

    def test_returns_error_for_missing_brief(self, tmp_path):
        """Test error when brief file doesn't exist."""
        from assemblyzero.workflows.requirements.nodes.load_input import load_input
        from assemblyzero.workflows.requirements.state import create_initial_state

        state = create_initial_state(
            workflow_type="issue",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            brief_file=str(tmp_path / "nonexistent.md"),
        )

        result = load_input(state)

        assert result.get("error_message", "") != ""


class TestGenerateDraftNode:
    """Tests for generate_draft node."""

    @patch("assemblyzero.workflows.requirements.nodes.generate_draft.get_provider")
    def test_generates_draft_with_drafter(self, mock_get_provider, tmp_path):
        """Test draft generation using configured drafter."""
        from assemblyzero.workflows.requirements.nodes.generate_draft import generate_draft
        from assemblyzero.workflows.requirements.state import create_initial_state

        # Setup mock provider
        mock_provider = Mock()
        mock_provider.invoke.return_value = Mock(
            success=True,
            response="# Generated Draft\n\nContent here.",
            error_message=None,
            input_tokens=0,
            output_tokens=0,
        )
        mock_get_provider.return_value = mock_provider

        # Create template file
        template_dir = tmp_path / "docs" / "templates"
        template_dir.mkdir(parents=True)
        (template_dir / "0101-issue-template.md").write_text("# Template\n{{CONTENT}}")

        state = create_initial_state(
            workflow_type="issue",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            brief_file="brief.md",
        )
        state["brief_content"] = "# My Feature"
        state["audit_dir"] = str(tmp_path / "audit")
        Path(state["audit_dir"]).mkdir(parents=True)

        result = generate_draft(state)

        assert result.get("error_message", "") == ""
        assert "Generated Draft" in result.get("current_draft", "")
        mock_provider.invoke.assert_called_once()

    @patch("assemblyzero.workflows.requirements.nodes.generate_draft.get_provider")
    def test_handles_drafter_failure(self, mock_get_provider, tmp_path):
        """Test handling of drafter failure."""
        from assemblyzero.workflows.requirements.nodes.generate_draft import generate_draft
        from assemblyzero.workflows.requirements.state import create_initial_state

        # Setup mock provider to fail
        mock_provider = Mock()
        mock_provider.invoke.return_value = Mock(
            success=False,
            response=None,
            error_message="API rate limit exceeded",
        )
        mock_get_provider.return_value = mock_provider

        # Create template
        template_dir = tmp_path / "docs" / "templates"
        template_dir.mkdir(parents=True)
        (template_dir / "0101-issue-template.md").write_text("# Template")

        state = create_initial_state(
            workflow_type="issue",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            brief_file="brief.md",
        )
        state["brief_content"] = "# Brief"
        state["audit_dir"] = str(tmp_path / "audit")
        Path(state["audit_dir"]).mkdir(parents=True)

        result = generate_draft(state)

        assert result.get("error_message", "") != ""
        assert "rate limit" in result.get("error_message", "").lower()

    @patch("assemblyzero.workflows.requirements.nodes.generate_draft.get_provider")
    def test_increments_draft_count(self, mock_get_provider, tmp_path):
        """Test that draft_count is incremented."""
        from assemblyzero.workflows.requirements.nodes.generate_draft import generate_draft
        from assemblyzero.workflows.requirements.state import create_initial_state

        mock_provider = Mock()
        mock_provider.invoke.return_value = Mock(
            success=True,
            response="# Draft",
            error_message=None,
            input_tokens=0,
            output_tokens=0,
        )
        mock_get_provider.return_value = mock_provider

        template_dir = tmp_path / "docs" / "templates"
        template_dir.mkdir(parents=True)
        (template_dir / "0101-issue-template.md").write_text("# Template")

        state = create_initial_state(
            workflow_type="issue",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            brief_file="brief.md",
        )
        state["brief_content"] = "# Brief"
        state["audit_dir"] = str(tmp_path / "audit")
        state["draft_count"] = 2
        Path(state["audit_dir"]).mkdir(parents=True)

        result = generate_draft(state)

        assert result.get("draft_count") == 3


class TestHumanGateNode:
    """Tests for human_gate node."""

    def test_draft_gate_routes_to_review(self, tmp_path):
        """Test draft gate routes to review when user chooses Send."""
        from assemblyzero.workflows.requirements.nodes.human_gate import human_gate_draft
        from assemblyzero.workflows.requirements.state import create_initial_state

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
            auto_mode=True,  # Skip interactive prompt
        )
        state["current_draft"] = "# LLD Content"

        result = human_gate_draft(state)

        assert result.get("next_node") == "N3_review"

    def test_draft_gate_routes_to_revise(self, tmp_path):
        """Test draft gate routes to revise when critique exists."""
        from assemblyzero.workflows.requirements.nodes.human_gate import human_gate_draft
        from assemblyzero.workflows.requirements.state import create_initial_state

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
            auto_mode=True,
        )
        state["current_draft"] = "# LLD"
        state["current_verdict"] = "BLOCKED: Missing security section"

        result = human_gate_draft(state)

        assert result.get("next_node") == "N1_generate_draft"

    def test_verdict_gate_routes_to_finalize_on_approve(self, tmp_path):
        """Test verdict gate routes to finalize when approved."""
        from assemblyzero.workflows.requirements.nodes.human_gate import human_gate_verdict
        from assemblyzero.workflows.requirements.state import create_initial_state

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
            auto_mode=True,
        )
        state["current_verdict"] = "APPROVED: All requirements met"
        state["lld_status"] = "APPROVED"

        result = human_gate_verdict(state)

        assert result.get("next_node") == "N5_finalize"

    def test_increments_iteration_count(self, tmp_path):
        """Test that iteration_count is incremented."""
        from assemblyzero.workflows.requirements.nodes.human_gate import human_gate_draft
        from assemblyzero.workflows.requirements.state import create_initial_state

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
            auto_mode=True,
        )
        state["current_draft"] = "# Draft"
        state["iteration_count"] = 3

        result = human_gate_draft(state)

        assert result.get("iteration_count") == 4

    def test_skips_gate_when_disabled(self, tmp_path):
        """Test gate is skipped when disabled in config."""
        from assemblyzero.workflows.requirements.nodes.human_gate import human_gate_draft
        from assemblyzero.workflows.requirements.state import create_initial_state

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
            gates_draft=False,  # Disable draft gate
        )
        state["current_draft"] = "# Draft"

        result = human_gate_draft(state)

        # Should skip to review
        assert result.get("next_node") == "N3_review"


class TestReviewNode:
    """Tests for review node."""

    @patch("assemblyzero.workflows.requirements.nodes.review.get_provider")
    def test_reviews_draft_with_reviewer(self, mock_get_provider, tmp_path):
        """Test review using configured reviewer."""
        from assemblyzero.workflows.requirements.nodes.review import review
        from assemblyzero.workflows.requirements.state import create_initial_state

        # Setup mock provider
        import json as _json
        mock_provider = Mock()
        mock_provider.invoke.return_value = Mock(
            success=True,
            response=_json.dumps({"verdict": "APPROVED", "rationale": "All requirements met.", "feedback_items": [], "open_questions": []}),
            error_message=None,
            input_tokens=0,
            output_tokens=0,
        )
        mock_get_provider.return_value = mock_provider

        # Create review prompt
        prompt_dir = tmp_path / "docs" / "skills"
        prompt_dir.mkdir(parents=True)
        (prompt_dir / "0702c-LLD-Review-Prompt.md").write_text("# Review Prompt")

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
        )
        state["current_draft"] = "# LLD Content"
        state["audit_dir"] = str(tmp_path / "audit")
        Path(state["audit_dir"]).mkdir(parents=True)

        result = review(state)

        assert result.get("error_message", "") == ""
        # #775: structured APPROVED with empty feedback_items -> current_verdict
        # is empty (no actionable feedback), but lld_status confirms approval
        assert result.get("lld_status") == "APPROVED"
        mock_provider.invoke.assert_called_once()

    @patch("assemblyzero.workflows.requirements.nodes.review.get_provider")
    def test_increments_verdict_count(self, mock_get_provider, tmp_path):
        """Test that verdict_count is incremented."""
        from assemblyzero.workflows.requirements.nodes.review import review
        from assemblyzero.workflows.requirements.state import create_initial_state
        import json as _json

        mock_provider = Mock()
        mock_provider.invoke.return_value = Mock(
            success=True,
            response=_json.dumps({"verdict": "APPROVED", "rationale": "", "feedback_items": [], "open_questions": []}),
            error_message=None,
            input_tokens=0,
            output_tokens=0,
        )
        mock_get_provider.return_value = mock_provider

        prompt_dir = tmp_path / "docs" / "skills"
        prompt_dir.mkdir(parents=True)
        (prompt_dir / "0702c-LLD-Review-Prompt.md").write_text("# Prompt")

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
        )
        state["current_draft"] = "# Draft"
        state["audit_dir"] = str(tmp_path / "audit")
        state["verdict_count"] = 1
        Path(state["audit_dir"]).mkdir(parents=True)

        result = review(state)

        assert result.get("verdict_count") == 2

    @patch("assemblyzero.workflows.requirements.nodes.review.get_provider")
    def test_appends_to_verdict_history(self, mock_get_provider, tmp_path):
        """Test that verdict is appended to history."""
        from assemblyzero.workflows.requirements.nodes.review import review
        from assemblyzero.workflows.requirements.state import create_initial_state
        import json as _json

        mock_provider = Mock()
        # #3585: a REVISE carries its Tier sections, or N3 halts on the
        # broken reviewer contract.
        mock_provider.invoke.return_value = Mock(
            success=True,
            response=_json.dumps({"verdict": "REVISE", "rationale": "## Tier 1: BLOCKING Issues\n- [ ] Missing tests\n## Tier 2: HIGH PRIORITY\n", "feedback_items": ["Missing tests"], "open_questions": []}),
            error_message=None,
            input_tokens=0,
            output_tokens=0,
        )
        mock_get_provider.return_value = mock_provider

        prompt_dir = tmp_path / "docs" / "skills"
        prompt_dir.mkdir(parents=True)
        (prompt_dir / "0702c-LLD-Review-Prompt.md").write_text("# Prompt")

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
        )
        state["current_draft"] = "# Draft"
        state["audit_dir"] = str(tmp_path / "audit")
        state["verdict_history"] = ["Previous verdict"]
        Path(state["audit_dir"]).mkdir(parents=True)

        result = review(state)

        assert len(result.get("verdict_history", [])) == 2
        assert "Missing tests" in result.get("verdict_history", [""])[-1]


class TestLoadInputNodeAdditional:
    """Additional tests for load_input node coverage."""

    def test_returns_error_for_missing_brief_file_field(self, tmp_path):
        """Test error when brief_file field is empty."""
        from assemblyzero.workflows.requirements.nodes.load_input import load_input
        from assemblyzero.workflows.requirements.state import create_initial_state

        state = create_initial_state(
            workflow_type="issue",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            brief_file="",  # Empty
        )

        result = load_input(state)

        assert result.get("error_message", "") != ""
        assert "brief" in result.get("error_message", "").lower()

    def test_mock_mode_for_lld(self, tmp_path):
        """Test mock mode for LLD workflow."""
        from assemblyzero.workflows.requirements.nodes.load_input import load_input
        from assemblyzero.workflows.requirements.state import create_initial_state

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
            mock_mode=True,
        )

        result = load_input(state)

        assert result.get("error_message", "") == ""
        assert "Mock Issue" in result.get("issue_title", "")

    @patch("subprocess.run")
    def test_lld_with_context_files(self, mock_run, tmp_path):
        """Test LLD workflow with context files."""
        from assemblyzero.workflows.requirements.nodes.load_input import load_input
        from assemblyzero.workflows.requirements.state import create_initial_state

        mock_run.side_effect = [
            Mock(
                returncode=0,
                stdout='{"title": "Test Issue", "body": "Description"}',
            ),
            Mock(returncode=0, stdout="https://github.com/owner/repo.git\n"),
        ]

        # Create context file
        ctx_file = tmp_path / "context.md"
        ctx_file.write_text("# Context\n\nSome context here.")

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
            context_files=[str(ctx_file)],
        )

        result = load_input(state)

        assert result.get("error_message", "") == ""
        assert "Context" in result.get("context_content", "")


class TestGenerateDraftNodeAdditional:
    """Additional tests for generate_draft node coverage."""

    @patch("assemblyzero.workflows.requirements.nodes.generate_draft.get_provider")
    def test_generates_lld_draft(self, mock_get_provider, tmp_path):
        """Test draft generation for LLD workflow."""
        from assemblyzero.workflows.requirements.nodes.generate_draft import generate_draft
        from assemblyzero.workflows.requirements.state import create_initial_state

        mock_provider = Mock()
        mock_provider.invoke.return_value = Mock(
            success=True,
            response="# LLD for Feature\n\nDesign here.",
            error_message=None,
            input_tokens=0,
            output_tokens=0,
        )
        mock_get_provider.return_value = mock_provider

        template_dir = tmp_path / "docs" / "templates"
        template_dir.mkdir(parents=True)
        (template_dir / "0102-feature-lld-template.md").write_text("# LLD Template")

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
        )
        state["issue_title"] = "Add Feature"
        state["issue_body"] = "## Requirements\n\n- Req 1"
        state["audit_dir"] = str(tmp_path / "audit")
        Path(state["audit_dir"]).mkdir(parents=True)

        result = generate_draft(state)

        assert result.get("error_message", "") == ""
        assert "LLD" in result.get("current_draft", "")

    def test_returns_error_for_missing_template(self, tmp_path):
        """Test error when template file is missing."""
        from assemblyzero.workflows.requirements.nodes.generate_draft import generate_draft
        from assemblyzero.workflows.requirements.state import create_initial_state

        state = create_initial_state(
            workflow_type="issue",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            brief_file="brief.md",
        )
        state["brief_content"] = "# Brief"
        # #3585: N1 checks the audit_dir first; give it one so the template
        # is what is missing.
        state["audit_dir"] = str(tmp_path / "audit")
        Path(state["audit_dir"]).mkdir()

        result = generate_draft(state)

        assert result.get("error_message", "") != ""
        assert "template" in result.get("error_message", "").lower()

    @patch("assemblyzero.workflows.requirements.nodes.generate_draft.get_provider")
    def test_revision_mode_with_history(self, mock_get_provider, tmp_path):
        """Test revision mode with verdict history."""
        from assemblyzero.workflows.requirements.nodes.generate_draft import generate_draft
        from assemblyzero.workflows.requirements.state import create_initial_state

        mock_provider = Mock()
        mock_provider.invoke.return_value = Mock(
            success=True,
            response="# Revised Draft\n\nFixed issues.",
            error_message=None,
            input_tokens=0,
            output_tokens=0,
        )
        mock_get_provider.return_value = mock_provider

        template_dir = tmp_path / "docs" / "templates"
        template_dir.mkdir(parents=True)
        (template_dir / "0101-issue-template.md").write_text("# Template")

        state = create_initial_state(
            workflow_type="issue",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            brief_file="brief.md",
        )
        state["brief_content"] = "# Brief"
        state["current_draft"] = "# Old Draft"
        state["verdict_history"] = ["BLOCKED: Missing section"]
        state["audit_dir"] = str(tmp_path / "audit")
        Path(state["audit_dir"]).mkdir(parents=True)

        result = generate_draft(state)

        assert result.get("error_message", "") == ""
        # The prompt should include revision context
        call_args = mock_provider.invoke.call_args
        assert "BLOCKED" in str(call_args) or "Revised" in result.get("current_draft", "")


class TestHumanGateNodeAdditional:
    """Additional tests for human_gate node coverage."""

    def test_verdict_gate_routes_to_revise_on_block(self, tmp_path):
        """Test verdict gate routes to revise when blocked."""
        from assemblyzero.workflows.requirements.nodes.human_gate import human_gate_verdict
        from assemblyzero.workflows.requirements.state import create_initial_state

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
            auto_mode=True,
        )
        state["current_verdict"] = "BLOCKED: Missing tests"
        state["lld_status"] = "BLOCKED"

        result = human_gate_verdict(state)

        assert result.get("next_node") == "N1_generate_draft"

    def test_verdict_gate_disabled_routes_based_on_status(self, tmp_path):
        """Test verdict gate when disabled routes based on lld_status."""
        from assemblyzero.workflows.requirements.nodes.human_gate import human_gate_verdict
        from assemblyzero.workflows.requirements.state import create_initial_state

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
            gates_verdict=False,
        )
        state["lld_status"] = "BLOCKED"

        result = human_gate_verdict(state)

        assert result.get("next_node") == "N1_generate_draft"


class TestReviewNodeAdditional:
    """Additional tests for review node coverage."""

    @patch("assemblyzero.workflows.requirements.nodes.review.get_provider")
    def test_reviews_issue_workflow(self, mock_get_provider, tmp_path):
        """Test review for issue workflow."""
        from assemblyzero.workflows.requirements.nodes.review import review
        from assemblyzero.workflows.requirements.state import create_initial_state
        import json as _json

        mock_provider = Mock()
        mock_provider.invoke.return_value = Mock(
            success=True,
            response=_json.dumps({"verdict": "APPROVED", "rationale": "Issue looks good.", "feedback_items": [], "open_questions": []}),
            error_message=None,
            input_tokens=0,
            output_tokens=0,
        )
        mock_get_provider.return_value = mock_provider

        prompt_dir = tmp_path / "docs" / "skills"
        prompt_dir.mkdir(parents=True)
        (prompt_dir / "0701c-Issue-Review-Prompt.md").write_text("# Issue Review Prompt")

        state = create_initial_state(
            workflow_type="issue",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            brief_file="brief.md",
        )
        state["current_draft"] = "# Issue Content"
        state["audit_dir"] = str(tmp_path / "audit")
        Path(state["audit_dir"]).mkdir(parents=True)

        result = review(state)

        assert result.get("error_message", "") == ""
        assert result.get("lld_status") == "APPROVED"

    @patch("assemblyzero.workflows.requirements.nodes.review.get_provider")
    def test_review_handles_blocked_status(self, mock_get_provider, tmp_path):
        """REVISE verdict with explicit Tier 1 BLOCKING issues -> BLOCKED."""
        from assemblyzero.workflows.requirements.nodes.review import review
        from assemblyzero.workflows.requirements.state import create_initial_state
        import json as _json

        # Closes #1511: rationale must include a non-empty Tier 1 BLOCKING
        # section for REVISE to map to BLOCKED. REVISE with empty Tier 1
        # now maps to APPROVED (Tier 2 stays as known-issues).
        rationale_with_tier1 = (
            "Missing required sections.\n\n"
            "## Tier 1: BLOCKING Issues\n"
            "### Safety\n"
            "- [ ] **CRITICAL** - The draft is missing the Requirements "
            "section entirely; downstream stages cannot proceed.\n"
        )
        mock_provider = Mock()
        mock_provider.invoke.return_value = Mock(
            success=True,
            response=_json.dumps({
                "verdict": "REVISE",
                "rationale": rationale_with_tier1,
                "feedback_items": ["Missing required sections."],
                "open_questions": [],
            }),
            error_message=None,
            input_tokens=0,
            output_tokens=0,
        )
        mock_get_provider.return_value = mock_provider

        prompt_dir = tmp_path / "docs" / "skills"
        prompt_dir.mkdir(parents=True)
        (prompt_dir / "0702c-LLD-Review-Prompt.md").write_text("# Prompt")

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
        )
        state["current_draft"] = "# Draft"
        state["audit_dir"] = str(tmp_path / "audit")
        Path(state["audit_dir"]).mkdir(parents=True)

        result = review(state)

        assert result.get("lld_status") == "BLOCKED"

    def test_review_returns_error_for_missing_prompt(self, tmp_path):
        """Test review returns error when prompt file is missing."""
        from assemblyzero.workflows.requirements.nodes.review import review
        from assemblyzero.workflows.requirements.state import create_initial_state

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
        )
        state["current_draft"] = "# Draft"
        # #3585: N3 checks the audit_dir first; give it one so the prompt is
        # what is missing.
        state["audit_dir"] = str(tmp_path / "audit")
        Path(state["audit_dir"]).mkdir()

        result = review(state)

        assert result.get("error_message", "") != ""
        assert "prompt" in result.get("error_message", "").lower()


class TestTier1BlockingCounter:
    """Closes #1511. _count_tier1_blocking_issues distinguishes real Tier 1
    issues from the placeholder lines the reviewer emits when no blocking
    issues exist."""

    def test_count_returns_zero_when_no_tier1_section(self):
        from assemblyzero.workflows.requirements.nodes.review import _count_tier1_blocking_issues
        assert _count_tier1_blocking_issues("Plain prose with no tier markers") == 0

    def test_count_returns_zero_when_all_placeholders(self):
        from assemblyzero.workflows.requirements.nodes.review import _count_tier1_blocking_issues
        rationale = (
            "## Tier 1: BLOCKING Issues\n"
            "No blocking issues found.\n"
            "### Cost\n- [ ] No issues found.\n"
            "### Safety\n- [ ] No issues found.\n"
            "### Security\n- [ ] No issues found.\n"
            "### Legal\n- [ ] No issues found.\n\n"
            "## Tier 2: HIGH PRIORITY Issues\n"
            "### Observability\n- [ ] Missing logging.\n"
        )
        assert _count_tier1_blocking_issues(rationale) == 0

    def test_count_returns_one_for_single_real_issue(self):
        from assemblyzero.workflows.requirements.nodes.review import _count_tier1_blocking_issues
        rationale = (
            "## Tier 1: BLOCKING Issues\n"
            "### Safety\n"
            "- [ ] **CRITICAL** - The CLI writes to arbitrary absolute paths.\n"
            "\n## Tier 2: HIGH PRIORITY Issues\n"
        )
        assert _count_tier1_blocking_issues(rationale) == 1

    def test_count_returns_two_for_multiple_real_issues(self):
        from assemblyzero.workflows.requirements.nodes.review import _count_tier1_blocking_issues
        rationale = (
            "## Tier 1: BLOCKING Issues\n"
            "### Safety\n"
            "- [ ] **CRITICAL** - Worktree scope violation.\n"
            "- [ ] **CRITICAL** - Destructive rmtree on output dir.\n"
            "\n## Tier 2: HIGH PRIORITY Issues\n"
        )
        assert _count_tier1_blocking_issues(rationale) == 2

    def test_count_mixed_placeholders_and_real_issues(self):
        from assemblyzero.workflows.requirements.nodes.review import _count_tier1_blocking_issues
        rationale = (
            "## Tier 1: BLOCKING Issues\n"
            "### Cost\n- [ ] No issues found.\n"
            "### Safety\n- [ ] **CRITICAL** - Real safety issue.\n"
            "### Security\n- [ ] No issues found.\n"
            "### Legal\n- [ ] No issues found.\n\n"
            "## Tier 2: HIGH PRIORITY Issues\n"
        )
        assert _count_tier1_blocking_issues(rationale) == 1


class TestReviewReviseToApprovedOnEmptyTier1:
    """Closes #1511. When the reviewer marks REVISE but lists no Tier 1
    BLOCKING issues, the verdict means 'polish needed', not 'must fix to
    proceed'. The pipeline should treat it as APPROVED so downstream
    stages can run; Tier 2 feedback stays embedded as known-issues.

    Note: patch target is the review module's local binding
    (`...nodes.review.get_provider`), NOT the source module — review.py
    binds `get_provider` at import time so patching the source has no
    effect on review.py's reference.
    """

    @patch("assemblyzero.workflows.requirements.nodes.review.get_provider")
    def test_revise_with_empty_tier1_maps_to_approved(self, mock_get_provider, tmp_path):
        from assemblyzero.workflows.requirements.nodes.review import review
        from assemblyzero.workflows.requirements.state import create_initial_state
        import json as _json

        rationale_no_tier1 = (
            "Design is sound; some Tier 2 polish.\n\n"
            "## Tier 1: BLOCKING Issues\n"
            "No blocking issues found.\n"
            "### Cost\n- [ ] No issues found.\n"
            "### Safety\n- [ ] No issues found.\n\n"
            "## Tier 2: HIGH PRIORITY Issues\n"
            "### Observability\n- [ ] Missing logging strategy.\n"
        )
        mock_provider = Mock()
        mock_provider.invoke.return_value = Mock(
            success=True,
            response=_json.dumps({
                "verdict": "REVISE",
                "rationale": rationale_no_tier1,
                "feedback_items": ["Missing logging strategy."],
                "open_questions": [],
            }),
            error_message=None,
            input_tokens=0,
            output_tokens=0,
        )
        mock_get_provider.return_value = mock_provider

        prompt_dir = tmp_path / "docs" / "skills"
        prompt_dir.mkdir(parents=True)
        (prompt_dir / "0702c-LLD-Review-Prompt.md").write_text("# Prompt")

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
        )
        state["current_draft"] = "# Draft"
        state["audit_dir"] = str(tmp_path / "audit")
        Path(state["audit_dir"]).mkdir(parents=True)

        result = review(state)

        assert result.get("lld_status") == "APPROVED", (
            "REVISE with zero Tier 1 BLOCKING issues should map to APPROVED "
            "so the pipeline proceeds; Tier 2 stays as embedded known-issues."
        )

    @patch("assemblyzero.workflows.requirements.nodes.review.get_provider")
    def test_revise_with_real_tier1_stays_blocked(self, mock_get_provider, tmp_path):
        from assemblyzero.workflows.requirements.nodes.review import review
        from assemblyzero.workflows.requirements.state import create_initial_state
        import json as _json

        rationale_with_tier1 = (
            "Critical safety issue must be resolved.\n\n"
            "## Tier 1: BLOCKING Issues\n"
            "### Safety\n"
            "- [ ] **CRITICAL** - CLI writes to arbitrary absolute paths.\n\n"
            "## Tier 2: HIGH PRIORITY Issues\n"
        )
        mock_provider = Mock()
        mock_provider.invoke.return_value = Mock(
            success=True,
            response=_json.dumps({
                "verdict": "REVISE",
                "rationale": rationale_with_tier1,
                "feedback_items": ["CLI writes to arbitrary absolute paths."],
                "open_questions": [],
            }),
            error_message=None,
            input_tokens=0,
            output_tokens=0,
        )
        mock_get_provider.return_value = mock_provider

        prompt_dir = tmp_path / "docs" / "skills"
        prompt_dir.mkdir(parents=True)
        (prompt_dir / "0702c-LLD-Review-Prompt.md").write_text("# Prompt")

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
        )
        state["current_draft"] = "# Draft"
        state["audit_dir"] = str(tmp_path / "audit")
        Path(state["audit_dir"]).mkdir(parents=True)

        result = review(state)

        assert result.get("lld_status") == "BLOCKED", (
            "REVISE with real Tier 1 BLOCKING issues must remain BLOCKED."
        )


@pytest.mark.usefixtures("write_root_is_target")
class TestFinalizeNode:
    """Tests for finalize node."""

    @patch("subprocess.run")
    def test_files_github_issue(self, mock_run, tmp_path):
        """Test filing GitHub issue for issue workflow."""
        from assemblyzero.workflows.requirements.nodes.finalize import finalize
        from assemblyzero.workflows.requirements.state import create_initial_state

        # Mock gh CLI response
        mock_run.return_value = Mock(
            returncode=0,
            stdout="https://github.com/user/repo/issues/123",
        )

        state = create_initial_state(
            workflow_type="issue",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            brief_file="brief.md",
        )
        state["current_draft"] = "# Issue Title\n\nDescription"
        state["slug"] = "my-feature"
        state["audit_dir"] = str(Path(state["target_repo"]) / "docs" / "lineage" / "active" / "run")
        Path(state["audit_dir"]).mkdir(parents=True)

        result = finalize(state)

        assert result.get("error_message", "") == ""
        assert "github.com" in result.get("issue_url", "")

    @pytest.mark.usefixtures("landing_is_out_of_scope")
    def test_saves_lld_to_target_repo(self, tmp_path):
        """Test saving LLD for LLD workflow."""
        from assemblyzero.workflows.requirements.nodes.finalize import finalize
        from assemblyzero.workflows.requirements.state import create_initial_state

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path / "assemblyzero"),
            target_repo=str(tmp_path / "repo"),
            issue_number=42,
        )
        state["current_draft"] = "# LLD Content"
        state["issue_title"] = "Add Feature"
        state["lld_status"] = "APPROVED"
        state["audit_dir"] = str(Path(state["target_repo"]) / "docs" / "lineage" / "active" / "run")
        Path(state["audit_dir"]).mkdir(parents=True)

        result = finalize(state)

        assert result.get("error_message", "") == ""
        final_path = result.get("final_lld_path", "")
        assert final_path != ""
        assert Path(final_path).exists()
        # Verify it's in target_repo, not assemblyzero_root
        assert "repo" in final_path

    def test_updates_lld_status_tracking(self, tmp_path):
        """Test that LLD status tracking is updated."""
        from assemblyzero.workflows.requirements.nodes.finalize import finalize
        from assemblyzero.workflows.requirements.state import create_initial_state
        from assemblyzero.workflows.requirements.audit import load_lld_tracking

        target_repo = tmp_path / "repo"
        target_repo.mkdir()

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path / "assemblyzero"),
            target_repo=str(target_repo),
            issue_number=99,
        )
        state["current_draft"] = "# LLD"
        state["issue_title"] = "Feature"
        state["lld_status"] = "APPROVED"
        state["verdict_count"] = 2
        state["audit_dir"] = str(Path(state["target_repo"]) / "docs" / "lineage" / "active" / "run")
        Path(state["audit_dir"]).mkdir(parents=True)

        finalize(state)

        tracking = load_lld_tracking(target_repo)
        assert "99" in tracking["issues"]
        assert tracking["issues"]["99"]["status"] == "approved"


class TestCleanupTodoPlaceholders:
    """Tests for cleanup_todo_placeholders function (Issue #273)."""

    def test_replaces_todo_in_table_cells(self):
        """Test that | TODO | is replaced with | Open |."""
        from assemblyzero.workflows.requirements.nodes.finalize import cleanup_todo_placeholders

        content = """| Risk | Mitigation | Status |
|------|------------|--------|
| CVE-2026-0994 | Upgrade to patched version | TODO |
| Regression | Full test suite validates | TODO |"""

        result = cleanup_todo_placeholders(content)

        assert "| TODO |" not in result
        assert "| Open |" in result
        assert result.count("| Open |") == 2

    def test_case_insensitive(self):
        """Test that todo, Todo, TODO all get replaced."""
        from assemblyzero.workflows.requirements.nodes.finalize import cleanup_todo_placeholders

        content = "| todo | and | Todo | and | TODO |"
        result = cleanup_todo_placeholders(content)

        assert "| Open |" in result
        assert result.count("| Open |") == 3

    def test_preserves_todo_outside_tables(self):
        """Test that TODO outside table cells is preserved."""
        from assemblyzero.workflows.requirements.nodes.finalize import cleanup_todo_placeholders

        content = """## TODO List
- TODO: implement feature
| Status |
| TODO |"""

        result = cleanup_todo_placeholders(content)

        # Table cell TODO replaced
        assert "| Open |" in result
        # Non-table TODOs preserved
        assert "## TODO List" in result
        assert "- TODO: implement feature" in result

    def test_handles_whitespace_variations(self):
        """Test that | TODO | with various whitespace is handled."""
        from assemblyzero.workflows.requirements.nodes.finalize import cleanup_todo_placeholders

        content = "|TODO| and |  TODO  | and | TODO|"
        result = cleanup_todo_placeholders(content)

        assert "TODO" not in result
        assert result.count("| Open |") == 3


class TestFinalizeNodeAdditional:
    """Additional tests for finalize node coverage."""

    @patch("subprocess.run")
    def test_handles_gh_cli_failure(self, mock_run, tmp_path):
        """Test handling of gh CLI failure."""
        from assemblyzero.workflows.requirements.nodes.finalize import finalize
        from assemblyzero.workflows.requirements.state import create_initial_state

        mock_run.return_value = Mock(
            returncode=1,
            stdout="",
            stderr="gh: not found",
        )

        state = create_initial_state(
            workflow_type="issue",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            brief_file="brief.md",
        )
        state["current_draft"] = "# Title\n\nBody"
        state["audit_dir"] = str(tmp_path / "audit")

        result = finalize(state)

        assert result.get("error_message", "") != ""

    def test_returns_error_for_missing_issue_number(self, tmp_path):
        """Test error when issue_number is missing for LLD."""
        from assemblyzero.workflows.requirements.nodes.finalize import finalize
        from assemblyzero.workflows.requirements.state import create_initial_state

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=0,  # Missing
        )
        state["current_draft"] = "# LLD"
        state["lld_status"] = "APPROVED"

        result = finalize(state)

        assert result.get("error_message", "") != ""

    def test_returns_error_for_empty_title(self, tmp_path):
        """Test error when issue title cannot be parsed."""
        from assemblyzero.workflows.requirements.nodes.finalize import finalize
        from assemblyzero.workflows.requirements.state import create_initial_state

        state = create_initial_state(
            workflow_type="issue",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            brief_file="brief.md",
        )
        state["current_draft"] = "No title here, just body"  # No # heading
        state["audit_dir"] = str(tmp_path / "audit")

        result = finalize(state)

        assert result.get("error_message", "") != ""

    @patch("subprocess.run")
    def test_handles_gh_timeout(self, mock_run, tmp_path):
        """Test handling of gh CLI timeout."""
        import subprocess
        from assemblyzero.workflows.requirements.nodes.finalize import finalize
        from assemblyzero.workflows.requirements.state import create_initial_state

        mock_run.side_effect = subprocess.TimeoutExpired("gh", 30)

        state = create_initial_state(
            workflow_type="issue",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            brief_file="brief.md",
        )
        state["current_draft"] = "# Title\n\nBody"
        state["audit_dir"] = str(tmp_path / "audit")

        result = finalize(state)

        assert "timeout" in result.get("error_message", "").lower()

    @patch("subprocess.run")
    def test_handles_gh_not_found(self, mock_run, tmp_path):
        """Test handling when gh CLI is not installed."""
        from assemblyzero.workflows.requirements.nodes.finalize import finalize
        from assemblyzero.workflows.requirements.state import create_initial_state

        mock_run.side_effect = FileNotFoundError("gh not found")

        state = create_initial_state(
            workflow_type="issue",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            brief_file="brief.md",
        )
        state["current_draft"] = "# Title\n\nBody"
        state["audit_dir"] = str(tmp_path / "audit")

        result = finalize(state)

        assert "gh" in result.get("error_message", "").lower()

    def test_returns_state_unchanged_for_non_lld_workflow(self, tmp_path):
        """Test _save_lld_file returns state unchanged for non-LLD workflow."""
        from assemblyzero.workflows.requirements.nodes.finalize import _save_lld_file

        state = {
            "workflow_type": "issue",
            "current_draft": "# Draft",
        }

        result = _save_lld_file(state)

        assert result == state

    def test_returns_state_unchanged_for_empty_draft(self, tmp_path):
        """Test _save_lld_file returns state unchanged when draft is empty."""
        from assemblyzero.workflows.requirements.nodes.finalize import _save_lld_file

        state = {
            "workflow_type": "lld",
            "issue_number": 42,
            "current_draft": "",
            "target_repo": str(tmp_path),
        }

        result = _save_lld_file(state)

        assert result.get("final_lld_path") is None

    @patch("assemblyzero.workflows.requirements.nodes.finalize.setup_lld_worktree")
    @patch("assemblyzero.workflows.requirements.nodes.finalize.commit_and_pr")
    @patch("assemblyzero.workflows.requirements.nodes.finalize._mirror_to_worktree")
    def test_commit_lld_dispatches_to_pr_path(
        self, mock_mirror, mock_commit_and_pr, mock_setup, tmp_path
    ):
        """LLD workflow now flows through worktree+PR. Closes #1459."""
        from assemblyzero.workflows.requirements.nodes.finalize import _commit_and_push_files

        mock_setup.return_value = (tmp_path / "wt", "42-lld")
        mock_mirror.return_value = ["mirrored/file1.md"]
        mock_commit_and_pr.return_value = ("abc123", "https://example.com/pr/1")

        state = {
            "created_files": ["file1.md"],
            "workflow_type": "lld",
            "target_repo": str(tmp_path),
            "issue_number": 42,
            "base_branch": "main",
        }

        result = _commit_and_push_files(state)

        mock_setup.assert_called_once()
        mock_commit_and_pr.assert_called_once()
        assert mock_commit_and_pr.call_args.kwargs["base_branch"] == "main"
        assert result.get("commit_sha") == "abc123"
        assert result.get("final_lld_pr_url") == "https://example.com/pr/1"

    @patch("assemblyzero.workflows.requirements.nodes.finalize.commit_and_push")
    def test_commit_issue_workflow_uses_legacy_push(self, mock_commit, tmp_path):
        """Issue workflow keeps the legacy direct-push behavior (no PR).
        Closes #1459 — only the LLD path was rewired."""
        from assemblyzero.workflows.requirements.nodes.finalize import _commit_and_push_files

        mock_commit.return_value = "abc123"

        state = {
            "created_files": ["file1.md"],
            "workflow_type": "issue",
            "target_repo": str(tmp_path),
            "slug": "my-feature",
        }

        result = _commit_and_push_files(state)

        assert result.get("commit_sha") == "abc123"
        mock_commit.assert_called_once()

    @patch("assemblyzero.workflows.requirements.nodes.finalize.setup_lld_worktree")
    @patch("assemblyzero.workflows.requirements.nodes.finalize.commit_and_pr")
    @patch("assemblyzero.workflows.requirements.nodes.finalize._mirror_to_worktree")
    def test_commit_lld_error_logged(
        self, mock_mirror, mock_commit_and_pr, mock_setup, tmp_path
    ):
        """LLD-path PR failure is logged but doesn't fail the workflow."""
        from assemblyzero.workflows.requirements.nodes.finalize import _commit_and_push_files
        from assemblyzero.workflows.requirements.git_operations import GitOperationError

        mock_setup.return_value = (tmp_path / "wt", "42-lld")
        mock_mirror.return_value = ["mirrored/file1.md"]
        mock_commit_and_pr.side_effect = GitOperationError("pr failed")

        state = {
            "created_files": ["file1.md"],
            "workflow_type": "lld",
            "target_repo": str(tmp_path),
            "issue_number": 42,
            "base_branch": "main",
        }

        result = _commit_and_push_files(state)

        assert "pr failed" in result.get("commit_error", "")

    @patch("assemblyzero.workflows.requirements.nodes.finalize.setup_lld_worktree")
    @patch("assemblyzero.workflows.requirements.nodes.finalize.commit_and_pr")
    @patch("assemblyzero.workflows.requirements.nodes.finalize._mirror_to_worktree")
    def test_commit_lld_threads_attempt_branch_as_pr_base(
        self, mock_mirror, mock_commit_and_pr, mock_setup, tmp_path
    ):
        """#1754 attempt-branch model: state's base_branch reaches
        commit_and_pr so the LLD PR targets the attempt branch."""
        from assemblyzero.workflows.requirements.nodes.finalize import _commit_and_push_files

        mock_setup.return_value = (tmp_path / "wt", "42-lld")
        mock_mirror.return_value = ["mirrored/file1.md"]
        mock_commit_and_pr.return_value = ("abc123", "https://example.com/pr/1")

        state = {
            "created_files": ["file1.md"],
            "workflow_type": "lld",
            "target_repo": str(tmp_path),
            "issue_number": 42,
            "base_branch": "speedrun-attempt-1",
        }

        _commit_and_push_files(state)

        assert (
            mock_commit_and_pr.call_args.kwargs["base_branch"]
            == "speedrun-attempt-1"
        )

    @patch("assemblyzero.workflows.requirements.nodes.finalize.current_branch")
    @patch("assemblyzero.workflows.requirements.nodes.finalize.setup_lld_worktree")
    @patch("assemblyzero.workflows.requirements.nodes.finalize.commit_and_pr")
    @patch("assemblyzero.workflows.requirements.nodes.finalize._mirror_to_worktree")
    def test_commit_lld_detects_base_when_state_lacks_it(
        self, mock_mirror, mock_commit_and_pr, mock_setup, mock_branch, tmp_path
    ):
        """Callers that predate the base_branch state key (e.g. the
        orchestrator's partial invoke dict) get detect-at-use from the
        target repo — never a silent main fallback. #1754."""
        from assemblyzero.workflows.requirements.nodes.finalize import _commit_and_push_files

        mock_branch.return_value = "speedrun-attempt-2"
        mock_setup.return_value = (tmp_path / "wt", "42-lld")
        mock_mirror.return_value = ["mirrored/file1.md"]
        mock_commit_and_pr.return_value = ("abc123", "https://example.com/pr/1")

        state = {
            "created_files": ["file1.md"],
            "workflow_type": "lld",
            "target_repo": str(tmp_path),
            "issue_number": 42,
        }

        _commit_and_push_files(state)

        mock_branch.assert_called_once_with(str(tmp_path))
        assert (
            mock_commit_and_pr.call_args.kwargs["base_branch"]
            == "speedrun-attempt-2"
        )

    @patch("assemblyzero.workflows.requirements.nodes.finalize.current_branch")
    def test_commit_lld_base_detection_failure_logged_not_raised(
        self, mock_branch, tmp_path
    ):
        """Detached HEAD (or git failure) during detect-at-use is logged
        as commit_error — refusing beats silently PRing against main."""
        from assemblyzero.utils.git import GitBranchError
        from assemblyzero.workflows.requirements.nodes.finalize import _commit_and_push_files

        mock_branch.side_effect = GitBranchError("detached HEAD")

        state = {
            "created_files": ["file1.md"],
            "workflow_type": "lld",
            "target_repo": str(tmp_path),
            "issue_number": 42,
        }

        result = _commit_and_push_files(state)

        assert "detached HEAD" in result.get("commit_error", "")


class TestFinalLldPrUrlDeclared:
    """#1778: the PR URL key must be DECLARED in the state schema or
    LangGraph strips it and the orchestrator's cleanup never merges the
    LLD PR (fourth member of the undeclared-key family: #1757, #1770)."""

    def test_declared_in_state_schema(self):
        from assemblyzero.workflows.requirements.state import (
            RequirementsWorkflowState,
        )
        assert "final_lld_pr_url" in RequirementsWorkflowState.__annotations__

    def test_initialized_empty_for_lld_workflow(self):
        from assemblyzero.workflows.requirements.state import create_initial_state

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root="/az",
            target_repo="/target",
            issue_number=7,
        )
        assert state["final_lld_pr_url"] == ""


@pytest.mark.usefixtures("write_root_is_target")
class TestFinalizeLineageFiles:
    """Tests for lineage files being excluded from created_files.

    Closes #1458: requirements workflow committed entire lineage subtree to
    target main on every run, producing per-run churn. Lineage is workflow
    audit data; it stays on-disk in docs/lineage/ and target repos gitignore
    that path. Supersedes #241 (which originally added the unwanted commit).
    """

    @pytest.mark.usefixtures("landing_is_out_of_scope")
    def test_finalize_excludes_lineage_files_from_created_files(self, tmp_path):
        """Finalize must not enumerate lineage files into created_files."""
        from assemblyzero.workflows.requirements.nodes.finalize import finalize
        from assemblyzero.workflows.requirements.state import create_initial_state

        target_repo = tmp_path / "repo"
        target_repo.mkdir()

        audit_dir = target_repo / "docs" / "lineage" / "active" / "42-lld"
        audit_dir.mkdir(parents=True)
        (audit_dir / "001-issue.md").write_text("# Issue content")
        (audit_dir / "002-draft.md").write_text("# Draft content")
        (audit_dir / "003-verdict.md").write_text("# Verdict content")

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path / "assemblyzero"),
            target_repo=str(target_repo),
            issue_number=42,
        )
        state["current_draft"] = "# LLD Content"
        state["issue_title"] = "Add Feature"
        state["lld_status"] = "APPROVED"
        state["audit_dir"] = str(audit_dir)

        result = finalize(state)

        assert result.get("error_message", "") == ""

        created_files = result.get("created_files", [])
        # Match the lineage directory segment, not the substring "lineage"
        # (pytest tmp_path embeds the test name, which contains "lineage").
        lineage_segments = (
            str(Path("docs") / "lineage" / "active"),
            str(Path("docs") / "lineage" / "done"),
        )
        lineage_files = [
            f for f in created_files
            if any(seg in f for seg in lineage_segments)
        ]
        assert lineage_files == [], (
            f"Lineage files must not be in created_files; got {lineage_files}"
        )

    def test_finalize_created_files_contains_only_lld_and_status(self, tmp_path):
        """Only the LLD file and lld-status.json belong in created_files."""
        from assemblyzero.workflows.requirements.nodes.finalize import finalize
        from assemblyzero.workflows.requirements.state import create_initial_state

        target_repo = tmp_path / "repo"
        target_repo.mkdir()

        audit_dir = target_repo / "docs" / "lineage" / "active" / "99-lld"
        audit_dir.mkdir(parents=True)
        for filename in [
            "001-issue.md",
            "002-draft.md",
            "003-verdict.md",
            "004-draft.md",
            "005-verdict.md",
        ]:
            (audit_dir / filename).write_text(f"# {filename}")

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path / "assemblyzero"),
            target_repo=str(target_repo),
            issue_number=99,
        )
        state["current_draft"] = "# LLD Content"
        state["issue_title"] = "Feature"
        state["lld_status"] = "APPROVED"
        state["audit_dir"] = str(audit_dir)

        result = finalize(state)

        created_files = result.get("created_files", [])
        lineage_segments = (
            str(Path("docs") / "lineage" / "active"),
            str(Path("docs") / "lineage" / "done"),
        )
        non_durable = [
            f for f in created_files
            if any(seg in f for seg in lineage_segments)
            or f.endswith(".md.bak")
        ]
        assert non_durable == [], (
            f"Only durable files belong in created_files; got non-durable {non_durable}"
        )
        assert any("LLD-099.md" in f for f in created_files), (
            f"LLD file must be in created_files; got {created_files}"
        )

    @patch("assemblyzero.workflows.requirements.nodes.finalize._commit_and_push_files")
    def test_finalize_skips_commit_on_revise_lld_verdict(self, mock_commit, tmp_path):
        """REVISE-verdict LLDs must not commit to target main. Closes #1456."""
        from assemblyzero.workflows.requirements.nodes.finalize import finalize
        from assemblyzero.workflows.requirements.state import create_initial_state

        target_repo = tmp_path / "repo"
        target_repo.mkdir()

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path / "assemblyzero"),
            target_repo=str(target_repo),
            issue_number=42,
        )
        state["current_draft"] = "# LLD Content"
        state["issue_title"] = "Add Feature"
        state["lld_status"] = "REVISE"
        state["audit_dir"] = str(target_repo / "audit")
        Path(state["audit_dir"]).mkdir()

        result = finalize(state)

        mock_commit.assert_not_called()
        # #3585: and it halts, naming the verdict, instead of ending quietly.
        assert "'REVISE', not APPROVED" in result["error_message"]

    @patch("assemblyzero.workflows.requirements.nodes.finalize._commit_and_push_files")
    def test_finalize_commits_on_approved_lld_verdict(self, mock_commit, tmp_path):
        """APPROVED-verdict LLDs commit. Closes #1456 positive case."""
        from assemblyzero.workflows.requirements.nodes.finalize import finalize
        from assemblyzero.workflows.requirements.state import create_initial_state

        mock_commit.side_effect = lambda s: s

        target_repo = tmp_path / "repo"
        target_repo.mkdir()

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path / "assemblyzero"),
            target_repo=str(target_repo),
            issue_number=42,
        )
        state["current_draft"] = "# LLD Content"
        state["issue_title"] = "Add Feature"
        state["lld_status"] = "APPROVED"
        state["audit_dir"] = str(Path(state["target_repo"]) / "docs" / "lineage" / "active" / "run")
        # #3585: finalize halts without the run's audit_dir.
        Path(state["audit_dir"]).mkdir(parents=True)

        finalize(state)

        mock_commit.assert_called_once()

    @patch("assemblyzero.workflows.requirements.nodes.finalize._commit_and_push_files")
    @patch("assemblyzero.workflows.requirements.nodes.finalize.move_lineage_to_done")
    def test_finalize_moves_to_done_before_commit(
        self, mock_move, mock_commit, tmp_path
    ):
        """Move-to-done runs BEFORE the commit so post-commit working-tree
        mutation doesn't leave the target repo dirty. Closes #1457."""
        from assemblyzero.workflows.requirements.nodes.finalize import finalize
        from assemblyzero.workflows.requirements.state import create_initial_state

        mock_commit.side_effect = lambda s: s
        call_order: list[str] = []
        mock_move.side_effect = lambda *a, **kw: call_order.append("move")
        mock_commit.side_effect = lambda s: (call_order.append("commit") or s)

        target_repo = tmp_path / "repo"
        target_repo.mkdir()
        audit_dir = target_repo / "docs" / "lineage" / "active" / "77-lld"
        audit_dir.mkdir(parents=True)

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path / "assemblyzero"),
            target_repo=str(target_repo),
            issue_number=77,
        )
        state["current_draft"] = "# LLD Content"
        state["issue_title"] = "Feature"
        state["lld_status"] = "APPROVED"
        state["audit_dir"] = str(audit_dir)

        finalize(state)

        assert call_order == ["move", "commit"], (
            f"Expected move-before-commit, got: {call_order}"
        )

    @pytest.mark.usefixtures("landing_is_out_of_scope")
    def test_finalize_handles_empty_audit_dir(self, tmp_path):
        """Should handle case where audit_dir exists but is empty."""
        from assemblyzero.workflows.requirements.nodes.finalize import finalize
        from assemblyzero.workflows.requirements.state import create_initial_state

        target_repo = tmp_path / "repo"
        target_repo.mkdir()

        # Create empty audit directory
        audit_dir = target_repo / "docs" / "lineage" / "active" / "50-lld"
        audit_dir.mkdir(parents=True)

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path / "assemblyzero"),
            target_repo=str(target_repo),
            issue_number=50,
        )
        state["current_draft"] = "# LLD Content"
        state["issue_title"] = "Feature"
        state["lld_status"] = "APPROVED"
        state["audit_dir"] = str(audit_dir)

        result = finalize(state)

        # Should succeed even with empty audit_dir
        assert result.get("error_message", "") == ""
        # Should at least have the LLD file
        created_files = result.get("created_files", [])
        assert len(created_files) >= 1

    def test_finalize_halts_on_a_nonexistent_audit_dir(self, tmp_path):
        """#3585: an audit_dir that does not exist halts finalize before the
        LLD is written. It used to save the LLD and skip the lineage without a
        word."""
        from assemblyzero.workflows.requirements.nodes.finalize import finalize
        from assemblyzero.workflows.requirements.state import create_initial_state

        target_repo = tmp_path / "repo"
        target_repo.mkdir()

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path / "assemblyzero"),
            target_repo=str(target_repo),
            issue_number=77,
        )
        state["current_draft"] = "# LLD Content"
        state["issue_title"] = "Feature"
        state["lld_status"] = "APPROVED"
        state["audit_dir"] = str(target_repo / "nonexistent" / "77-lld")

        result = finalize(state)

        assert "does not exist" in result["error_message"]
        assert not (target_repo / "docs" / "lld" / "active" / "LLD-077.md").exists()


class TestLoadInputRetryLogic:
    """Tests for load_input retry and error handling."""

    @patch("subprocess.run")
    def test_returns_error_for_missing_issue_number(self, mock_run, tmp_path):
        """Test error when issue_number is 0 or missing."""
        from assemblyzero.workflows.requirements.nodes.load_input import load_input
        from assemblyzero.workflows.requirements.state import create_initial_state

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=0,
        )

        result = load_input(state)

        assert "issue" in result.get("error_message", "").lower()

    @patch("subprocess.run")
    def test_handles_gh_nonzero_return(self, mock_run, tmp_path):
        """Test handling of gh CLI non-zero return code."""
        from assemblyzero.workflows.requirements.nodes.load_input import load_input
        from assemblyzero.workflows.requirements.state import create_initial_state

        mock_run.return_value = Mock(
            returncode=1,
            stdout="",
            stderr="Issue not found",
        )

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=9999,
        )

        result = load_input(state)

        assert "not found" in result.get("error_message", "").lower()

    @patch("subprocess.run")
    @patch("time.sleep")
    def test_handles_empty_response_with_retry(self, mock_sleep, mock_run, tmp_path):
        """Test retry logic for empty gh CLI response."""
        from assemblyzero.workflows.requirements.nodes.load_input import load_input
        from assemblyzero.workflows.requirements.state import create_initial_state

        # First two calls return empty, third succeeds. #3585: the fourth is
        # the provenance lookup, which halts N0 when git cannot answer (the
        # list ran out there and was swallowed as "unknown/unknown").
        mock_run.side_effect = [
            Mock(returncode=0, stdout=""),
            Mock(returncode=0, stdout=""),
            Mock(returncode=0, stdout='{"title": "Test", "body": "Body"}'),
            Mock(returncode=0, stdout="https://github.com/o/r.git\n", stderr=""),
        ]

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
        )

        result = load_input(state)

        assert result.get("issue_title") == "Test"
        assert mock_sleep.call_count == 2

    @patch("subprocess.run")
    @patch("time.sleep")
    def test_handles_timeout_with_retry(self, mock_sleep, mock_run, tmp_path):
        """Test retry logic for gh CLI timeout."""
        import subprocess
        from assemblyzero.workflows.requirements.nodes.load_input import load_input
        from assemblyzero.workflows.requirements.state import create_initial_state

        # First call times out, second succeeds; #3585: the third is the
        # provenance lookup.
        mock_run.side_effect = [
            subprocess.TimeoutExpired("gh", 30),
            Mock(returncode=0, stdout='{"title": "Test", "body": "Body"}'),
            Mock(returncode=0, stdout="https://github.com/o/r.git\n", stderr=""),
        ]

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
        )

        result = load_input(state)

        assert result.get("issue_title") == "Test"

    @patch("subprocess.run")
    @patch("time.sleep")
    def test_exhausted_retries_return_error(self, mock_sleep, mock_run, tmp_path):
        """Test error returned when all retries exhausted."""
        import subprocess
        from assemblyzero.workflows.requirements.nodes.load_input import load_input
        from assemblyzero.workflows.requirements.state import create_initial_state

        mock_run.side_effect = subprocess.TimeoutExpired("gh", 30)

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
        )

        result = load_input(state)

        assert "timeout" in result.get("error_message", "").lower()

    @patch("subprocess.run")
    def test_handles_json_decode_error(self, mock_run, tmp_path):
        """Test handling of invalid JSON response."""
        from assemblyzero.workflows.requirements.nodes.load_input import load_input
        from assemblyzero.workflows.requirements.state import create_initial_state

        mock_run.return_value = Mock(
            returncode=0,
            stdout="not valid json",
        )

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
        )

        result = load_input(state)

        assert "parse" in result.get("error_message", "").lower() or "json" in result.get("error_message", "").lower()

    def test_relative_brief_path_resolution(self, tmp_path):
        """Test that relative brief paths are resolved relative to target_repo."""
        from assemblyzero.workflows.requirements.nodes.load_input import load_input
        from assemblyzero.workflows.requirements.state import create_initial_state

        # Create brief file in subdirectory
        ideas_dir = tmp_path / "ideas"
        ideas_dir.mkdir()
        brief_file = ideas_dir / "feature.md"
        brief_file.write_text("# Feature Brief")

        state = create_initial_state(
            workflow_type="issue",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            brief_file="ideas/feature.md",  # Relative path
        )

        result = load_input(state)

        assert result.get("error_message", "") == ""
        assert "Feature Brief" in result.get("brief_content", "")

    def test_read_brief_oserror(self, tmp_path):
        """Test handling of OSError when reading brief file."""
        from assemblyzero.workflows.requirements.nodes.load_input import _load_brief

        # Create a directory with the same name as the brief file
        brief_path = tmp_path / "brief.md"
        brief_path.mkdir()  # This is a directory, not a file

        state = {
            "brief_file": str(brief_path),
            "target_repo": str(tmp_path),
        }

        result = _load_brief(state)

        assert "read" in result.get("error_message", "").lower() or "failed" in result.get("error_message", "").lower()


class TestReviewNodeCoverage:
    """Additional tests for review node to increase coverage."""

    @patch("assemblyzero.workflows.requirements.nodes.review.get_provider")
    def test_mock_mode_uses_mock_provider(self, mock_get_provider, tmp_path):
        """Test that mock mode uses mock:review provider."""
        from assemblyzero.workflows.requirements.nodes.review import review
        from assemblyzero.workflows.requirements.state import create_initial_state
        import json as _json

        mock_provider = Mock()
        mock_provider.invoke.return_value = Mock(
            success=True,
            response=_json.dumps({"verdict": "APPROVED", "rationale": "", "feedback_items": [], "open_questions": []}),
            error_message=None,
            input_tokens=0,
            output_tokens=0,
        )
        mock_get_provider.return_value = mock_provider

        prompt_dir = tmp_path / "docs" / "skills"
        prompt_dir.mkdir(parents=True)
        (prompt_dir / "0702c-LLD-Review-Prompt.md").write_text("# Prompt")

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
            mock_mode=True,
        )
        state["current_draft"] = "# Draft"
        state["audit_dir"] = str(tmp_path / "audit")
        Path(state["audit_dir"]).mkdir(parents=True)

        review(state)

        mock_get_provider.assert_called_with("mock:review", effort="max")

    @patch("assemblyzero.workflows.requirements.nodes.review.get_provider")
    def test_handles_invalid_reviewer(self, mock_get_provider, tmp_path):
        """Test handling of invalid reviewer configuration."""
        from assemblyzero.workflows.requirements.nodes.review import review
        from assemblyzero.workflows.requirements.state import create_initial_state

        mock_get_provider.side_effect = ValueError("Unknown provider: invalid")

        prompt_dir = tmp_path / "docs" / "skills"
        prompt_dir.mkdir(parents=True)
        (prompt_dir / "0702c-LLD-Review-Prompt.md").write_text("# Prompt")

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
        )
        state["current_draft"] = "# Draft"
        state["config_reviewer"] = "invalid:provider"
        # #3585: N3 checks the audit_dir first.
        state["audit_dir"] = str(tmp_path / "audit")
        Path(state["audit_dir"]).mkdir()

        result = review(state)

        assert "invalid" in result.get("error_message", "").lower()

    @patch("assemblyzero.workflows.requirements.nodes.review.get_provider")
    def test_reviewer_failure_halts_with_the_providers_cause(self, mock_get_provider, tmp_path):
        """#3585: a failed reviewer call halts with the provider's own error.
        It used to be parsed as an unreadable answer, re-asked, and reported
        as a rejected contract, which dropped the cause."""
        from assemblyzero.workflows.requirements.nodes.review import review
        from assemblyzero.workflows.requirements.state import create_initial_state

        mock_provider = Mock()
        mock_provider.invoke.return_value = Mock(
            success=False,
            response="",
            error_message="API error",
        )
        mock_get_provider.return_value = mock_provider

        prompt_dir = tmp_path / "docs" / "skills"
        prompt_dir.mkdir(parents=True)
        (prompt_dir / "0702c-LLD-Review-Prompt.md").write_text("# Prompt")

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
        )
        state["current_draft"] = "# Draft"
        state["audit_dir"] = str(tmp_path / "audit")
        Path(state["audit_dir"]).mkdir(parents=True)

        result = review(state)

        assert "API error" in result.get("error_message", "")
        assert "gave no verdict" in result.get("error_message", "")
        assert "lld_status" not in result
        assert mock_provider.invoke.call_count == 1

    @patch("assemblyzero.workflows.requirements.nodes.review.get_provider")
    def test_verdict_path_none_when_audit_dir_missing(self, mock_get_provider, tmp_path):
        """Test verdict_path is None when audit_dir doesn't exist."""
        from assemblyzero.workflows.requirements.nodes.review import review
        from assemblyzero.workflows.requirements.state import create_initial_state
        import json as _json

        mock_provider = Mock()
        mock_provider.invoke.return_value = Mock(
            success=True,
            response=_json.dumps({"verdict": "APPROVED", "rationale": "", "feedback_items": [], "open_questions": []}),
            error_message=None,
            input_tokens=0,
            output_tokens=0,
        )
        mock_get_provider.return_value = mock_provider

        prompt_dir = tmp_path / "docs" / "skills"
        prompt_dir.mkdir(parents=True)
        (prompt_dir / "0702c-LLD-Review-Prompt.md").write_text("# Prompt")

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
        )
        state["current_draft"] = "# Draft"
        state["audit_dir"] = str(tmp_path / "nonexistent" / "audit")

        result = review(state)

        assert result.get("current_verdict_path", "") == ""

    @patch("assemblyzero.workflows.requirements.nodes.review.get_provider")
    def test_discuss_checkbox_maps_to_blocked(self, mock_get_provider, tmp_path):
        """Test [x] DISCUSS checkbox maps to BLOCKED status."""
        from assemblyzero.workflows.requirements.nodes.review import review
        from assemblyzero.workflows.requirements.state import create_initial_state
        import json as _json

        mock_provider = Mock()
        mock_provider.invoke.return_value = Mock(
            success=True,
            response=_json.dumps({"verdict": "DISCUSS", "rationale": "Need clarification on requirements", "feedback_items": ["Need clarification on requirements"], "open_questions": []}),
            error_message=None,
            input_tokens=0,
            output_tokens=0,
        )
        mock_get_provider.return_value = mock_provider

        prompt_dir = tmp_path / "docs" / "skills"
        prompt_dir.mkdir(parents=True)
        (prompt_dir / "0702c-LLD-Review-Prompt.md").write_text("# Prompt")

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
        )
        state["current_draft"] = "# Draft"
        state["audit_dir"] = str(tmp_path / "audit")
        Path(state["audit_dir"]).mkdir(parents=True)

        result = review(state)

        assert result.get("lld_status") == "BLOCKED"

    @patch("assemblyzero.workflows.requirements.nodes.review.get_provider")
    def test_revise_checkbox_maps_to_blocked(self, mock_get_provider, tmp_path):
        """Test [x] REVISE checkbox maps to BLOCKED status."""
        from assemblyzero.workflows.requirements.nodes.review import review
        from assemblyzero.workflows.requirements.state import create_initial_state
        import json as _json

        mock_provider = Mock()
        mock_provider.invoke.return_value = Mock(
            success=True,
            # #3585: a REVISE carries its Tier 1 section, or N3 halts.
            response=_json.dumps({"verdict": "REVISE", "rationale": "## Tier 1: BLOCKING Issues\n- [ ] Missing error handling section\n## Tier 2: HIGH PRIORITY\n", "feedback_items": ["Missing error handling section"], "open_questions": []}),
            error_message=None,
            input_tokens=0,
            output_tokens=0,
        )
        mock_get_provider.return_value = mock_provider

        prompt_dir = tmp_path / "docs" / "skills"
        prompt_dir.mkdir(parents=True)
        (prompt_dir / "0702c-LLD-Review-Prompt.md").write_text("# Prompt")

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
        )
        state["current_draft"] = "# Draft"
        state["audit_dir"] = str(tmp_path / "audit")
        Path(state["audit_dir"]).mkdir(parents=True)

        result = review(state)

        assert result.get("lld_status") == "BLOCKED"

    @patch("assemblyzero.workflows.requirements.nodes.review.get_provider")
    def test_unknown_verdict_is_llm_format_error(self, mock_get_provider, tmp_path):
        """No extractable verdict -> honest error, not synthesized BLOCKED (#1766)."""
        from assemblyzero.workflows.requirements.nodes.review import review
        from assemblyzero.workflows.requirements.state import create_initial_state

        mock_provider = Mock()
        mock_provider.invoke.return_value = Mock(
            success=True,
            response="Some random response without clear verdict markers",
            error_message=None,
            input_tokens=0,
            output_tokens=0,
        )
        mock_get_provider.return_value = mock_provider

        prompt_dir = tmp_path / "docs" / "skills"
        prompt_dir.mkdir(parents=True)
        (prompt_dir / "0702c-LLD-Review-Prompt.md").write_text("# Prompt")

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
        )
        state["current_draft"] = "# Draft"
        state["audit_dir"] = str(tmp_path / "audit")
        Path(state["audit_dir"]).mkdir(parents=True)

        result = review(state)

        # #1766 → standard 0028: no schema-valid verdict -> honest rejection,
        # no synthesized BLOCKED.
        assert "rejected" in result.get("error_message", "")
        assert "lld_status" not in result


class TestGenerateDraftNodeCoverage:
    """Additional tests for generate_draft node coverage."""

    @patch("assemblyzero.workflows.requirements.nodes.generate_draft.get_provider")
    def test_mock_mode_uses_mock_provider(self, mock_get_provider, tmp_path):
        """Test that mock mode uses mock:draft provider."""
        from assemblyzero.workflows.requirements.nodes.generate_draft import generate_draft
        from assemblyzero.workflows.requirements.state import create_initial_state

        mock_provider = Mock()
        mock_provider.invoke.return_value = Mock(
            success=True,
            response="# Draft",
            error_message=None,
            input_tokens=0,
            output_tokens=0,
        )
        mock_get_provider.return_value = mock_provider

        template_dir = tmp_path / "docs" / "templates"
        template_dir.mkdir(parents=True)
        (template_dir / "0101-issue-template.md").write_text("# Template")

        state = create_initial_state(
            workflow_type="issue",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            brief_file="brief.md",
            mock_mode=True,
        )
        state["brief_content"] = "# Brief"
        state["audit_dir"] = str(tmp_path / "audit")
        Path(state["audit_dir"]).mkdir(parents=True)

        generate_draft(state)

        # #3563: the seat's effort rides along (create_initial_state's "max").
        mock_get_provider.assert_called_with("mock:draft", effort="max")

    @patch("assemblyzero.workflows.requirements.nodes.generate_draft.get_provider")
    def test_handles_invalid_drafter(self, mock_get_provider, tmp_path):
        """Test handling of invalid drafter configuration."""
        from assemblyzero.workflows.requirements.nodes.generate_draft import generate_draft
        from assemblyzero.workflows.requirements.state import create_initial_state

        mock_get_provider.side_effect = ValueError("Unknown provider")

        template_dir = tmp_path / "docs" / "templates"
        template_dir.mkdir(parents=True)
        (template_dir / "0101-issue-template.md").write_text("# Template")

        state = create_initial_state(
            workflow_type="issue",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            brief_file="brief.md",
        )
        state["brief_content"] = "# Brief"
        state["config_drafter"] = "invalid:provider"
        # #3585: N1 checks the audit_dir first.
        state["audit_dir"] = str(tmp_path / "audit")
        Path(state["audit_dir"]).mkdir()

        result = generate_draft(state)

        assert "invalid" in result.get("error_message", "").lower()

    @patch("assemblyzero.workflows.requirements.nodes.generate_draft.get_provider")
    def test_a_missing_audit_dir_halts_before_the_drafter_runs(self, mock_get_provider, tmp_path):
        """#3585: an audit_dir that does not exist halts N1. It used to draft
        and leave current_draft_path empty, recording nothing."""
        from assemblyzero.workflows.requirements.nodes.generate_draft import generate_draft
        from assemblyzero.workflows.requirements.state import create_initial_state

        mock_provider = Mock()
        mock_provider.invoke.return_value = Mock(
            success=True,
            response="# Draft",
            error_message=None,
            input_tokens=0,
            output_tokens=0,
        )
        mock_get_provider.return_value = mock_provider

        template_dir = tmp_path / "docs" / "templates"
        template_dir.mkdir(parents=True)
        (template_dir / "0101-issue-template.md").write_text("# Template")

        state = create_initial_state(
            workflow_type="issue",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            brief_file="brief.md",
        )
        state["brief_content"] = "# Brief"
        state["audit_dir"] = str(tmp_path / "nonexistent" / "audit")

        result = generate_draft(state)

        assert "does not exist" in result["error_message"]
        mock_provider.invoke.assert_not_called()

    @patch("assemblyzero.workflows.requirements.nodes.generate_draft.get_provider")
    def test_lld_with_context_content(self, mock_get_provider, tmp_path):
        """Test LLD draft generation includes context content."""
        from assemblyzero.workflows.requirements.nodes.generate_draft import generate_draft
        from assemblyzero.workflows.requirements.state import create_initial_state

        mock_provider = Mock()
        mock_provider.invoke.return_value = Mock(
            success=True,
            response="# LLD Draft",
            error_message=None,
            input_tokens=0,
            output_tokens=0,
        )
        mock_get_provider.return_value = mock_provider

        template_dir = tmp_path / "docs" / "templates"
        template_dir.mkdir(parents=True)
        (template_dir / "0102-feature-lld-template.md").write_text("# Template")

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
        )
        state["issue_title"] = "Test Feature"
        state["issue_body"] = "## Requirements"
        state["context_content"] = "## Existing Code\n\ndef foo(): pass"
        state["audit_dir"] = str(tmp_path / "audit")
        Path(state["audit_dir"]).mkdir(parents=True)

        generate_draft(state)

        # Verify context is included in prompt
        call_args = mock_provider.invoke.call_args
        content_arg = call_args.kwargs.get("content", "") or call_args[1].get("content", "")
        assert "Context" in content_arg or "Existing Code" in content_arg

    @patch("assemblyzero.workflows.requirements.nodes.generate_draft.get_provider")
    def test_revision_with_user_feedback(self, mock_get_provider, tmp_path):
        """Test revision mode includes user feedback."""
        from assemblyzero.workflows.requirements.nodes.generate_draft import generate_draft
        from assemblyzero.workflows.requirements.state import create_initial_state

        mock_provider = Mock()
        mock_provider.invoke.return_value = Mock(
            success=True,
            response="# Revised Draft",
            error_message=None,
            input_tokens=0,
            output_tokens=0,
        )
        mock_get_provider.return_value = mock_provider

        template_dir = tmp_path / "docs" / "templates"
        template_dir.mkdir(parents=True)
        (template_dir / "0101-issue-template.md").write_text("# Template")

        state = create_initial_state(
            workflow_type="issue",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            brief_file="brief.md",
        )
        state["brief_content"] = "# Brief"
        state["current_draft"] = "# Old Draft"
        state["verdict_history"] = ["BLOCKED: Missing tests"]
        state["user_feedback"] = "Please add error handling section"
        state["audit_dir"] = str(tmp_path / "audit")
        Path(state["audit_dir"]).mkdir(parents=True)

        generate_draft(state)

        # Verify user feedback is included in prompt
        call_args = mock_provider.invoke.call_args
        content_arg = call_args.kwargs.get("content", "") or call_args[1].get("content", "")
        assert "error handling" in content_arg.lower()


class TestFinalizeIssueNumberParsing:
    """Tests for issue number parsing in finalize."""

    @patch("subprocess.run")
    def test_halts_on_invalid_issue_number_in_url(self, mock_run, tmp_path):
        """#3585: a filed URL with no issue number halts, naming the URL. It
        used to succeed with filed_issue_number 0."""
        from assemblyzero.workflows.requirements.nodes.finalize import finalize
        from assemblyzero.workflows.requirements.state import create_initial_state

        # URL with non-numeric issue number
        mock_run.return_value = Mock(
            returncode=0,
            stdout="https://github.com/user/repo/issues/not-a-number",
        )

        state = create_initial_state(
            workflow_type="issue",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            brief_file="brief.md",
        )
        state["current_draft"] = "# Title\n\nBody"
        state["audit_dir"] = str(tmp_path / "audit")
        Path(state["audit_dir"]).mkdir(parents=True)

        result = finalize(state)

        assert "issues/not-a-number" in result["error_message"]
        assert result.get("filed_issue_number") == 0


class TestLoadInputEmptyResponseExhaustsRetries:
    """Tests for empty response exhausting retries."""

    @patch("subprocess.run")
    @patch("time.sleep")
    def test_empty_response_exhausts_retries(self, mock_sleep, mock_run, tmp_path):
        """Test error returned when all retries return empty response."""
        from assemblyzero.workflows.requirements.nodes.load_input import load_input
        from assemblyzero.workflows.requirements.state import create_initial_state

        # All calls return empty response
        mock_run.return_value = Mock(returncode=0, stdout="")

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
        )

        result = load_input(state)

        assert "empty" in result.get("error_message", "").lower()


class TestLineageProvenance:
    """Tests for repo provenance in lineage files (Issue #169)."""

    @patch("subprocess.run")
    def test_issue_file_has_yaml_frontmatter(self, mock_run, tmp_path):
        """001-issue.md should include YAML frontmatter with repo info."""
        from assemblyzero.workflows.requirements.nodes.load_input import load_input
        from assemblyzero.workflows.requirements.state import create_initial_state

        # Mock gh CLI response and git origin remote
        mock_run.side_effect = [
            Mock(
                returncode=0,
                stdout='{"title": "Test Issue", "body": "Issue body content"}',
            ),
            Mock(returncode=0, stdout="https://github.com/owner/repo.git\n"),
        ]

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=37,
        )

        result = load_input(state)

        # Read the saved issue file
        audit_dir = Path(result.get("audit_dir", ""))
        issue_file = audit_dir / "001-issue.md"
        assert issue_file.exists(), f"Issue file not found at {issue_file}"

        content = issue_file.read_text()
        assert content.startswith("---"), "File should start with YAML frontmatter"
        assert "repo:" in content, "Frontmatter should include repo field"
        assert "issue:" in content, "Frontmatter should include issue field"
        assert "url:" in content, "Frontmatter should include url field"
        assert "fetched:" in content, "Frontmatter should include fetched timestamp"

    @patch("subprocess.run")
    def test_frontmatter_contains_correct_issue_number(self, mock_run, tmp_path):
        """Frontmatter issue field matches the issue number from state."""
        from assemblyzero.workflows.requirements.nodes.load_input import load_input
        from assemblyzero.workflows.requirements.state import create_initial_state

        mock_run.side_effect = [
            Mock(
                returncode=0,
                stdout='{"title": "Test", "body": "Body"}',
            ),
            Mock(returncode=0, stdout="https://github.com/owner/repo.git\n"),
        ]

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
        )

        result = load_input(state)

        audit_dir = Path(result.get("audit_dir", ""))
        content = (audit_dir / "001-issue.md").read_text()
        assert "issue: 42" in content, "Frontmatter should contain correct issue number"

    @patch("subprocess.run")
    def test_frontmatter_url_is_valid_github_url(self, mock_run, tmp_path):
        """URL field should be full GitHub issue URL."""
        from assemblyzero.workflows.requirements.nodes.load_input import load_input
        from assemblyzero.workflows.requirements.state import create_initial_state

        # Mock both gh issue view and git remote get-url
        def mock_subprocess(cmd, **kwargs):
            if "issue" in cmd:
                return Mock(returncode=0, stdout='{"title": "Test", "body": "Body"}')
            elif "remote" in cmd:
                return Mock(returncode=0, stdout="https://github.com/owner/repo-name.git\n")
            return Mock(returncode=1, stdout="", stderr="")

        mock_run.side_effect = mock_subprocess

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=37,
        )

        result = load_input(state)

        audit_dir = Path(result.get("audit_dir", ""))
        content = (audit_dir / "001-issue.md").read_text()
        assert "url: https://github.com/" in content, "URL should be full GitHub URL"
        assert "/issues/37" in content, "URL should contain issue number"

    def test_mock_mode_also_has_frontmatter(self, tmp_path):
        """Mock mode should also include frontmatter."""
        from assemblyzero.workflows.requirements.nodes.load_input import load_input
        from assemblyzero.workflows.requirements.state import create_initial_state

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=99,
            mock_mode=True,
        )

        result = load_input(state)

        audit_dir = Path(result.get("audit_dir", ""))
        content = (audit_dir / "001-issue.md").read_text()
        assert content.startswith("---"), "Mock mode should also have frontmatter"
        assert "issue: 99" in content, "Mock mode should have correct issue number"

    @patch("subprocess.run")
    def test_frontmatter_fetched_is_iso_timestamp(self, mock_run, tmp_path):
        """Fetched field should be ISO 8601 timestamp."""
        from assemblyzero.workflows.requirements.nodes.load_input import load_input
        from assemblyzero.workflows.requirements.state import create_initial_state
        import re

        mock_run.side_effect = [
            Mock(
                returncode=0,
                stdout='{"title": "Test", "body": "Body"}',
            ),
            Mock(returncode=0, stdout="https://github.com/owner/repo.git\n"),
        ]

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
        )

        result = load_input(state)

        audit_dir = Path(result.get("audit_dir", ""))
        content = (audit_dir / "001-issue.md").read_text()

        # ISO 8601 pattern: YYYY-MM-DDTHH:MM:SS
        iso_pattern = r"fetched: \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}"
        assert re.search(iso_pattern, content), "Fetched should be ISO 8601 format"

    @patch("subprocess.run")
    def test_issue_content_preserved_after_frontmatter(self, mock_run, tmp_path):
        """Original issue content should follow the frontmatter."""
        from assemblyzero.workflows.requirements.nodes.load_input import load_input
        from assemblyzero.workflows.requirements.state import create_initial_state

        mock_run.side_effect = [
            Mock(
                returncode=0,
                stdout='{"title": "My Test Issue", "body": "This is the body"}',
            ),
            Mock(returncode=0, stdout="https://github.com/owner/repo.git\n"),
        ]

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
        )

        result = load_input(state)

        audit_dir = Path(result.get("audit_dir", ""))
        content = (audit_dir / "001-issue.md").read_text()

        # Content should have frontmatter then issue content
        assert "---" in content
        assert "# Issue #42: My Test Issue" in content
        assert "This is the body" in content


class TestIdeasCleanup:
    """Tests for ideas file cleanup after issue creation.

    Issue #219: Ideas file not moved to done/ after issue creation.
    """

    def test_source_idea_set_when_brief_in_ideas_active(self, tmp_path):
        """--brief pointing to ideas/active/ should set source_idea."""
        from tools.run_requirements_workflow import build_initial_state
        import argparse

        ideas_active = tmp_path / "ideas" / "active"
        ideas_active.mkdir(parents=True)
        brief = ideas_active / "my-feature.md"
        brief.write_text("# My Feature")

        # Create minimal args namespace
        args = argparse.Namespace(
            type="issue",
            brief=str(brief),
            drafter="mock:draft",
            reviewer="mock:review",
            review="none",
            mock=True,
            max_iterations=5,
            context=None,
            issue=None,
        )

        state = build_initial_state(args, tmp_path, tmp_path)

        assert state.get("source_idea") == str(brief)

    def test_source_idea_empty_when_brief_elsewhere(self, tmp_path):
        """--brief pointing outside ideas/active/ should not set source_idea."""
        from tools.run_requirements_workflow import build_initial_state
        import argparse

        other_dir = tmp_path / "docs" / "briefs"
        other_dir.mkdir(parents=True)
        brief = other_dir / "feature.md"
        brief.write_text("# Feature")

        args = argparse.Namespace(
            type="issue",
            brief=str(brief),
            drafter="mock:draft",
            reviewer="mock:review",
            review="none",
            mock=True,
            max_iterations=5,
            context=None,
            issue=None,
        )

        state = build_initial_state(args, tmp_path, tmp_path)

        assert state.get("source_idea") == ""

    @patch("subprocess.run")
    def test_idea_moved_to_done_on_success(self, mock_run, tmp_path):
        """After successful issue creation, idea moves to ideas/done/."""
        from assemblyzero.workflows.requirements.nodes.finalize import finalize
        from assemblyzero.workflows.requirements.state import create_initial_state

        ideas_active = tmp_path / "ideas" / "active"
        ideas_done = tmp_path / "ideas" / "done"
        ideas_active.mkdir(parents=True)

        brief = ideas_active / "my-feature.md"
        brief.write_text("# My Feature\n\nDescription here.")

        # Mock successful gh issue create
        mock_run.return_value = Mock(
            returncode=0,
            stdout="https://github.com/user/repo/issues/42",
        )

        state = create_initial_state(
            workflow_type="issue",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            brief_file=str(brief),
            source_idea=str(brief),  # Set because brief is in ideas/active/
        )
        state["current_draft"] = "# My Feature\n\nDescription here."
        state["slug"] = "my-feature"
        state["audit_dir"] = str(Path(state["target_repo"]) / "docs" / "lineage" / "active" / "run")
        Path(state["audit_dir"]).mkdir(parents=True)

        finalize(state)

        # Source file should be moved to ideas/done/42-my-feature.md
        assert not brief.exists(), "Original file should be moved"
        assert ideas_done.exists(), "ideas/done/ should be created"
        moved_file = ideas_done / "42-my-feature.md"
        assert moved_file.exists(), f"File should be at {moved_file}"

    @patch("subprocess.run")
    def test_idea_not_moved_on_error(self, mock_run, tmp_path):
        """On workflow error, idea stays in ideas/active/."""
        from assemblyzero.workflows.requirements.nodes.finalize import finalize
        from assemblyzero.workflows.requirements.state import create_initial_state

        ideas_active = tmp_path / "ideas" / "active"
        ideas_active.mkdir(parents=True)

        brief = ideas_active / "my-feature.md"
        brief.write_text("# My Feature")

        # Mock failed gh issue create
        mock_run.return_value = Mock(
            returncode=1,
            stdout="",
            stderr="Rate limit exceeded",
        )

        state = create_initial_state(
            workflow_type="issue",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            brief_file=str(brief),
            source_idea=str(brief),
        )
        state["current_draft"] = "# My Feature\n\nDescription"
        state["audit_dir"] = str(tmp_path / "audit")

        finalize(state)

        # Source file should still be in ideas/active/
        assert brief.exists(), "File should stay in ideas/active/ on error"


class TestHumanGateInteractiveMode:
    """Tests for human_gate interactive mode paths."""

    @patch("builtins.input", return_value="S")
    def test_draft_gate_interactive_defaults_to_review(self, mock_input, tmp_path):
        """Test draft gate in interactive mode routes to review when user chooses S."""
        from assemblyzero.workflows.requirements.nodes.human_gate import human_gate_draft
        from assemblyzero.workflows.requirements.state import create_initial_state

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
            auto_mode=False,  # Interactive mode
            gates_draft=True,
        )
        state["current_draft"] = "# Draft"
        # No verdict set

        result = human_gate_draft(state)

        assert mock_input.called, "Interactive mode should prompt for input"
        assert result.get("next_node") == "N3_review"

    def test_verdict_gate_disabled_approved_routes_to_finalize(self, tmp_path):
        """Test verdict gate when disabled routes to finalize on APPROVED."""
        from assemblyzero.workflows.requirements.nodes.human_gate import human_gate_verdict
        from assemblyzero.workflows.requirements.state import create_initial_state

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
            gates_verdict=False,
        )
        state["lld_status"] = "APPROVED"
        state["current_verdict"] = "APPROVED: All good"

        result = human_gate_verdict(state)

        assert result.get("next_node") == "N5_finalize"

    @patch("builtins.input", return_value="A")
    def test_verdict_gate_interactive_approved_routes_to_finalize(self, mock_input, tmp_path):
        """Test verdict gate in interactive mode routes to finalize when user chooses A."""
        from assemblyzero.workflows.requirements.nodes.human_gate import human_gate_verdict
        from assemblyzero.workflows.requirements.state import create_initial_state

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
            auto_mode=False,  # Interactive mode
            gates_verdict=True,
        )
        state["lld_status"] = "APPROVED"
        state["current_verdict"] = ""  # No verdict text

        result = human_gate_verdict(state)

        assert mock_input.called, "Interactive mode should prompt for input"
        assert result.get("next_node") == "N5_finalize"

    @patch("builtins.input", return_value="R")
    def test_verdict_gate_interactive_blocked_routes_to_revise(self, mock_input, tmp_path):
        """Test verdict gate in interactive mode routes to revise when user chooses R."""
        from assemblyzero.workflows.requirements.nodes.human_gate import human_gate_verdict
        from assemblyzero.workflows.requirements.state import create_initial_state

        state = create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(tmp_path),
            target_repo=str(tmp_path),
            issue_number=42,
            auto_mode=False,  # Interactive mode
            gates_verdict=True,
        )
        state["lld_status"] = "BLOCKED"
        state["current_verdict"] = "BLOCKED: Missing sections"

        result = human_gate_verdict(state)

        assert mock_input.called, "Interactive mode should prompt for input"
        assert result.get("next_node") == "N1_generate_draft"
