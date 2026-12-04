"""Tests for Issue #335: Scaffold real tests from LLD Section 10.0.

Real TDD tests - NOT stubs. Tests the scaffold improvements to generate
actual executable tests instead of `assert False` placeholders.
"""

import pytest
from pathlib import Path


# =============================================================================
# Test: validate_test_structure() - AST Validation
# =============================================================================


class TestValidateTestStructure:
    """Tests for AST-based test validation."""

    def test_rejects_missing_imports(self):
        """Rejects tests without proper imports."""
        from assemblyzero.workflows.testing.nodes.validate_tests_mechanical import (
            validate_test_structure,
        )

        # Test with no imports at all
        test_content = '''
def test_example():
    result = mysterious_function()
    assert result == 42
'''

        scenarios = [{"test_id": "T010", "test_name": "test_example"}]
        errors = validate_test_structure(test_content, scenarios)

        # Should warn about missing imports for the function being tested
        assert len(errors) > 0

    def test_rejects_no_real_assertion(self):
        """Rejects tests with only pass statement."""
        from assemblyzero.workflows.testing.nodes.validate_tests_mechanical import (
            validate_test_structure,
        )

        test_content = '''
import pytest

def test_example():
    pass
'''

        scenarios = [{"test_id": "T010", "test_name": "test_example"}]
        errors = validate_test_structure(test_content, scenarios)

        assert len(errors) > 0
        assert any("assertion" in e.lower() for e in errors)

    def test_accepts_valid_test(self):
        """Accepts test with import and real assertion."""
        from assemblyzero.workflows.testing.nodes.validate_tests_mechanical import (
            validate_test_structure,
        )

        test_content = '''
import pytest
from mymodule import add

def test_add():
    result = add(2, 3)
    assert result == 5
'''

        scenarios = [{"test_id": "T010", "test_name": "test_add"}]
        errors = validate_test_structure(test_content, scenarios)

        assert len(errors) == 0


# =============================================================================
# Test: validate_scenario_coverage()
# =============================================================================


class TestValidateScenarioCoverage:
    """Tests for verifying all scenarios have test functions."""

    def test_all_scenarios_covered(self):
        """Passes when all scenarios have tests."""
        from assemblyzero.workflows.testing.nodes.validate_tests_mechanical import (
            validate_scenario_coverage,
        )

        test_content = '''
def test_add():
    pass

def test_subtract():
    pass
'''

        scenarios = [
            {"test_id": "T010", "test_name": "test_add"},
            {"test_id": "T020", "test_name": "test_subtract"},
        ]
        errors = validate_scenario_coverage(test_content, scenarios)

        assert len(errors) == 0

    def test_missing_scenario(self):
        """Fails when scenario is missing test function."""
        from assemblyzero.workflows.testing.nodes.validate_tests_mechanical import (
            validate_scenario_coverage,
        )

        test_content = '''
def test_add():
    pass
'''

        scenarios = [
            {"test_id": "T010", "test_name": "test_add"},
            {"test_id": "T020", "test_name": "test_subtract"},  # Missing!
        ]
        errors = validate_scenario_coverage(test_content, scenarios)

        assert len(errors) > 0
        assert any("T020" in e or "test_subtract" in e for e in errors)


# =============================================================================
# Test: Integration - scaffold_tests_node
# =============================================================================


class TestScaffoldIntegration:
    """Integration tests for the full scaffold node."""

    def test_scaffold_produces_runnable_tests(self, tmp_path):
        """Full scaffold produces syntactically valid Python."""
        from assemblyzero.workflows.testing.nodes.scaffold_tests import scaffold_tests
        import ast

        # Create minimal state with test scenarios
        state = {
            "issue_number": 999,
            "test_scenarios": [
                {
                    "name": "test_example",
                    "description": "Example test",
                    "requirement_ref": "R001",
                    "test_type": "unit",
                    "mock_needed": False,
                    "assertions": ["result equals expected"],
                }
            ],
            "files_to_modify": [
                {"path": "mymodule.py", "change_type": "Add"}
            ],
            "repo_root": str(tmp_path),
            "audit_dir": str(tmp_path / "audit"),
        }
        (tmp_path / "audit").mkdir()

        result = scaffold_tests(state)

        # Should produce test file
        assert result.get("test_files")
        test_file = Path(result["test_files"][0])
        assert test_file.exists()

        # Content should be valid Python
        content = test_file.read_text()
        try:
            ast.parse(content)
        except SyntaxError as e:
            pytest.fail(f"Generated test is not valid Python: {e}")


# =============================================================================
# Test: Issue #571 — Regeneration vs resume
# =============================================================================


class TestRegenerationDeletesStaleFiles:
    """Issue #571: Scaffold must delete stale files on regeneration."""

    def test_regeneration_deletes_stale_files(self, tmp_path):
        """When scaffold_validation_errors exist, stale files are deleted and re-scaffolded."""
        from assemblyzero.workflows.testing.nodes.scaffold_tests import scaffold_tests

        # First scaffold to create a file
        state = {
            "issue_number": 571,
            "test_scenarios": [
                {
                    "name": "test_example",
                    "description": "Example test",
                    "requirement_ref": "R001",
                    "test_type": "unit",
                    "mock_needed": False,
                    "assertions": ["result equals expected"],
                }
            ],
            "files_to_modify": [{"path": "mymodule.py", "change_type": "Add"}],
            "repo_root": str(tmp_path),
            "audit_dir": str(tmp_path / "audit"),
        }
        (tmp_path / "audit").mkdir()

        result1 = scaffold_tests(state)
        assert result1.get("test_files")
        test_file = Path(result1["test_files"][0])
        assert test_file.exists()

        # Write known content to detect if file gets regenerated
        test_file.write_text("# STALE CONTENT", encoding="utf-8")

        # Simulate regeneration: validation errors present, files exist
        state["test_files"] = result1["test_files"]
        state["scaffold_validation_errors"] = ["Empty test file"]

        result2 = scaffold_tests(state)

        # Should have regenerated (not skipped)
        assert result2.get("test_files")
        content = test_file.read_text(encoding="utf-8")
        assert "STALE CONTENT" not in content

    def test_resume_skips_when_no_errors(self, tmp_path):
        """Without validation errors, existing files cause skip (resume behavior)."""
        from assemblyzero.workflows.testing.nodes.scaffold_tests import scaffold_tests

        # Create a test file
        test_file = tmp_path / "tests" / "test_issue_571.py"
        test_file.parent.mkdir(parents=True, exist_ok=True)
        test_file.write_text("# EXISTING", encoding="utf-8")

        state = {
            "issue_number": 571,
            "test_files": [str(test_file)],
            "test_scenarios": [
                {
                    "name": "test_example",
                    "description": "Example",
                    "requirement_ref": "R001",
                    "test_type": "unit",
                    "mock_needed": False,
                    "assertions": ["passes"],
                }
            ],
            "repo_root": str(tmp_path),
        }

        result = scaffold_tests(state)

        # Should skip (return empty dict)
        assert result == {}
        # File should be untouched
        assert test_file.read_text(encoding="utf-8") == "# EXISTING"
