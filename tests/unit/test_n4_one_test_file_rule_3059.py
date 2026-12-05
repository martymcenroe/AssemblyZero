"""N4 counts a written test file by one rule, judged on the repo-relative
path, and reads the spec suite where N2 writes it (#3059).

`implement_code` asked "is this a test file" by two rules. The files it
registered in `test_files` were judged by `framework_ownership.is_test_file`
on the absolute path it wrote: a Python test had to sit under a `/tests/`
directory anywhere in that path. So on a `test/` layout a Python test N4
wrote never joined `test_files`, and under a checkout whose own path holds a
`tests` folder every `test_*.py` N4 wrote, source included, did. The plan
paths were judged by the #4697 matcher or `is_test_path`. One helper,
`_is_test_file`, now answers both, on the path made repo-relative.

The #2064 freeze and the #2866 failed-patch guard already share the #4697
matcher (PR #4841); test (d) pins them for a `test/` layout. Generation and
edit-script fixes are stood in for; nothing calls a model or runs a suite.
"""

from __future__ import annotations

import inspect
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from assemblyzero.workflows.testing import framework_detector
from assemblyzero.workflows.testing.nodes.implementation import (
    edit_script_fix,
    orchestrator,
)
from assemblyzero.workflows.testing.nodes.load_lld import _mock_load_lld
from assemblyzero.workflows.testing.test_locations import build_test_matcher

# Copied from test_vitest_empty_and_test_protection_4696_4697.py: a file large
# enough that a revision patches it by edit script.
BIG_PY = "# " + ("x" * 900) + "\n"

# The module, not the class: a class named Test* at module level is collected.
PYTEST_AT_ROOT = [
    {"framework": framework_detector.TestFramework.PYTEST.value, "working_directory": "."}
]


def _outside_any_tests_folder(tmp_path: Path) -> None:
    """The test cannot pass or fail by where pytest puts tmp_path."""
    assert "/tests/" not in tmp_path.as_posix(), (
        f"tmp_path {tmp_path} is inside a tests folder; this test needs it outside one"
    )


def _python_target(root: Path, tests_dir: str) -> Path:
    """A pytest project whose `testpaths` is `tests_dir`, one passing test in it."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "pyproject.toml").write_text(
        f"[tool.pytest.ini_options]\ntestpaths = [\"{tests_dir}\"]\n", encoding="utf-8"
    )
    (root / tests_dir).mkdir(exist_ok=True)
    (root / "src").mkdir(exist_ok=True)
    (root / tests_dir / "test_engine.py").write_text(
        "def test_engine():\n    assert True\n", encoding="utf-8"
    )
    return root


def _scaffolds(root: Path) -> list[str]:
    """What N2 left: pytest's stub scaffold, where `scaffold_path_for` puts it."""
    (root / "tests").mkdir(exist_ok=True)
    py = root / "tests" / "test_issue_7.py"
    py.write_text("def test_req_1():\n    assert False, 'TDD RED'\n", encoding="utf-8")
    return [str(py)]


def _implement(root: Path, plan: list[dict], test_files: list[str]) -> dict:
    """Copied from test_n4_registers_every_framework.py: N4 over a real git
    repository, generation stood in for."""
    subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
    loaded = _mock_load_lld({"issue_number": 7, "repo_root": str(root)})
    state = {
        **loaded,
        "issue_number": 7,
        "repo_root": str(root),
        "lld_content": "## 2.1 Files Changed\n",
        "files_to_modify": plan,
        "test_files": test_files,
        "iteration_count": 0,
        "audit_dir": str(root / "audit"),
    }

    def fake_generation(filepath, **kwargs):
        return f"# generated for {filepath}\n", True

    with patch.object(orchestrator, "generate_file_with_retry", fake_generation), \
         patch.object(orchestrator, "select_seat_for_file", return_value="impl.code"), \
         patch.object(orchestrator, "record_iteration_cost", return_value=0), \
         patch.object(orchestrator, "get_cumulative_cost", return_value=0.0):
        result = orchestrator.implement_code(state)
    return {**state, **result}


# ---------------------------------------------------------------------------
# (a) a Python test N4 writes on a `test/` layout joins test_files
# ---------------------------------------------------------------------------


def test_a_a_python_test_written_on_a_test_layout_is_registered(tmp_path):
    _outside_any_tests_folder(tmp_path)
    root = _python_target(tmp_path / "target", "test")
    plan = [
        {"path": "src/engine.py", "change_type": "Add", "description": "engine"},
        {"path": "test/test_replay.py", "change_type": "Add", "description": "tests"},
    ]
    state = _implement(root, plan, _scaffolds(root))

    assert state["error_message"] == ""
    assert state["test_files"] == [str(root / "test" / "test_replay.py")], (
        "the implementer's test under test/ replaces the stub scaffold (#460); "
        "before #3059 it was not counted and the stub list came back"
    )


# ---------------------------------------------------------------------------
# (b) the checkout's location does not change which files are tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("parent", ["plain", "tests"])
def test_b_the_checkout_location_does_not_change_the_registered_tests(tmp_path, parent):
    _outside_any_tests_folder(tmp_path)
    root = _python_target(tmp_path / parent / "target", "tests")
    plan = [
        {"path": "src/engine.py", "change_type": "Add", "description": "engine"},
        {"path": "src/test_data.py", "change_type": "Add", "description": "fixture data"},
        {"path": "tests/test_replay.py", "change_type": "Add", "description": "tests"},
    ]
    state = _implement(root, plan, _scaffolds(root))

    assert state["error_message"] == ""
    registered = [Path(f).relative_to(root).as_posix() for f in state["test_files"]]
    assert registered == ["tests/test_replay.py"], (
        f"under {parent}/: src/test_data.py is source, wherever the checkout sits"
    )


