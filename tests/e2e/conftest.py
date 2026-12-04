"""Shared fixtures for E2E workflow tests.

Issue #438: Automated E2E Test for LLD Workflow (Mock Mode)
Issue #436: Automated E2E Test for Issue Workflow (Mock Mode)
"""

import subprocess
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from tests.model_call_guard import model_cli_name


# ------------------------------------------------------------------
# Path to the fixture file (relative to repo root)
# ------------------------------------------------------------------
FIXTURE_DIR = Path(__file__).resolve().parent.parent / "fixtures" / "lld_tracking"
MOCK_LLD_INPUT_PATH = FIXTURE_DIR / "mock_lld_input.md"

ISSUE_FIXTURE_DIR = Path(__file__).resolve().parent.parent / "fixtures" / "issue_workflow"
MOCK_BRIEF_PATH = ISSUE_FIXTURE_DIR / "mock_brief.md"

# Resolve the real AssemblyZero root for template loading
ASSEMBLYZERO_ROOT = Path(__file__).resolve().parent.parent.parent

# ------------------------------------------------------------------
# Known API key environment variable names to strip for REQ-2 tests
# ------------------------------------------------------------------
API_KEY_ENV_VARS = [
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "AZURE_OPENAI_API_KEY",
    "HUGGINGFACE_API_KEY",
    "COHERE_API_KEY",
    "AI21_API_KEY",
]


@pytest.fixture
def mock_workspace(tmp_path: Path) -> Path:
    """Create an isolated temporary workspace with required directory structure."""
    subdirs = [
        "docs/lld/active",
        "docs/lld/done",
        "docs/lineage/active",
        "data",
        "logs",
    ]
    for subdir in subdirs:
        (tmp_path / subdir).mkdir(parents=True, exist_ok=True)
    return tmp_path


@pytest.fixture
def mock_workflow_config(mock_workspace: Path) -> dict[str, Any]:
    """Return kwargs for create_initial_state with mock=True, auto=True."""
    return {
        "workflow_type": "lld",
        "assemblyzero_root": str(ASSEMBLYZERO_ROOT),
        "target_repo": str(mock_workspace),
        "drafter": "mock:draft",
        "reviewer": "mock:review",
        "gates_draft": False,
        "gates_verdict": False,
        "auto_mode": True,
        "mock_mode": True,
        "max_iterations": 5,
        "issue_number": 999,
    }


@pytest.fixture
def lld_input_fixture() -> str:
    """Load the mock LLD input content from fixtures."""
    return MOCK_LLD_INPUT_PATH.read_text(encoding="utf-8")


@pytest.fixture
def api_call_tracker() -> list[dict[str, Any]]:
    """A list that `run_workflow_to_completion` fills with each model CLI spawn."""
    return []


@contextmanager
def count_model_cli_calls(tracker: list[dict[str, Any]]) -> Iterator[None]:
    """Record every model CLI spawn into `tracker` while the block runs (#3282).

    Every transport reaches a model by spawning the `claude`, `agy` or `gemini`
    CLI (see `tests/model_call_guard.py`), so `Popen.__init__` and
    `subprocess.run` are wrapped, as the unit-tier guard wraps them. Here the
    point is to COUNT, not to refuse: the call goes ahead and is recorded, and
    the test's assertion on the count is what fails.

    `subprocess.run` spawns through `Popen`, so a spawn made by `run` is
    recorded once, by `run`, and its inner `Popen` is not counted again.
    """
    original_init = subprocess.Popen.__init__
    real_run = subprocess.run
    inside_run = threading.local()

    def _record(cmd: Any, via: str) -> None:
        name = model_cli_name(cmd)
        if name:
            tracker.append({"cli": name, "via": via, "command": repr(cmd)})

    def _init(self, cmd, *args, **kwargs):
        if not getattr(inside_run, "active", False):
            _record(cmd, "Popen")
        return original_init(self, cmd, *args, **kwargs)

    def _run(cmd, *args, **kwargs):
        _record(cmd, "run")
        inside_run.active = True
        try:
            return real_run(cmd, *args, **kwargs)
        finally:
            inside_run.active = False

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(subprocess.Popen, "__init__", _init)
        mp.setattr(subprocess, "run", _run)
        yield


@pytest.fixture
def issue_workspace(tmp_path: Path) -> Path:
    """Create an isolated workspace for issue workflow tests.

    Includes a brief file that the issue workflow's N0 node can read.
    """
    subdirs = [
        "docs/lineage/active",
        "data",
        "logs",
    ]
    for subdir in subdirs:
        (tmp_path / subdir).mkdir(parents=True, exist_ok=True)

    # Copy the mock brief into the workspace so load_input can find it
    brief_dest = tmp_path / "mock_brief.md"
    brief_dest.write_text(MOCK_BRIEF_PATH.read_text(encoding="utf-8"), encoding="utf-8")

    return tmp_path


