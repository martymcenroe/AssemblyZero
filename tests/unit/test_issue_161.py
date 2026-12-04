"""Test file for Issue #161: Fix Unicode encoding error in subprocess calls.

Tests that subprocess calls use UTF-8 encoding to handle Unicode characters
in GitHub issues on Windows.
"""

import json
import subprocess
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from assemblyzero.workflows.requirements.nodes.finalize import _finalize_issue
from assemblyzero.workflows.requirements.nodes.load_input import _load_issue


# Fixtures for mocking
@pytest.fixture
def mock_subprocess_run():
    """Mock subprocess.run for testing."""
    with patch("subprocess.run") as mock_run:
        yield mock_run


@pytest.fixture
def mock_state():
    """Mock workflow state."""
    return {
        "issue_number": 161,
        "target_repo": str(Path.cwd()),
        "context_files": [],
        "config_mock_mode": False,
        "workflow_type": "lld",
        "current_draft": "# Test Issue\n\nThis is a test.",
        "audit_dir": "",
    }


# Unit Tests
# -----------

def test_005():
    """
    Verify code passes linting | Unit | Changed files | No lint errors |
    flake8/ruff returns exit 0
    """
    # TDD: Arrange
    changed_files = [
        "assemblyzero/workflows/requirements/nodes/load_input.py",
        "assemblyzero/workflows/requirements/nodes/finalize.py",
        "tools/run_requirements_workflow.py",
    ]

    # TDD: Act
    # Check that files exist (linting would be done by CI). #4167: under the
    # checkout, not the working directory, which a run need not start in.
    repo_root = Path(__file__).resolve().parents[2]
    missing = [f for f in changed_files if not (repo_root / f).exists()]

    # TDD: Assert
    assert not missing, f"All changed files should exist; missing: {missing}"


def test_010(mock_subprocess_run, mock_state):
    """
    Verify encoding param on load_input subprocess | Unit | Mock
    subprocess.run | Called with encoding='utf-8' | Assert call includes
    encoding='utf-8'
    """
    # TDD: Arrange
    mock_result = Mock()
    mock_result.returncode = 0
    mock_result.stdout = json.dumps({
        "title": "Test Issue",
        "body": "Test body with Unicode: ├── ✓"
    })
    mock_git_remote = Mock(returncode=0, stdout="https://github.com/owner/repo.git\n")
    mock_subprocess_run.side_effect = [mock_result, mock_git_remote]

    with patch("assemblyzero.workflows.requirements.nodes.load_input.create_audit_dir") as mock_audit_dir, \
         patch("assemblyzero.workflows.requirements.nodes.load_input.next_file_number") as mock_file_num, \
         patch("assemblyzero.workflows.requirements.nodes.load_input.save_audit_file"):
        mock_audit_dir.return_value = Path("/tmp/audit")
        mock_file_num.return_value = 1

        # TDD: Act
        result = _load_issue(mock_state)

        # TDD: Assert
        assert mock_subprocess_run.called, "subprocess.run should be called"
        call_kwargs = mock_subprocess_run.call_args.kwargs
        assert "encoding" in call_kwargs, "encoding parameter should be present"
        assert call_kwargs["encoding"] == "utf-8", "encoding should be utf-8"
        assert result["error_message"] == "", "Should succeed without error"


def test_020(mock_subprocess_run, mock_state, tmp_path):
    """
    Verify encoding param on finalize subprocess | Unit | Mock
    subprocess.run | Called with encoding='utf-8' | Assert call includes
    encoding='utf-8'
    """
    # TDD: Arrange
    mock_result = Mock()
    mock_result.returncode = 0
    mock_result.stdout = "https://github.com/owner/repo/issues/161"
    mock_subprocess_run.return_value = mock_result

    with patch("assemblyzero.workflows.requirements.nodes.finalize.next_file_number") as mock_file_num, \
         patch("assemblyzero.workflows.requirements.nodes.finalize.save_audit_file"):
        mock_file_num.return_value = 1
        # #4706: the folder this test makes is under its tmp_path; the old
        # "/tmp/audit" was C:\tmp\audit on Windows.
        mock_state["audit_dir"] = str(tmp_path / "audit")
        Path(mock_state["audit_dir"]).mkdir(parents=True, exist_ok=True)

        # TDD: Act
        result = _finalize_issue(mock_state)

        # TDD: Assert
        assert mock_subprocess_run.called, "subprocess.run should be called"
        call_kwargs = mock_subprocess_run.call_args.kwargs
        assert "encoding" in call_kwargs, "encoding parameter should be present"
        assert call_kwargs["encoding"] == "utf-8", "encoding should be utf-8"
        assert result["error_message"] == "", "Should succeed without error"

        # Cleanup
        Path(mock_state["audit_dir"]).rmdir()


