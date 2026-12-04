"""Unit tests for prompt construction.

Issue #352: Multi-Model Adversarial Testing Node (Gemini vs Claude)
"""


from assemblyzero.workflows.testing.adversarial_prompts import (
    MAX_ADVERSARIAL_TEST_CASES,
    NO_MOCK_REMINDER,
    NO_MOCK_RULES,
    build_adversarial_analysis_prompt,
    build_adversarial_system_prompt,
)


def _section_lines(prompt: str, heading: str) -> list[str]:
    """The lines under ``heading`` up to the next blank line."""
    lines = prompt.splitlines()
    start = lines.index(heading) + 1
    section = []
    for line in lines[start:]:
        if not line.strip():
            break
        section.append(line)
    return section


def _analysis_prompt() -> str:
    return build_adversarial_analysis_prompt(
        implementation_code="x",
        lld_content="y",
        existing_tests="z",
        adversarial_patterns=[],
    )


class TestBuildAdversarialSystemPrompt:
    """Tests for build_adversarial_system_prompt (T180)."""

    def test_no_mock_rules_say_never(self):
        """#3315: the rule's wording is pinned, so a rewrite permitting mocks fails here."""
        assert NO_MOCK_RULES == (
            "NEVER generate mocks, stubs, fakes, or monkey-patches in your test code",
            "NEVER use unittest.mock, MagicMock, Mock, AsyncMock, @patch, or monkeypatch",
        )

    def test_no_mock_enforcement(self):
        """T180, #3315: each no-mock rule is a bullet of the CRITICAL CONSTRAINTS."""
        constraints = _section_lines(build_adversarial_system_prompt(), "CRITICAL CONSTRAINTS:")
        for rule in NO_MOCK_RULES:
            assert f"- {rule}" in constraints, constraints

    def test_requires_four_categories(self):
        """System prompt requires all four analysis categories."""
        prompt = build_adversarial_system_prompt()
        assert "uncovered_edge_cases" in prompt
        assert "false_claims" in prompt
        assert "missing_error_handling" in prompt
        assert "implicit_assumptions" in prompt

    def test_json_output_required(self):
        """System prompt requires JSON output."""
        prompt = build_adversarial_system_prompt()
        assert "JSON" in prompt

    def test_returns_string(self):
        """System prompt returns a non-empty string."""
        prompt = build_adversarial_system_prompt()
        assert isinstance(prompt, str)
        assert len(prompt) > 0

    def test_severity_levels_documented(self):
        """System prompt documents severity levels."""
        prompt = build_adversarial_system_prompt()
        assert "critical" in prompt
        assert "high" in prompt
        assert "medium" in prompt

    def test_max_test_cases_stated_from_cap(self):
        """#3315: the one sentence stating the limit states the cap, and the cap is 15."""
        prompt = build_adversarial_system_prompt()
        prefix = "Generate a maximum of "
        stated = [line for line in prompt.splitlines() if line.startswith(prefix)]
        assert len(stated) == 1, stated
        number = stated[0].removeprefix(prefix).split(" ", 1)[0]
        assert int(number) == MAX_ADVERSARIAL_TEST_CASES == 15

    def test_no_markdown_code_blocks_instruction(self):
        """System prompt instructs not to wrap in markdown code blocks."""
        prompt = build_adversarial_system_prompt()
        assert "Do NOT wrap" in prompt or "code block" in prompt.lower()

    def test_assert_requirement(self):
        """System prompt requires assert statements in tests."""
        prompt = build_adversarial_system_prompt()
        assert "assert" in prompt.lower()

    def test_test_prefix_requirement(self):
        """System prompt requires test_ prefix on function names."""
        prompt = build_adversarial_system_prompt()
        assert "test_" in prompt


