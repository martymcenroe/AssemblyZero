"""TestingWorkflowState tells the truth about itself (#3010).

The schema is the graph's merge contract (#2018), so it declares each key
once, and its docstring names the iteration cap's constant rather than
restating a number that can drift from it (#2344). Its `config_reviewer`
example is the spec the seat table gives the test-plan reviewer, not a
provider the default profile does not use.
"""
from __future__ import annotations

import ast
from pathlib import Path

from assemblyzero.core.seats import DEFAULT_PROFILE, builtin_path, load_profile, seat_in
from assemblyzero.workflows.testing import state as state_module
from assemblyzero.workflows.testing.state import (
    DEFAULT_MAX_ITERATIONS,
    GREEN_ITERATION_CEILING,
    TestingWorkflowState,
)

STATE_PY = Path(state_module.__file__)


def _class_def(name: str) -> ast.ClassDef:
    tree = ast.parse(STATE_PY.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == name:
            return node
    raise AssertionError(f"class {name} not found in {STATE_PY}")


def _docstring_entry(doc: str, key: str) -> str:
    """The docstring entry for `key`: its line and the more-indented lines under it."""
    lines = doc.splitlines()
    for index, line in enumerate(lines):
        if line.strip().startswith(f"{key}:"):
            indent = len(line) - len(line.lstrip())
            entry = [line.strip()]
            for follower in lines[index + 1:]:
                if not follower.strip():
                    break
                if len(follower) - len(follower.lstrip()) <= indent:
                    break
                entry.append(follower.strip())
            return " ".join(entry)
    raise AssertionError(f"no {key!r} entry in the TestingWorkflowState docstring")


def _stated_numbers(text: str) -> list[tuple[str, int]]:
    """Each run of digits in `text`, with the text before it.

    Issue references (`#2841`) and digits that are part of a name (`N5`) are
    not stated values and are skipped.
    """
    found = []
    i = 0
    while i < len(text):
        if not text[i].isdigit():
            i += 1
            continue
        j = i
        while j < len(text) and text[j].isdigit():
            j += 1
        before = text[:i]
        part_of_a_name = bool(before) and (before[-1].isalnum() or before[-1] in "#_")
        if not part_of_a_name:
            found.append((before, int(text[i:j])))
        i = j
    return found


def test_3010_r1_max_iterations_is_declared_once():
    """#3010 R1: the schema holds one `max_iterations` annotation, not two."""
    cls = _class_def("TestingWorkflowState")
    declarations = [
        node.lineno
        for node in cls.body
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id == "max_iterations"
    ]

    assert len(declarations) == 1, (
        f"max_iterations is declared {len(declarations)} times in "
        f"TestingWorkflowState, at lines {declarations}"
    )


def test_3010_r2_the_docstring_names_the_cap_constant_not_a_number():
    """#3010 R2: the docstring names DEFAULT_MAX_ITERATIONS; a number it gives
    for the cap is the constant's value, never the "default 10" it said."""
    doc = TestingWorkflowState.__doc__
    assert doc, (
        "TestingWorkflowState.__doc__ is empty: a statement above the class's "
        "string literal keeps it from being the docstring"
    )
    entry = _docstring_entry(doc, "max_iterations")

    assert "DEFAULT_MAX_ITERATIONS" in entry, entry
    assert "default 10" not in doc
    for before, value in _stated_numbers(entry):
        if before.rstrip().endswith("GREEN_ITERATION_CEILING ="):
            assert value == GREEN_ITERATION_CEILING, entry
        else:
            assert value == DEFAULT_MAX_ITERATIONS, (
                f"the docstring states {value} for the cap; "
                f"DEFAULT_MAX_ITERATIONS is {DEFAULT_MAX_ITERATIONS}: {entry}"
            )


def test_3010_r3_config_reviewer_example_is_the_seat_tables_spec():
    """#3010 R3: the `config_reviewer` comment does not offer `claude:opus`;
    its example is the test-plan reviewer's spec in the default profile."""
    lines = [
        line
        for line in STATE_PY.read_text(encoding="utf-8").splitlines()
        if "config_reviewer: str" in line
    ]
    assert len(lines) == 1, lines
    line = lines[0]
    reviewer_spec = seat_in(
        load_profile(builtin_path(DEFAULT_PROFILE)), "impl.test_plan.review"
    ).spec

    assert "claude:opus" not in line, line
    assert reviewer_spec in line, (
        f"the default profile's test-plan reviewer is {reviewer_spec!r}: {line}"
    )
