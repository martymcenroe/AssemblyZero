"""Tests for TDD context injection (Issue #288) and --issue-only flag (Issue #287).

Tests the --context CLI flag, --issue-only flag, state propagation, and prompt injection.
"""


from assemblyzero.workflows.testing.nodes.implement_code import (
    build_single_file_prompt,
)
from assemblyzero.workflows.testing.nodes.implementation import (
    build_stable_system_prompt,
)


class TestContextCLIFlag:
    """Test --context flag parsing in the CLI argument parser."""

    def test_context_flag_accepted(self):
        from tools.run_implement_from_lld import create_argument_parser

        parser = create_argument_parser()
        args = parser.parse_args([
            "--issue", "42",
            "--context", "src/core.py",
            "--context", "docs/spec.md",
        ])
        assert args.context == ["src/core.py", "docs/spec.md"]

    def test_context_defaults_to_empty(self):
        from tools.run_implement_from_lld import create_argument_parser

        parser = create_argument_parser()
        args = parser.parse_args(["--issue", "42"])
        assert args.context == []


class TestContextInPrompt:
    """context_content reaches the model once, in the cached system prompt
    (#643), and never in the per-file message (#3047)."""

    def test_context_injected_into_prompt(self, tmp_path):
        ctx = "# Context: audit.py\n\ndef existing_function(): pass"
        system = build_stable_system_prompt(
            lld_content="# LLD\nImplement feature X", context_content=ctx,
        )
        user = build_single_file_prompt(
            filepath="src/module.py",
            file_spec={"change_type": "Add", "description": "New module"},
            completed_files=[],
            repo_root=tmp_path,
        )
        assert system.count("existing_function") == 1
        assert "existing_function" not in user
        assert "Additional Context" not in user

    def test_no_context_section_when_empty(self, tmp_path):
        system = build_stable_system_prompt(
            lld_content="# LLD\nImplement feature X", context_content="",
        )
        user = build_single_file_prompt(
            filepath="src/module.py",
            file_spec={"change_type": "Add", "description": "New module"},
            completed_files=[],
            repo_root=tmp_path,
        )
        assert "Additional Context" not in system + user


class TestIssueOnlyCLIFlag:
    """Test --issue-only flag parsing in the CLI argument parser (Issue #287)."""

    def test_issue_only_flag_accepted(self):
        from tools.run_implement_from_lld import create_argument_parser

        parser = create_argument_parser()
        args = parser.parse_args(["--issue", "42", "--issue-only"])
        assert args.issue_only is True

    def test_issue_only_defaults_to_false(self):
        from tools.run_implement_from_lld import create_argument_parser

        parser = create_argument_parser()
        args = parser.parse_args(["--issue", "42"])
        assert args.issue_only is False


class TestIssueOnlyStateField:
    """Test issue_only field in TestingWorkflowState (Issue #287)."""

    def test_state_accepts_issue_only_field(self):
        from assemblyzero.workflows.testing.state import TestingWorkflowState

        annotations = TestingWorkflowState.__annotations__
        assert "issue_only" in annotations


class TestStateContextField:
    """Test context fields in TestingWorkflowState."""

    def test_state_accepts_context_fields(self):
        from assemblyzero.workflows.testing.state import TestingWorkflowState

        # Verify the fields exist in the TypedDict annotations
        annotations = TestingWorkflowState.__annotations__
        assert "context_files" in annotations
        assert "context_content" in annotations
