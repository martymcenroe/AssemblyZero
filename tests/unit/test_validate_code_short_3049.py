"""Issue #3049: the minimum-length gate rejects at the five lines its comment states.

The gate opened at four lines or fewer and rejected only at one, so a two-,
three- or four-line implementation passed whatever the file was, and the #473
short-file exemption only ever rescued a one-line file.
"""
from __future__ import annotations

import pytest

from assemblyzero.workflows.testing.nodes.implementation.parsers import (
    validate_code_response,
)


def _code(line_count: int) -> str:
    return "\n".join(f"value_{i} = {i}" for i in range(line_count)) + "\n"


@pytest.mark.parametrize("line_count", [2, 3, 4])
def test_a_short_python_module_is_refused(line_count):
    valid, message = validate_code_response(_code(line_count), "src/pkg/module.py")
    assert valid is False
    assert message == f"Code too short ({line_count} lines)"


def test_five_lines_pass():
    valid, message = validate_code_response(_code(5), "src/pkg/module.py")
    assert valid is True, message


@pytest.mark.parametrize(
    "path",
    ["src/pkg/__init__.py", "tests/fixtures/sample.py", "config/settings.toml"],
)
def test_the_473_exemption_now_rescues_a_four_line_file(path):
    valid, message = validate_code_response(_code(4), path)
    assert valid is True, message