@pytest.fixture
def issue_workflow_config(issue_workspace: Path) -> dict[str, Any]:
    """Return kwargs for create_initial_state for the issue workflow."""
    return {
        "workflow_type": "issue",
        "assemblyzero_root": str(ASSEMBLYZERO_ROOT),
        "target_repo": str(issue_workspace),
        "drafter": "mock:draft",
        "reviewer": "mock:review",
        "gates_draft": False,
        "gates_verdict": False,
        "auto_mode": True,
        "mock_mode": True,
        "max_iterations": 5,
        "brief_file": str(issue_workspace / "mock_brief.md"),
    }


def run_workflow_to_completion(
    config: dict[str, Any],
    workspace: Path,
    api_call_tracker: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute the requirements workflow graph to completion and return results.

    Args:
        config: kwargs dict for create_initial_state.
        workspace: Path to the workspace directory.
        api_call_tracker: Filled with one record per model CLI spawn during
            the run. A fresh list is used when none is passed.

    Returns a dict with keys:
        - final_state: Terminal LangGraph state dict
        - nodes_visited: Ordered list of graph node names executed
        - exit_status: "success" | "error"
        - artifacts: Dict of artifact name -> file path
        - duration_seconds: Wall-clock execution time
        - api_calls_made: Count of model CLI spawns observed during the run
          (should be 0 in mock mode), measured by `count_model_cli_calls`
    """
    tracker = [] if api_call_tracker is None else api_call_tracker
    with count_model_cli_calls(tracker):
        result = _run_requirements_graph(config, workspace)
    result["api_calls_made"] = len(tracker)
    return result


def _run_requirements_graph(
    config: dict[str, Any],
    workspace: Path,
) -> dict[str, Any]:
    """The graph run behind `run_workflow_to_completion`, without the count."""
    from assemblyzero.workflows.requirements.graph import create_requirements_graph
    from assemblyzero.workflows.requirements.state import create_initial_state
    from assemblyzero.workflows.requirements.step_budget import (
        DEFAULT_MAX_ITERATIONS,
        recursion_limit,
    )

    nodes_visited: list[str] = []
    start_time = time.monotonic()

    try:
        # Create the graph (takes no arguments)
        graph = create_requirements_graph()
        compiled = graph.compile()

        # Create initial state using the proper factory function
        initial_state = create_initial_state(**config)

        # Execute with streaming to capture node visit order.
        #
        # The step budget is DERIVED, never hand-rolled (#2280). `max_iterations`
        # is a loop cap -- how many revise rounds a loop may take -- while
        # `recursion_limit` is the super-step budget for the whole run. Setting
        # the second from the first capped this harness at five node executions,
        # which is fewer than the nine a clean pass costs, so every e2e mock run
        # died of GraphRecursionError before mechanical validation was reached.
        # `recursion_limit()` is the same single source the production callers
        # use (#2245), so a node added to the graph re-sizes this automatically.
        thread_config = {
            "recursion_limit": recursion_limit(
                max_iterations=config.get("max_iterations", DEFAULT_MAX_ITERATIONS)
            ),
        }

        final_state = {}
        for event in compiled.stream(
            initial_state, config=thread_config, stream_mode="updates"
        ):
            # Each event is a dict {node_name: state_update}
            for node_name in event:
                nodes_visited.append(node_name)
            final_state = event  # Last event contains terminal state

        # Try to get the complete final state via get_state
        try:
            full_state = compiled.get_state(thread_config)
            if full_state and hasattr(full_state, "values"):
                final_state = dict(full_state.values)
        except Exception:
            pass

        elapsed = time.monotonic() - start_time

        # Check for artifacts
        artifacts = {}
        lld_active_dir = workspace / "docs" / "lld" / "active"
        for lld_file in lld_active_dir.glob("*.md"):
            artifacts["lld_document"] = str(lld_file)
            break

        return {
            "final_state": final_state if isinstance(final_state, dict) else {},
            "nodes_visited": nodes_visited,
            "exit_status": "success",
            "artifacts": artifacts,
            "duration_seconds": elapsed,
        }

    except Exception as exc:
        elapsed = time.monotonic() - start_time
        return {
            "final_state": {"error_message": str(exc)},
            "nodes_visited": nodes_visited,
            "exit_status": "error",
            "artifacts": {},
            "duration_seconds": elapsed,
        }
