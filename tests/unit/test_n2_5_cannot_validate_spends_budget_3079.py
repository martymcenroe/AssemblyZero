"""N2.5's halt when a scaffold cannot be validated spends budget and replaces
the last attempt's errors (#3079).

#3081 made the halt fail closed: `is_valid` False, `scaffold_route` escalate,
HALT. Two things were left: no test read the attempt count it spends, and the
halt left `scaffold_validation_errors` as the previous attempt wrote it, so
after the halt the state named reasons that were not the reason the run
stopped. Every test here starts from an attempt already spent and a stale
error in state, so the spend and the replacement are both visible.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from assemblyzero.workflows.testing.graph import route_after_validate
from assemblyzero.workflows.testing.nodes.load_lld import _mock_load_lld
from assemblyzero.workflows.testing.nodes.validate_tests_mechanical import (
    DETERMINISTIC_FAILURE,
    validate_tests_mechanical_node,
)
from assemblyzero.workflows.testing.runners import jest_runner

STALE = "stale error from the last attempt"

VITEST_AT_ROOT = {"framework": "vitest", "coverage_type": "line",
                  "test_file_extension": ".test.ts", "working_directory": None}

GOOD_TS = (
    "import { describe, it, expect } from 'vitest';\n\n"
    "describe('engine', () => {\n"
    "  it('replays', () => {\n"
    "    expect(replay([])).toEqual([]);\n"
    "  });\n"
    "});\n"
)


def _vitest_target(root: Path) -> Path:
    (root / "package.json").write_text(
        json.dumps({"scripts": {"test": "vitest run"}}), encoding="utf-8"
    )
    (root / "vitest.config.ts").write_text("export default {}\n", encoding="utf-8")
    return root


def _mixed_target(root: Path) -> Path:
    (root / "pyproject.toml").write_text("[tool.pytest.ini_options]\n", encoding="utf-8")
    (root / "tests").mkdir()
    (root / "tests" / "test_engine.py").write_text(
        "def test_engine():\n    assert True\n", encoding="utf-8"
    )
    web = root / "web"
    web.mkdir()
    (web / "package.json").write_text(
        json.dumps({"scripts": {"test": "vitest run"}}), encoding="utf-8"
    )
    (web / "vitest.config.ts").write_text("export default {}\n", encoding="utf-8")
    return root


def _npx(present: bool = True):
    return patch.object(
        jest_runner.shutil, "which", return_value="/usr/bin/npx" if present else None
    )


def _vitest_state(root: Path) -> dict:
    """A vitest target with a good scaffold on disk, one attempt spent and a
    stale error left in state by that attempt."""
    test_file = root / "tests" / "issue_7.test.ts"
    test_file.parent.mkdir()
    test_file.write_text(GOOD_TS, encoding="utf-8")
    return {
        "repo_root": str(root),
        "framework_config": VITEST_AT_ROOT,
        "framework_configs": [VITEST_AT_ROOT],
        "test_files": [str(test_file)],
        "generated_tests": GOOD_TS,
        "scaffold_attempts": 1,
        "scaffold_validation_errors": [STALE],
    }


def _assert_errors_replaced(result: dict) -> None:
    errors = result["scaffold_validation_errors"]
    assert errors == [result["error_message"]], errors
    assert STALE not in errors


def test_a_validator_that_cannot_be_built_spends_one_attempt(tmp_path):
    state = _vitest_state(_vitest_target(tmp_path))

    with _npx(present=False):
        result = validate_tests_mechanical_node(state)

    assert result["scaffold_attempts"] == 2


def test_a_validator_that_cannot_be_built_replaces_the_stale_errors(tmp_path):
    state = _vitest_state(_vitest_target(tmp_path))

    with _npx(present=False):
        result = validate_tests_mechanical_node(state)

    _assert_errors_replaced(result)


def test_a_validator_that_cannot_be_built_still_halts_by_name(tmp_path):
    state = _vitest_state(_vitest_target(tmp_path))

    with _npx(present=False):
        result = validate_tests_mechanical_node(state)

    assert result["validation_result"]["is_valid"] is False
    assert result["scaffold_route"] == "escalate"
    assert result["next_node"] == "end"
    assert result["error_message"].startswith(DETERMINISTIC_FAILURE)
    assert "npx" in result["error_message"]
    assert result["validation_result"]["errors"] == [result["error_message"]]
    assert route_after_validate({**state, **result}) == "HALT"


def test_with_two_frameworks_the_halt_spends_and_replaces_too(tmp_path):
    """The mixed path halts before the pytest checks run: the vitest
    validator is built for the TypeScript file and cannot be."""
    root = _mixed_target(tmp_path)
    loaded = _mock_load_lld({"issue_number": 7, "repo_root": str(root)})
    py_content = (
        "import pytest\nfrom app.engine import replay\n\n\n"
        "def test_replay():\n    assert replay([]) == []\n"
    )
    py_file = root / "tests" / "test_issue_7.py"
    py_file.write_text(py_content, encoding="utf-8")
    ts_file = root / "web" / "tests" / "issue_7.test.ts"
    ts_file.parent.mkdir()
    ts_file.write_text(GOOD_TS, encoding="utf-8")
    state = {
        **loaded, "repo_root": str(root),
        "test_files": [str(py_file), str(ts_file)],
        "generated_tests": py_content,
        "scaffold_attempts": 1,
        "scaffold_validation_errors": [STALE],
    }

    with _npx(present=False):
        result = validate_tests_mechanical_node(state)

    assert result["validation_result"]["is_valid"] is False
    assert "npx" in result["error_message"]
    assert result["scaffold_attempts"] == 2
    _assert_errors_replaced(result)
    assert route_after_validate({**state, **result}) == "HALT"


@patch("assemblyzero.workflows.testing.nodes.validate_tests_mechanical.get_runner")
def test_an_unknown_framework_takes_the_same_halt(mock_get_runner, tmp_path):
    """`get_runner` is the seam the node calls; a ValueError from it is the
    unknown-framework case the issue names."""
    mock_get_runner.side_effect = ValueError("no such framework")
    state = _vitest_state(_vitest_target(tmp_path))

    result = validate_tests_mechanical_node(state)

    assert "no such framework" in result["error_message"]
    assert result["scaffold_route"] == "escalate"
    assert result["scaffold_attempts"] == 2
    _assert_errors_replaced(result)


def test_a_validation_that_runs_and_passes_clears_the_errors(tmp_path):
    """The other outcome stays distinct: the same state validated for real
    spends the same attempt and leaves no errors."""
    state = _vitest_state(_vitest_target(tmp_path))

    with _npx():
        result = validate_tests_mechanical_node(state)

    assert result["validation_result"]["is_valid"] is True, result["validation_result"]
    assert result["scaffold_validation_errors"] == []
    assert result["scaffold_attempts"] == 2
