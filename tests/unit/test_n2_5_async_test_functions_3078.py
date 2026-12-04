"""N2.5 counts `async def test_*` as a test function (#3078).

`validate_scenario_coverage` collected test functions with
`isinstance(node, ast.FunctionDef)`. `ast.AsyncFunctionDef` is a sibling class,
not a subclass, so every scenario mapped to an async test read as missing: the
node routed `regenerate`, the scaffolder produced the same correct tests, and
the run halted at the cap calling them the wrong side. The walks over test
functions in this file now share one helper, `_test_function_nodes`, so a
further walk cannot see one kind and miss the other.
"""

from __future__ import annotations

import ast

from assemblyzero.workflows.testing.nodes import validate_tests_mechanical as n25
from assemblyzero.workflows.testing.nodes.validate_tests_mechanical import (
    validate_scenario_coverage,
    validate_test_structure,
    validate_tests_mechanical_node,
)

ASYNC_TEST = (
    "import asyncio\n\n\n"
    "async def test_reads_the_stream():\n"
    "    await asyncio.sleep(0)\n"
    "    assert True\n"
)


def _scenario(test_id: str, test_name: str) -> dict:
    return {"test_id": test_id, "test_name": test_name}


def test_a_scenario_mapped_to_an_async_test_is_covered():
    errors = validate_scenario_coverage(
        ASYNC_TEST, [_scenario("T1", "test_reads_the_stream")]
    )

    assert errors == []


def test_async_and_sync_tests_are_both_covered_and_a_real_miss_is_still_reported():
    source = (
        "import pytest\n\n\n"
        "async def test_a():\n    assert True\n\n\n"
        "def test_b():\n    assert True\n"
    )

    assert validate_scenario_coverage(
        source, [_scenario("T1", "test_a"), _scenario("T2", "test_b")]
    ) == []
    assert validate_scenario_coverage(
        source,
        [_scenario("T1", "test_a"), _scenario("T2", "test_b"), _scenario("T3", "test_c")],
    ) == ["Missing test function for scenario T3: test_c"]


def test_an_async_function_without_the_test_prefix_is_not_a_test():
    source = "import pytest\n\n\nasync def helper_x():\n    assert True\n"

    errors = validate_scenario_coverage(source, [_scenario("T1", "test_helper_x")])

    assert errors == ["Missing test function for scenario T1: test_helper_x"]


def test_an_async_scenario_passes_n2_5_end_to_end():
    """The node's whole pytest path: no Missing error, valid, continue."""
    state = {
        "generated_tests": ASYNC_TEST,
        "parsed_scenarios": {
            "scenarios": [_scenario("T1", "test_reads_the_stream")],
        },
        "scaffold_attempts": 0,
    }

    result = validate_tests_mechanical_node(state)

    errors = result["validation_result"]["errors"]
    assert not any("Missing test function" in e for e in errors), errors
    assert result["validation_result"]["is_valid"] is True, errors
    assert result["scaffold_route"] == "continue"


def test_validate_test_structure_still_reads_async_tests():
    """The structure walk moved onto the helper and still sees `async def`:
    a good async test passes, and an empty one is refused by name."""
    assert validate_test_structure(ASYNC_TEST, []) == []

    empty = "import pytest\n\n\nasync def test_nothing():\n    pass\n"
    assert validate_test_structure(empty, []) == [
        "Function 'test_nothing' has no assertions - only pass/docstring"
    ]


def test_the_helper_returns_both_kinds_of_test_function_in_walk_order():
    source = (
        "def test_sync():\n    assert True\n\n\n"
        "async def test_async():\n    assert True\n\n\n"
        "def helper():\n    pass\n\n\n"
        "async def helper_async():\n    pass\n\n\n"
        "class TestGroup:\n"
        "    async def test_in_class(self):\n        assert True\n"
    )

    nodes = n25._test_function_nodes(ast.parse(source))

    assert [node.name for node in nodes] == ["test_sync", "test_async", "test_in_class"]
    assert [type(node) for node in nodes] == [
        ast.FunctionDef, ast.AsyncFunctionDef, ast.AsyncFunctionDef,
    ]
