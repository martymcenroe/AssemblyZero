"""Regression tests for the entry points' telemetry.

- #3232 telemetry names the repository a run targets, not this one: the
  ``track_tool`` events of the implementation and requirements entry points,
  and the ``workflow.cost`` events of all three pipeline stages.
- #4913 four tools called ``sys.exit`` inside ``with track_tool(``, so their
  telemetry recorded ``tool.start`` and never ``tool.complete`` or a duration.

The entry points run as real child processes with a home directory of their
own in tmp_path, so their telemetry lands there, gh finds no login, and the
alert channel resolves no sender: each workflow entry refuses at its start-up
check before any node, model call or alert. No workflow runs.
"""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from assemblyzero.telemetry import emitter

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS = REPO_ROOT / "tools"

# Removed from the child's environment: no GitHub login, no alert sender and
# no AWS credentials can reach it, so nothing it does leaves the machine.
_SCRUBBED = (
    "GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "CLAUDECODE",
    "AZ_OPERATOR_EMAIL_FROM", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN", "AWS_PROFILE", "AWS_DEFAULT_PROFILE",
    "AWS_SHARED_CREDENTIALS_FILE", "AWS_CONFIG_FILE", "ASSEMBLYZERO_ROOT",
)


def _child_env(home: Path) -> dict[str, str]:
    env = dict(os.environ)
    for name in _SCRUBBED:
        env.pop(name, None)
    home.mkdir(parents=True, exist_ok=True)
    gh_config = home / "gh-config"
    gh_config.mkdir(exist_ok=True)
    env.update({
        "HOME": str(home),
        "USERPROFILE": str(home),
        "GH_CONFIG_DIR": str(gh_config),
        "ASSEMBLYZERO_TELEMETRY": "1",
        "PYTHONUNBUFFERED": "1",
        # The child must find no repository above tmp_path.
        "GIT_CEILING_DIRECTORIES": str(home.parent),
    })
    return env


def _run_tool(tmp_path: Path, script: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(TOOLS / script), *args],
        cwd=str(tmp_path),
        env=_child_env(tmp_path / "home"),
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )


