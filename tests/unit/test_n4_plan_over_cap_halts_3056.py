"""#3056: a plan over N4's file cap halts and names what it would have dropped.

``implement_code`` cut the plan to its first fifty files with no message,
printed the cut count as "Files to implement", and built ``planned_paths``
after the cut, so the import validator refused imports of the dropped files.

What is now true: a plan over ``MAX_PLAN_FILES`` (50) stops N4 before any model
call, with an ERROR line on stderr and an ``error_message`` that names every
file past the cap and says "Split the issue"; a plan of exactly fifty proceeds;
the halt is a registered ``error_message`` site in ``gate_registry.py``.

Real git and real files in ``tmp_path``; the model is the ``FakeModel`` seam
the N4 tests already use.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from assemblyzero.core.gate_registry import (
    ACTION_HALT,
    GATE_REGISTRY,
    JUDGES_UPSTREAM,
    scan_halt_sites,
)
from assemblyzero.workflows.testing.nodes.implementation import (
    claude_client,
    orchestrator,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
ISSUE = 7
VALID = "```python\ndef value():\n    return 1\n\n\ndef double():\n    return value() * 2\n```"


class FakeModel:
    """Stands in for ``call_claude_for_file``: queued replies, then VALID."""

    def __init__(self) -> None:
        self.replies: list = []
        self.calls: list[dict] = []

    def __call__(self, prompt="", file_path="", seat=None, system_prompt="", **kw):
        self.calls.append({"prompt": prompt, "file_path": file_path, "seat": seat})
        if self.replies:
            reply = self.replies.pop(0)
            if isinstance(reply, BaseException):
                raise reply
            return reply
        return VALID, ""


@pytest.fixture(autouse=True)
def model(monkeypatch):
    fake = FakeModel()
    monkeypatch.setattr(orchestrator, "call_claude_for_file", fake)

    def refuse(*_a, **_k):
        raise AssertionError("a real model transport was reached")

    monkeypatch.setattr(claude_client, "get_provider", refuse)
    monkeypatch.setattr(orchestrator, "record_iteration_cost", lambda state: 0)
    monkeypatch.setattr(orchestrator, "get_cumulative_cost", lambda: 0.0)
    return fake


@pytest.fixture
def repo(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, capture_output=True)
    return tmp_path


def _state(repo: Path, files: list[dict], **overrides) -> dict:
    state = {
        "repo_root": str(repo),
        "issue_number": ISSUE,
        "lld_content": "## 2.1 Files\n",
        "files_to_modify": files,
        "test_files": [],
        "iteration_count": 0,
        "audit_dir": str(repo / "no-audit"),
    }
    state.update(overrides)
    return state


def _plan(n: int) -> list[dict]:
    return [
        {"path": f"src/pkg/mod_{i:02d}.py", "change_type": "Add"} for i in range(1, n + 1)
    ]


def _error_lines(err: str) -> list[str]:
    return [line for line in err.splitlines() if line.startswith("ERROR")]


def _written(repo: Path) -> list[Path]:
    return sorted(p for p in (repo / "src").rglob("*.py")) if (repo / "src").exists() else []


class TestAPlanOverTheCapHalts:
    def test_fifty_one_files_halt_before_any_model_call(self, repo, model):
        result = orchestrator.implement_code(_state(repo, _plan(51)))

        message = result["error_message"]
        assert "src/pkg/mod_51.py" in message
        assert "Split the issue" in message
        assert result["implementation_files"] == []
        assert model.calls == []
        assert _written(repo) == []

    def test_the_message_names_exactly_the_files_past_the_cap(self, repo, model):
        result = orchestrator.implement_code(_state(repo, _plan(55)))

        message = result["error_message"]
        assert "55 files" in message
        assert str(orchestrator.MAX_PLAN_FILES) in message
        for i in range(51, 56):
            assert f"src/pkg/mod_{i:02d}.py" in message
        for i in range(1, 51):
            assert f"src/pkg/mod_{i:02d}.py" not in message
        assert model.calls == []

    def test_the_halt_is_an_error_line_on_stderr(self, repo, capsys):
        orchestrator.implement_code(_state(repo, _plan(51)))

        errors = _error_lines(capsys.readouterr().err)
        assert any(
            "src/pkg/mod_51.py" in line and "Split the issue" in line for line in errors
        ), errors

    def test_the_cap_is_fifty(self):
        assert orchestrator.MAX_PLAN_FILES == 50


class TestAPlanAtTheCapProceeds:
    """Guard: passes before the change and after it."""

    def test_fifty_files_reach_the_model(self, repo, model):
        result = orchestrator.implement_code(_state(repo, _plan(50)))

        assert model.calls, "a plan of fifty never reached the model"
        assert "Split the issue" not in (result.get("error_message") or "")


class TestTheHaltIsRegistered:
    def test_the_walker_finds_the_site_and_a_halt_row_names_it(self):
        sites, _coverage = scan_halt_sites(REPO_ROOT)
        ours = [
            s for s in sites
            if s.path.endswith("implementation/orchestrator.py")
            and s.qualname == "implement_code"
            and "Plan has" in s.head
        ]
        assert len(ours) == 1, [(s.key, s.head[:60]) for s in sites if "orchestrator" in s.path]

        rows = [g for g in GATE_REGISTRY if ours[0].key in g.sites]
        assert len(rows) == 1, ours[0].key
        assert rows[0].action == ACTION_HALT
        assert rows[0].judges == JUDGES_UPSTREAM
        assert rows[0].stage == "impl"
