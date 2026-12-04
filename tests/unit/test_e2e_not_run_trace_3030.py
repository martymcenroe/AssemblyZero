"""N6 leaves a trace when no E2E test is collected (#3030).

A run with no E2E or integration file and no marked test goes on to finalize
(#3585 pins that as deliberate). It used to write no workflow-execution event
and no state key, so the run record held no E2E trace at all: the same as a
skipped node or a lost write. These tests pin the ``e2e_not_run`` event, the
``e2e_verdict`` state key, and that the other outcomes stay distinct.

Every test points the central audit log at a file under ``tmp_path`` first, so
no test writes the real home.
"""

from __future__ import annotations

import ast
import importlib
import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from assemblyzero.workflows.testing import state as state_module
from assemblyzero.workflows.testing.audit import WorkflowAuditError

# The package re-exports the node FUNCTION under the module's name.
mod = importlib.import_module("assemblyzero.workflows.testing.nodes.e2e_validation")

pytestmark = pytest.mark.usefixtures("target_can_run_pytest")  # #4490: the runs here are faked

REASON = "no tests matched the e2e/integration markers"


@pytest.fixture(autouse=True)
def audit_log(tmp_path: Path, monkeypatch) -> Path:
    log = tmp_path / "home-audit" / "workflow-audit.jsonl"
    monkeypatch.setattr(
        "assemblyzero.workflows.testing.audit.WORKFLOW_AUDIT_FILE", log
    )
    return log


def _events(log: Path) -> list[dict]:
    if not log.exists():
        return []
    return [
        json.loads(line)
        for line in log.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _proc(returncode: int, stdout: str = "", stderr: str = ""):
    return subprocess.CompletedProcess(["poetry"], returncode, stdout, stderr)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "audit").mkdir()
    return tmp_path


def _state(repo: Path, **overrides) -> dict:
    state = {
        "issue_number": 7,
        "repo_root": str(repo),
        "audit_dir": str(repo / "audit"),
        "test_files": [str(repo / "tests" / "test_unit.py")],
        "iteration_count": 0,
        "max_iterations": 3,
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


def _assert_one_not_run_event(log: Path) -> None:
    events = _events(log)
    not_run = [e for e in events if e["event"] == "e2e_not_run"]
    assert len(events) == 1, events
    assert len(not_run) == 1, events
    event = not_run[0]
    assert event["workflow_type"] == "testing"
    assert event["issue_number"] == 7
    assert event["details"]["reason"] == REASON


def test_3030_a_exit_5_writes_an_e2e_not_run_event(repo, capsys, audit_log):
    _run(repo, capsys, _proc(5, "3 deselected in 0.01s"))
    _assert_one_not_run_event(audit_log)


def test_3030_b_the_string_fallback_writes_an_e2e_not_run_event(
    repo, capsys, audit_log
):
    _run(repo, capsys, _proc(1, "collected 0 items"))
    _assert_one_not_run_event(audit_log)


def test_3030_c_the_not_run_return_carries_the_verdict(repo, capsys):
    result, err = _run(repo, capsys, _proc(5, "3 deselected in 0.01s"))
    assert result["e2e_verdict"] == "not_run"
    assert result["next_node"] == "N7_finalize"
    assert result["error_message"] == ""
    assert err == ""


def test_3030_d_named_e2e_files_that_collect_nothing_still_halt_untraced(
    repo, capsys, audit_log
):
    e2e = str(repo / "tests" / "e2e" / "test_flow.py")
    result, _ = _run(repo, capsys, _proc(5, "5 deselected in 0.01s"), test_files=[e2e])
    assert e2e in result["error_message"]
    assert "e2e_verdict" not in result
    assert [e for e in _events(audit_log) if e["event"] == "e2e_not_run"] == []


def test_3030_e_a_passing_run_logs_complete_not_not_run(repo, capsys, audit_log):
    result, _ = _run(repo, capsys, _proc(0, "2 passed in 0.01s"))
    assert result["next_node"] == "N7_finalize"
    events = [e["event"] for e in _events(audit_log)]
    assert events == ["e2e_complete"]


def test_3030_e_a_failing_run_logs_failed_not_not_run(repo, capsys, audit_log):
    result, _ = _run(repo, capsys, _proc(1, "1 failed in 0.01s"))
    assert result["next_node"] == "N4_implement_code"
    events = [e["event"] for e in _events(audit_log)]
    assert events == ["e2e_failed"]


def test_3030_f_a_lost_not_run_event_is_loud(repo, capsys, tmp_path, monkeypatch):
    """The log's directory is a regular file, so the write really fails."""
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("a file, not a directory\n", encoding="utf-8")
    monkeypatch.setattr(
        "assemblyzero.workflows.testing.audit.WORKFLOW_AUDIT_FILE",
        blocker / "workflow-audit.jsonl",
    )
    with pytest.raises(WorkflowAuditError) as caught:
        _run(repo, capsys, _proc(5, "3 deselected in 0.01s"))
    assert "'e2e_not_run'" in str(caught.value)
    assert "#7" in str(caught.value)


def test_3030_g_e2e_verdict_is_declared_once():
    tree = ast.parse(Path(state_module.__file__).read_text(encoding="utf-8"))
    cls = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "TestingWorkflowState"
    )
    declared = [
        node.target.id
        for node in cls.body
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
    ]
    assert declared.count("e2e_verdict") == 1
    # The graph keeps only the keys the schema declares (#2018).
    assert "e2e_verdict" in state_module.TestingWorkflowState.__annotations__
