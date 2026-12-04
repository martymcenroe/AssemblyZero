"""The e2e harness counts model CLI spawns instead of reporting a constant (#3282).

`run_workflow_to_completion` used to return `"api_calls_made": 0` from both
paths, so the mock-mode assertions read `0 == 0`. These tests spawn a harmless
script named `claude` in `tmp_path` -- a real child process that does nothing
and exits 0 -- and require the count to see it.

They live in tests/e2e/ because the unit tier's guard refuses any spawn of a
model CLI name, this harmless one included.
"""

import subprocess
import sys
from pathlib import Path

import pytest

from tests.e2e import conftest as e2e_harness

pytestmark = pytest.mark.e2e


@pytest.fixture
def harmless_claude(tmp_path: Path) -> Path:
    """An executable named `claude` that does nothing and exits 0."""
    script = tmp_path / "claude"
    script.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    script.chmod(0o755)
    return script


def test_a_run_spawn_is_counted_once(harmless_claude: Path) -> None:
    tracker: list = []
    with e2e_harness.count_model_cli_calls(tracker):
        done = subprocess.run([str(harmless_claude)], check=False)
    assert done.returncode == 0
    assert [entry["cli"] for entry in tracker] == ["claude"]
    assert tracker[0]["via"] == "run"


def test_a_popen_spawn_is_counted(harmless_claude: Path) -> None:
    tracker: list = []
    with e2e_harness.count_model_cli_calls(tracker):
        assert subprocess.Popen([str(harmless_claude)]).wait() == 0
    assert [entry["via"] for entry in tracker] == ["Popen"]


def test_other_commands_are_not_counted() -> None:
    tracker: list = []
    with e2e_harness.count_model_cli_calls(tracker):
        subprocess.run([sys.executable, "--version"], check=True, capture_output=True)
    assert tracker == []


def test_spawns_after_the_block_are_not_counted(harmless_claude: Path) -> None:
    tracker: list = []
    with e2e_harness.count_model_cli_calls(tracker):
        pass
    subprocess.run([str(harmless_claude)], check=False)
    assert tracker == []


def test_the_harness_reports_the_spawns_its_graph_made(
    harmless_claude: Path,
    mock_workspace: Path,
    mock_workflow_config: dict,
    monkeypatch: pytest.MonkeyPatch,
    api_call_tracker: list,
) -> None:
    """A graph whose one node spawns `claude` is reported as one call, not 0."""
    from langgraph.graph import END, START, StateGraph

    from assemblyzero.workflows.requirements import graph as graph_module
    from assemblyzero.workflows.requirements.state import RequirementsWorkflowState

    def spawning_node(_state: RequirementsWorkflowState) -> dict:
        subprocess.run([str(harmless_claude)], check=True)
        return {}

    def one_node_graph() -> StateGraph:
        built = StateGraph(RequirementsWorkflowState)
        built.add_node("spawn", spawning_node)
        built.add_edge(START, "spawn")
        built.add_edge("spawn", END)
        return built

    monkeypatch.setattr(graph_module, "create_requirements_graph", one_node_graph)

    result = e2e_harness.run_workflow_to_completion(
        config=mock_workflow_config,
        workspace=mock_workspace,
        api_call_tracker=api_call_tracker,
    )

    assert result["exit_status"] == "success", result["final_state"]
    assert result["nodes_visited"] == ["spawn"]
    assert result["api_calls_made"] == 1
    assert [entry["cli"] for entry in api_call_tracker] == ["claude"]


def test_the_harness_counts_without_a_tracker_passed(
    harmless_claude: Path,
    mock_workspace: Path,
    mock_workflow_config: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The callers that pass no tracker still get a measured count."""
    from langgraph.graph import END, START, StateGraph

    from assemblyzero.workflows.requirements import graph as graph_module
    from assemblyzero.workflows.requirements.state import RequirementsWorkflowState

    def spawning_node(_state: RequirementsWorkflowState) -> dict:
        subprocess.Popen([str(harmless_claude)]).wait()
        return {}

    def one_node_graph() -> StateGraph:
        built = StateGraph(RequirementsWorkflowState)
        built.add_node("spawn", spawning_node)
        built.add_edge(START, "spawn")
        built.add_edge("spawn", END)
        return built

    monkeypatch.setattr(graph_module, "create_requirements_graph", one_node_graph)

    result = e2e_harness.run_workflow_to_completion(
        config=mock_workflow_config, workspace=mock_workspace
    )

    assert result["api_calls_made"] == 1