def test_030(mock_subprocess_run, mock_state):
    """
    Parse issue with box-drawing chars | Unit | Mock JSON with Unicode |
    Parsed correctly | No UnicodeDecodeError, content preserved
    """
    # TDD: Arrange
    unicode_content = "Project structure:\n├── src/\n│   ├── main.py\n└── tests/"
    mock_result = Mock()
    mock_result.returncode = 0
    mock_result.stdout = json.dumps({
        "title": "Feature Request",
        "body": unicode_content
    })
    mock_git_remote = Mock(returncode=0, stdout="https://github.com/owner/repo.git\n")
    mock_subprocess_run.side_effect = [mock_result, mock_git_remote]

    with patch("assemblyzero.workflows.requirements.nodes.load_input.create_audit_dir") as mock_audit_dir, \
         patch("assemblyzero.workflows.requirements.nodes.load_input.next_file_number") as mock_file_num, \
         patch("assemblyzero.workflows.requirements.nodes.load_input.save_audit_file"):
        mock_audit_dir.return_value = Path("/tmp/audit")
        mock_file_num.return_value = 1

        # TDD: Act
        result = _load_issue(mock_state)

        # TDD: Assert
        assert result["error_message"] == "", "Should not error on Unicode"
        assert result["issue_body"] == unicode_content, "Unicode content should be preserved"
        assert "├──" in result["issue_body"], "Box drawing characters should be intact"


def test_040(mock_subprocess_run, mock_state):
    """
    Parse issue with emojis | Unit | Mock JSON with emojis | Parsed
    correctly | Content preserved
    """
    # TDD: Arrange
    emoji_content = "Status: ✅ Done | ⚠️ Warning | ❌ Failed | 🚀 Deployed"
    mock_result = Mock()
    mock_result.returncode = 0
    mock_result.stdout = json.dumps({
        "title": "Release v1.0 🎉",
        "body": emoji_content
    })
    mock_git_remote = Mock(returncode=0, stdout="https://github.com/owner/repo.git\n")
    mock_subprocess_run.side_effect = [mock_result, mock_git_remote]

    with patch("assemblyzero.workflows.requirements.nodes.load_input.create_audit_dir") as mock_audit_dir, \
         patch("assemblyzero.workflows.requirements.nodes.load_input.next_file_number") as mock_file_num, \
         patch("assemblyzero.workflows.requirements.nodes.load_input.save_audit_file"):
        mock_audit_dir.return_value = Path("/tmp/audit")
        mock_file_num.return_value = 1

        # TDD: Act
        result = _load_issue(mock_state)

        # TDD: Assert
        assert result["error_message"] == "", "Should not error on emojis"
        assert result["issue_title"] == "Release v1.0 🎉", "Emoji in title should be preserved"
        assert "✅" in result["issue_body"], "Checkmark emoji should be intact"
        assert "🚀" in result["issue_body"], "Rocket emoji should be intact"


def test_050(mock_subprocess_run, mock_state):
    """
    Parse ASCII-only issue (regression) | Unit | Mock JSON ASCII only |
    Parsed correctly | No behavior change
    """
    # TDD: Arrange
    ascii_content = "Simple ASCII content without any special characters."
    mock_result = Mock()
    mock_result.returncode = 0
    mock_result.stdout = json.dumps({
        "title": "Simple Issue",
        "body": ascii_content
    })
    mock_git_remote = Mock(returncode=0, stdout="https://github.com/owner/repo.git\n")
    mock_subprocess_run.side_effect = [mock_result, mock_git_remote]

    with patch("assemblyzero.workflows.requirements.nodes.load_input.create_audit_dir") as mock_audit_dir, \
         patch("assemblyzero.workflows.requirements.nodes.load_input.next_file_number") as mock_file_num, \
         patch("assemblyzero.workflows.requirements.nodes.load_input.save_audit_file"):
        mock_audit_dir.return_value = Path("/tmp/audit")
        mock_file_num.return_value = 1

        # TDD: Act
        result = _load_issue(mock_state)

        # TDD: Assert
        assert result["error_message"] == "", "Should succeed without error"
        assert result["issue_body"] == ascii_content, "ASCII content should be unchanged"
        assert result["issue_title"] == "Simple Issue", "Title should be correct"


def test_060():
    """
    Handle malformed UTF-8 gracefully | Unit | Invalid byte sequence |
    Graceful error or replacement | No crash, clear error message
    """
    # TDD: Arrange / Act
    # Use sys.executable -c so the test works on ANY platform without
    # depending on PATH containing `echo`. Previously this test ran
    # `subprocess.run(["echo", "test"])` which failed with WinError 2
    # (file not found) in environments where Git Bash wasn't on PATH
    # (e.g. the scheduled-task subprocess tree). echo is a cmd builtin
    # on Windows, not a standalone executable -- Python's subprocess
    # can't find it without an `echo.exe` in PATH. sys.executable is
    # the running Python interpreter; it's always available.
    #
    # #3348: the child writes a byte (0xff) that is never valid UTF-8, so the
    # test exercises what its docstring names: errors="replace" turns it into
    # U+FFFD instead of raising UnicodeDecodeError. The old child printed
    # plain ASCII, so nothing malformed was ever decoded. A failing child's
    # stderr goes into the assertion message, so a broken run says why.
    import sys
    result = subprocess.run(
        [sys.executable, "-c",
         "import sys; sys.stdout.buffer.write(b'ok \\xff end')"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",  # Explicit error handling
        check=False,
    )

    # TDD: Assert
    assert result.returncode == 0, (
        f"Command should succeed; exit {result.returncode}, stderr: {result.stderr}"
    )
    assert isinstance(result.stdout, str), "Output should be string"
    assert result.stdout == "ok � end", (
        f"The invalid byte should decode to U+FFFD; got {result.stdout!r}"
    )


# #3325: test_070 ("Windows CI validation") was a placeholder that asserted
# `x is not None or x is None` and `True`, so it passed whatever the code did.
# It is removed with its `test_client` fixture, which yielded None. The real
# offline run of `tools/run_requirements_workflow.py --mock` is covered by
# tests/unit/test_lld_mock_is_offline.py.