# ---------------------------------------------------------------------------
# (c) the helper, directly
# ---------------------------------------------------------------------------


def test_c_the_helper_judges_the_repo_relative_path(tmp_path):
    root = _python_target(tmp_path / "tests" / "repo", "tests")
    subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
    matcher = build_test_matcher(
        {"framework_configs": PYTEST_AT_ROOT, "test_files": []}, root
    )

    assert orchestrator._is_test_file("tests/unit/test_x.py", root, matcher) is True
    assert orchestrator._is_test_file(
        str(root / "tests" / "unit" / "test_x.py"), root, matcher
    ) is True
    assert orchestrator._is_test_file(
        str(root / "src" / "test_data.py"), root, matcher
    ) is False, "a root inside a tests folder makes no source file a test"
    assert orchestrator._is_test_file("web/tests/a.test.ts", root, matcher) is True, (
        "the JavaScript suffix rule stands, so the #4245 halt keeps its input"
    )
    assert orchestrator._is_test_file(str(root / "src" / "engine.py"), root, matcher) is False


# ---------------------------------------------------------------------------
# (d) the freeze and the failed-patch guard both hold on a `test/` layout
# ---------------------------------------------------------------------------


def _test_layout_with_big_files(tmp_path: Path) -> Path:
    root = _python_target(tmp_path / "target", "test")
    (root / "audit").mkdir()
    (root / "src" / "engine.py").write_text(
        BIG_PY + "def run():\n    return 0\n", encoding="utf-8"
    )
    (root / "test" / "test_y.py").write_text(
        BIG_PY + "def test_y():\n    assert True\n", encoding="utf-8"
    )
    subprocess.run(["git", "init", "-q", str(root)], check=True, capture_output=True)
    return root


def _revision_state(root: Path, **extra) -> dict:
    return {
        "repo_root": str(root),
        "lld_content": "## 2.1 Files\n",
        "files_to_modify": [
            {"path": "src/engine.py", "change_type": "Modify"},
            {"path": "test/test_y.py", "change_type": "Modify"},
        ],
        # Empty: the protection must come from testpaths, not from the spec's list.
        "test_files": [],
        "framework_configs": PYTEST_AT_ROOT,
        "iteration_count": 1,
        "audit_dir": str(root / "audit"),
        **extra,
    }


def test_d_freeze_tests_leaves_a_test_layout_test_unregenerated(tmp_path):
    root = _test_layout_with_big_files(tmp_path)
    before = (root / "test" / "test_y.py").read_bytes()
    regenerated: list[str] = []

    def fake_regen(filepath, **kwargs):
        regenerated.append(filepath)
        return "# rewritten\n", True

    state = _revision_state(root, freeze_tests=True, test_failure_summary="")
    with (
        patch.object(orchestrator, "generate_file_with_retry", fake_regen),
        patch.object(orchestrator, "select_seat_for_file", return_value="impl.code"),
        patch.object(orchestrator, "validate_files_to_modify", return_value=[]),
        patch.object(orchestrator, "record_iteration_cost", return_value=0),
        patch.object(orchestrator, "get_cumulative_cost", return_value=0.0),
    ):
        orchestrator.implement_code(state)

    assert "test/test_y.py" not in regenerated
    assert "src/engine.py" in regenerated
    assert (root / "test" / "test_y.py").read_bytes() == before


def test_d_a_failed_patch_leaves_a_test_layout_test_unchanged(tmp_path, capsys):
    root = _test_layout_with_big_files(tmp_path)
    before = (root / "test" / "test_y.py").read_bytes()
    regenerated: list[str] = []

    def failing_edit(filepath, **kwargs):
        return edit_script_fix.EditScriptOutcome(
            None, failures=["block 1: SEARCH text not found"]
        )

    def fake_regen(filepath, **kwargs):
        regenerated.append(filepath)
        return "# regenerated\n", True

    corpus = (
        "FAILED test/test_y.py::test_y\n"
        "  test/test_y.py:10: in test_y\n"
        "  src/engine.py:5: in run\n"
    )
    state = _revision_state(root, test_failure_summary=corpus)
    with (
        patch.object(orchestrator, "try_edit_script_fix", failing_edit),
        patch.object(orchestrator, "generate_file_with_retry", fake_regen),
        patch.object(orchestrator, "select_seat_for_file", return_value="impl.code"),
        patch.object(orchestrator, "validate_files_to_modify", return_value=[]),
        patch.object(orchestrator, "record_iteration_cost", return_value=0),
        patch.object(orchestrator, "get_cumulative_cost", return_value=0.0),
    ):
        orchestrator.implement_code(state)

    out = capsys.readouterr().out
    assert "test/test_y.py" not in regenerated
    assert (root / "test" / "test_y.py").read_bytes() == before
    assert out.count("patch failed on a test file; left unchanged") == 1


# ---------------------------------------------------------------------------
# (e) the spec suite is read where N2 writes it, by the one function that says
# ---------------------------------------------------------------------------


def test_e_implement_code_reads_the_spec_suite_through_scaffold_path_for():
    source = inspect.getsource(orchestrator.implement_code)
    assert "scaffold_path_for(" in source
    assert '/ "tests" /' not in source, (
        "the spec suite's path has one home, scaffold_path_for (#3059)"
    )
