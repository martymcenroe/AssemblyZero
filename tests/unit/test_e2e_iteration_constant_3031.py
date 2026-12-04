"""N6's iteration fallback is the one declared constant (#3031).

N6 read the shared ``max_iterations`` cap with a fallback of its own,
``DEFAULT_E2E_MAX_ITERATIONS = 5``, a third inlined copy of the number #2344
made single-source as ``state.DEFAULT_MAX_ITERATIONS``. The two were equal by
hand. These tests pin that N6 imports the declared constant and that its
fallback follows it.
"""

from __future__ import annotations

import ast
import importlib
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from assemblyzero.workflows.testing import state as state_module

# The package re-exports the node FUNCTION under the module's name.
mod = importlib.import_module("assemblyzero.workflows.testing.nodes.e2e_validation")

pytestmark = pytest.mark.usefixtures("target_can_run_pytest")  # #4490: the runs here are faked


@pytest.fixture(autouse=True)
def audit_log(tmp_path: Path, monkeypatch) -> Path:
    """The failing run logs ``e2e_failed``; keep it out of the real home."""
    log = tmp_path / "home-audit" / "workflow-audit.jsonl"
    monkeypatch.setattr(
        "assemblyzero.workflows.testing.audit.WORKFLOW_AUDIT_FILE", log
    )
    return log


def _proc(returncode: int, stdout: str = "", stderr: str = ""):
    return subprocess.CompletedProcess(["poetry"], returncode, stdout, stderr)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "audit").mkdir()
    return tmp_path


def _state(repo: Path, **overrides) -> dict:
    """No ``max_iterations`` key: the fallback is what these tests read."""
    state = {
        "issue_number": 7,
        "repo_root": str(repo),
        "audit_dir": str(repo / "audit"),
        "test_files": [str(repo / "tests" / "test_unit.py")],
        "iteration_count": 0,
    }
    state.update(overrides)
    return state


def _run(repo, capsys, reply, **overrides):
    """Run N6 with pytest's reply; return (result, stderr)."""
    replies = reply if isinstance(reply, list) else [reply]

    def fake(*args, **kwargs):
        value = replies.pop(0)
        if isinstance(value, BaseException):
            raise value
        return value

    with patch.object(mod, "run_command", side_effect=fake), \
         patch.object(mod, "check_circuit_breaker", return_value=(False, "")):
        result = mod.e2e_validation(_state(repo, **overrides))
    return result, capsys.readouterr().err


def test_3031_a_the_local_constant_is_gone_and_the_declared_one_is_imported():
    assert not hasattr(mod, "DEFAULT_E2E_MAX_ITERATIONS")
    assert mod.DEFAULT_MAX_ITERATIONS is state_module.DEFAULT_MAX_ITERATIONS
    # Two equal ints are the same object, so also read the source: the name
    # must come from the state module, not be assigned here again.
    tree = ast.parse(Path(mod.__file__).read_text(encoding="utf-8"))
    imported = [
        alias.name
        for node in tree.body
        if isinstance(node, ast.ImportFrom)
        and node.module == "assemblyzero.workflows.testing.state"
        for alias in node.names
    ]
    assert "DEFAULT_MAX_ITERATIONS" in imported
    assigned = [
        target.id
        for node in tree.body
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name)
    ]
    assert "DEFAULT_MAX_ITERATIONS" not in assigned
    assert "DEFAULT_E2E_MAX_ITERATIONS" not in assigned


def test_3031_b_the_fallback_caps_at_the_declared_constant(repo, capsys):
    cap = state_module.DEFAULT_MAX_ITERATIONS
    result, _ = _run(repo, capsys, _proc(1, "1 failed"), iteration_count=cap)
    assert result["error_message"] == f"E2E failed after {cap} iterations"
    assert result.get("next_node") is None


def test_3031_b_one_below_the_declared_constant_loops(repo, capsys):
    cap = state_module.DEFAULT_MAX_ITERATIONS
    result, _ = _run(repo, capsys, _proc(1, "1 failed"), iteration_count=cap - 1)
    assert result["next_node"] == "N4_implement_code"
    assert result["error_message"] == ""
    assert result["iteration_count"] == cap


def test_3031_c_the_fallback_follows_the_declared_constant(repo, capsys):
    """Fails while N6 keeps a constant of its own: the name is not there to
    patch, and if it were inlined the cap would not move with it."""
    with patch.object(mod, "DEFAULT_MAX_ITERATIONS", 2):
        result, _ = _run(repo, capsys, _proc(1, "1 failed"), iteration_count=2)
    assert result["error_message"] == "E2E failed after 2 iterations"