def _buffered(buffer_dir: Path) -> list[dict]:
    return [
        json.loads(line)
        for path in sorted(buffer_dir.glob("*.jsonl"))
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _git_init(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True, capture_output=True)
    return path


# ---------------------------------------------------------------------------
# #4913 requirement 1, and #3232 for the two track_tool entry points that
# take --repo: each child records tool.start then tool.complete, with a
# duration, under the repository the run targets.
# ---------------------------------------------------------------------------

_REFUSAL = "the operator alert channel cannot work, so the run refuses to start"

# (script, tool name, arguments, expected repo, text the quick exit prints)
_ENTRY_CASES = [
    pytest.param(
        "github_protection_audit.py", "github_protection_audit", [],
        "AssemblyZero", "specify --audit, --probe, --hooks",
        id="github_protection_audit",
    ),
    pytest.param(
        "run_implement_from_lld.py", "run_implement_from_lld",
        ["--issue", "1", "--repo", "{target}"],
        "impl-target", _REFUSAL,
        id="run_implement_from_lld",
    ),
    pytest.param(
        "run_requirements_workflow.py", "run_requirements_workflow",
        ["--type", "lld", "--issue", "1", "--repo", "{target}"],
        "lld-target", _REFUSAL,
        id="run_requirements_workflow",
    ),
    pytest.param(
        "run_scout_workflow.py", "run_scout_workflow", ["--topic", "x"],
        "AssemblyZero", _REFUSAL,
        id="run_scout_workflow",
    ),
]


class TestEntryPointsRecordCompletion4913:
    @pytest.mark.parametrize("script,tool,args,repo,says", _ENTRY_CASES)
    def test_quick_exit_records_start_then_complete(
        self, tmp_path, script, tool, args, repo, says,
    ):
        target = _git_init(tmp_path / repo)
        argv = [a.replace("{target}", str(target)) for a in args]

        proc = _run_tool(tmp_path, script, *argv)

        assert proc.returncode == 1, proc.stdout + proc.stderr
        assert says in proc.stdout + proc.stderr
        events = _buffered(tmp_path / "home" / ".assemblyzero" / "telemetry-buffer")
        assert [e["event_type"] for e in events] == ["tool.start", "tool.complete"]
        assert {e["metadata"]["tool_name"] for e in events} == {tool}
        assert {e["repo"] for e in events} == {repo}
        assert isinstance(events[1]["metadata"]["duration_ms"], int)

    def test_requirements_names_the_working_directory_repo_without_repo_flag(
        self, tmp_path,
    ):
        work = _git_init(tmp_path / "cwd-target")
        proc = subprocess.run(
            [sys.executable, str(TOOLS / "run_requirements_workflow.py"),
             "--type", "lld", "--issue", "1"],
            cwd=str(work),
            env=_child_env(tmp_path / "home"),
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )

        assert proc.returncode == 1, proc.stdout + proc.stderr
        events = _buffered(tmp_path / "home" / ".assemblyzero" / "telemetry-buffer")
        assert [e["event_type"] for e in events] == ["tool.start", "tool.complete"]
        assert {e["repo"] for e in events} == {"cwd-target"}


# ---------------------------------------------------------------------------
# #4913 requirement 2: no sys.exit inside a `with track_tool(` block
# ---------------------------------------------------------------------------


def _is_track_tool(expr: ast.expr) -> bool:
    if not isinstance(expr, ast.Call):
        return False
    func = expr.func
    return (isinstance(func, ast.Name) and func.id == "track_tool") or (
        isinstance(func, ast.Attribute) and func.attr == "track_tool"
    )


def _is_sys_exit(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "exit"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "sys"
    )


def sys_exit_inside_track_tool(source: str, filename: str) -> list[int]:
    """Line numbers of each ``sys.exit(...)`` call inside a ``with`` block
    that opens ``track_tool(...)``."""
    lines: list[int] = []
    for node in ast.walk(ast.parse(source, filename=filename)):
        if not isinstance(node, (ast.With, ast.AsyncWith)):
            continue
        if not any(_is_track_tool(item.context_expr) for item in node.items):
            continue
        for statement in node.body:
            lines.extend(n.lineno for n in ast.walk(statement) if _is_sys_exit(n))
    return lines


class TestNoSysExitInsideTrackTool4913:
    def test_guard_finds_the_pattern_it_forbids(self):
        source = (
            "import sys\n"
            "with track_tool('t', repo='r'):\n"
            "    sys.exit(main())\n"
            "with telemetry.track_tool('t'):\n"
            "    if x:\n"
            "        sys.exit(1)\n"
            "with track_tool('t'):\n"
            "    code = main()\n"
            "sys.exit(code)\n"
        )
        assert sys_exit_inside_track_tool(source, "sample.py") == [3, 6]

    def test_no_file_under_tools_or_assemblyzero_exits_inside_the_block(self):
        offenders = []
        for top in ("tools", "assemblyzero"):
            for path in sorted((REPO_ROOT / top).rglob("*.py")):
                source = path.read_text(encoding="utf-8")
                if "track_tool" not in source:
                    continue
                for line in sys_exit_inside_track_tool(source, str(path)):
                    offenders.append(f"{path.relative_to(REPO_ROOT)}:{line}")
        assert offenders == []


# ---------------------------------------------------------------------------
# #3232 the workflow.cost events name the target repository
# ---------------------------------------------------------------------------


@pytest.fixture
def telemetry_buffer(tmp_path, monkeypatch):
    """The real emitter, writing to a buffer in tmp_path with no DynamoDB."""
    buffer_dir = tmp_path / "telemetry-buffer"
    monkeypatch.setenv("ASSEMBLYZERO_TELEMETRY", "1")
    monkeypatch.setattr(emitter, "_BUFFER_DIR", buffer_dir)
    monkeypatch.setattr(emitter, "_dynamo_client", None)
    monkeypatch.setattr(emitter, "_dynamo_init_attempted", True)
    return buffer_dir


class TestCostEventsNameTheTargetRepo3232:
    def test_implementation_cost_names_the_target_repo(self, tmp_path, telemetry_buffer):
        from tools import run_implement_from_lld as tool

        tool.emit_run_cost(tmp_path / "impl-cost-target", 7, 0.1234567, status="failed")
        tool.emit_run_cost(tmp_path / "impl-cost-target", 7, 0.5)

        events = _buffered(telemetry_buffer)
        assert [e["event_type"] for e in events] == ["workflow.cost", "workflow.cost"]
        assert {e["repo"] for e in events} == {"impl-cost-target"}
        assert events[0]["metadata"]["status"] == "failed"
        assert events[0]["metadata"]["total_cost_usd"] == pytest.approx(0.123457)
        assert "status" not in events[1]["metadata"]
        assert events[1]["metadata"]["issue_number"] == 7

    def test_implementation_cost_sites_pass_the_original_repo_root(self):
        """Both cost sites in _main name the --repo root, never the worktree
        (``repo_root`` is reassigned to it) and never a constant."""
        tree = ast.parse((TOOLS / "run_implement_from_lld.py").read_text(encoding="utf-8"))
        first_args = [
            node.args[0]
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "emit_run_cost"
        ]
        assert len(first_args) == 2
        assert all(
            isinstance(arg, ast.Name) and arg.id == "original_repo_root"
            for arg in first_args
        )

    @pytest.mark.parametrize(
        "module,workflow_type",
        [
            ("run_requirements_workflow", "lld"),
            ("run_implementation_spec_workflow", "implementation_spec"),
        ],
    )
    def test_print_result_cost_names_the_target_repo(
        self, tmp_path, telemetry_buffer, capsys, module, workflow_type,
    ):
        import importlib

        tool = importlib.import_module(f"tools.{module}")
        final_state = {
            "workflow_type": workflow_type,
            "issue_number": 9,
            "node_costs": {"draft": 0.25, "review": 0.5},
        }

        tool.print_result(final_state, tmp_path / "stage-cost-target")

        events = _buffered(telemetry_buffer)
        assert [e["event_type"] for e in events] == ["workflow.cost"]
        assert events[0]["repo"] == "stage-cost-target"
        assert events[0]["metadata"]["total_cost_usd"] == pytest.approx(0.75)
        assert "Cost:     $0.7500" in capsys.readouterr().out
