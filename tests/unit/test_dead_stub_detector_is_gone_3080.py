"""The regex stub detector N2.5 never called is gone (#3080).

`STUB_PATTERNS` and `detect_stub_patterns` had no caller in `assemblyzero/` or
`tools/`. Their first pattern matched the `assert False` placeholder the TDD
scaffolder is supposed to emit, so wiring the function back in would reopen
#386's reject loop. N2.5 decides stubs on the AST in `count_stub_tests`, which
stays, and which these tests pin beside the deletion.
"""

from __future__ import annotations

import ast
from pathlib import Path

from assemblyzero.workflows.testing.nodes import validate_tests_mechanical as n25
from assemblyzero.workflows.testing.nodes.validate_tests_mechanical import (
    count_stub_tests,
)


def _source() -> str:
    return Path(n25.__file__).read_text(encoding="utf-8")


def test_the_module_has_no_regex_stub_detector():
    assert not hasattr(n25, "detect_stub_patterns")
    assert not hasattr(n25, "STUB_PATTERNS")


def test_the_source_names_no_stub_patterns_and_imports_no_re():
    source = _source()
    assert "STUB_PATTERNS" not in source
    assert "import re" not in [line.strip() for line in source.splitlines()]

    imported: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    assert "re" not in imported


def test_the_ast_counter_still_counts_placeholders():
    source = (
        "def test_placeholder():\n"
        "    assert False, \"TDD RED: not written yet\"\n\n\n"
        "def test_real():\n"
        "    assert 2 + 3 == 5\n"
    )

    assert count_stub_tests(source) == (2, 1, ["test_placeholder"])
    assert count_stub_tests("def test_broken(:\n") == (0, 0, [])


def test_a_test_asserting_on_the_words_not_implemented_is_not_a_stub():
    """The case the rewritten docstring names: a line scan flagged it, the
    AST counter does not."""
    source = (
        "def test_error_message_wording():\n"
        "    assert render_error() == \"not implemented\"\n"
    )

    assert count_stub_tests(source) == (1, 0, [])