class TestBuildAdversarialAnalysisPrompt:
    """Tests for build_adversarial_analysis_prompt (T170)."""

    def test_prompt_contains_all_sections(self):
        """T170: Built prompt contains impl code, LLD, existing tests, patterns."""
        prompt = build_adversarial_analysis_prompt(
            implementation_code="def foo():\n    return 42",
            lld_content="## Requirements\n1. foo returns 42",
            existing_tests="def test_foo():\n    assert foo() == 42",
            adversarial_patterns=["Boundary: test empty input"],
        )

        assert "def foo():" in prompt
        assert "Requirements" in prompt
        assert "def test_foo():" in prompt
        assert "Boundary: test empty input" in prompt

    def test_empty_existing_tests(self):
        """When existing_tests is empty, note is included."""
        prompt = build_adversarial_analysis_prompt(
            implementation_code="def foo(): pass",
            lld_content="# LLD",
            existing_tests="",
            adversarial_patterns=["Boundary"],
        )

        assert "No existing tests provided" in prompt

    def test_schema_included(self):
        """Prompt includes the JSON schema."""
        prompt = build_adversarial_analysis_prompt(
            implementation_code="x",
            lld_content="y",
            existing_tests="z",
            adversarial_patterns=[],
        )

        assert "uncovered_edge_cases" in prompt
        assert "test_cases" in prompt

    def test_returns_string(self):
        """Analysis prompt returns a non-empty string."""
        prompt = build_adversarial_analysis_prompt(
            implementation_code="def foo(): pass",
            lld_content="# LLD",
            existing_tests="",
            adversarial_patterns=["Boundary"],
        )
        assert isinstance(prompt, str)
        assert len(prompt) > 0

    def test_implementation_code_section(self):
        """Prompt includes implementation code section header."""
        prompt = build_adversarial_analysis_prompt(
            implementation_code="def bar(): return 1",
            lld_content="# LLD",
            existing_tests="",
            adversarial_patterns=[],
        )
        assert "Implementation Code Under Test" in prompt
        assert "def bar(): return 1" in prompt

    def test_lld_section(self):
        """Prompt includes LLD section header."""
        prompt = build_adversarial_analysis_prompt(
            implementation_code="x",
            lld_content="## Feature Design\nSome claims here",
            existing_tests="",
            adversarial_patterns=[],
        )
        assert "Low-Level Design" in prompt or "LLD" in prompt
        assert "Some claims here" in prompt

    def test_existing_tests_section_when_provided(self):
        """Prompt includes existing test suite section when tests are provided."""
        prompt = build_adversarial_analysis_prompt(
            implementation_code="x",
            lld_content="y",
            existing_tests="def test_existing():\n    assert True",
            adversarial_patterns=[],
        )
        assert "Existing Test Suite" in prompt
        assert "def test_existing():" in prompt
        assert "No existing tests provided" not in prompt

    def test_multiple_patterns_listed(self):
        """Multiple adversarial patterns are all listed in the prompt."""
        patterns = [
            "Boundary: test empty strings",
            "Contract: verify preconditions",
            "Resource: test timeout behavior",
        ]
        prompt = build_adversarial_analysis_prompt(
            implementation_code="x",
            lld_content="y",
            existing_tests="z",
            adversarial_patterns=patterns,
        )
        for pattern in patterns:
            assert pattern in prompt

    def test_no_mock_reminder(self):
        """#3315: the no-mock reminder is a bullet of IMPORTANT REMINDERS, worded as pinned."""
        assert NO_MOCK_REMINDER == "NO mocks, stubs, fakes, or monkey-patches"
        reminders = _section_lines(_analysis_prompt(), "IMPORTANT REMINDERS:")
        assert f"- {NO_MOCK_REMINDER}" in reminders, reminders

    def test_max_test_cases_reminder_states_cap(self):
        """#3315: the analysis prompt's limit is the same cap as the system prompt's."""
        reminders = _section_lines(_analysis_prompt(), "IMPORTANT REMINDERS:")
        assert f"- Maximum {MAX_ADVERSARIAL_TEST_CASES} test cases" in reminders, reminders

    def test_instructions_section(self):
        """Prompt includes instructions section."""
        prompt = build_adversarial_analysis_prompt(
            implementation_code="x",
            lld_content="y",
            existing_tests="z",
            adversarial_patterns=[],
        )
        assert "Instructions" in prompt

    def test_json_only_requirement(self):
        """Prompt specifies JSON-only response requirement."""
        prompt = build_adversarial_analysis_prompt(
            implementation_code="x",
            lld_content="y",
            existing_tests="z",
            adversarial_patterns=[],
        )
        assert "JSON" in prompt

    def test_schema_has_required_fields(self):
        """Prompt schema includes all required test case fields."""
        prompt = build_adversarial_analysis_prompt(
            implementation_code="x",
            lld_content="y",
            existing_tests="z",
            adversarial_patterns=[],
        )
        assert "test_id" in prompt
        assert "target_function" in prompt
        assert "category" in prompt
        assert "test_code" in prompt
        assert "claim_challenged" in prompt
        assert "severity" in prompt

    def test_empty_patterns_list(self):
        """Empty patterns list still produces a valid prompt."""
        prompt = build_adversarial_analysis_prompt(
            implementation_code="def foo(): pass",
            lld_content="# LLD",
            existing_tests="",
            adversarial_patterns=[],
        )
        assert isinstance(prompt, str)
        assert len(prompt) > 0
        # Should still have the patterns section header
        assert "Adversarial Testing Patterns" in prompt