"""#2956: an unhandled exception in a stage body is not retried.

Each stage is driven to its ``except Exception`` catch-all by a REAL exception
raised by real code, with no mock written to raise:

* ``run_impl_stage``: the #2310 divergent-branch guard, against a real git
  repo whose ``issue-N`` branch carries a commit not on the base.
* ``run_lld_stage``: a malformed ``config["stages"]`` (a string where a
  mapping belongs); the stage's own ``.get`` raises ``AttributeError``.
* ``run_spec_stage``: a target repo whose ``docs`` is a FILE, so the real
  lineage ``mkdir`` raises ``NotADirectoryError`` and the stage turns it into
  its own ``RuntimeError``.
* ``run_pr_stage``: a ``worktree_path`` that does not exist; the real
  ``git rev-parse`` child cannot start in it and ``subprocess`` raises
  ``FileNotFoundError`` (not a ``CalledProcessError``).

The alert transport is the conftest recorder (``stages.alert_operator``
forwards to ``assemblyzero.core.alert`` at call time).
"""

from __future__ import annotations

import ast
import inspect
import subprocess
import textwrap
from pathlib import Path

import pytest

from assemblyzero.workflows.orchestrator import graph as graph_mod
from assemblyzero.workflows.orchestrator import stages
from assemblyzero.workflows.orchestrator.config import get_default_config
from assemblyzero.workflows.orchestrator.state import create_initial_state

CATCH_ALL_STAGES = ("run_lld_stage", "run_spec_stage", "run_impl_stage", "run_pr_stage")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True,
    ).stdout.strip()


@pytest.fixture
def divergent_issue_branch(tmp_path: Path) -> Path:
    """A repo on ``main`` whose ``issue-4`` carries one commit ``main`` lacks."""
    repo = tmp_path / "target"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    (repo / "README.md").write_text("seed\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "seed")
    _git(repo, "switch", "-q", "-c", "issue-4")
    (repo / "work.txt").write_text("a prior roll's work\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "prior roll")
    _git(repo, "switch", "-q", "main")
    return repo


def _state(tmp_path: Path, target: Path, issue: int = 4):
    state = create_initial_state(
        issue, get_default_config(),
        target_repo=str(target), assemblyzero_root=str(tmp_path / "az"),
    )
    state["base_branch"] = ""
    return state


def _impl_state(tmp_path: Path, repo: Path):
    state = _state(tmp_path, repo)
    state["spec_path"] = str(tmp_path / "spec.md")
    (tmp_path / "spec.md").write_text("# spec", encoding="utf-8")
    return state


# ---- (a) and (b): each catch-all marks its failure non-transient -------------


def test_b_impl_divergent_branch_is_failed_and_not_transient(
    tmp_path, divergent_issue_branch, operator_alerts
):
    """Seam: the #2310 guard's own RuntimeError, real git, nothing patched."""
    out = stages.run_impl_stage(_impl_state(tmp_path, divergent_issue_branch))

    result = out["stage_results"]["impl"]
    assert result["status"] == "failed"
    assert "issue-4" in result["error_message"]
    assert "1 commit(s)" in result["error_message"]
    assert result.get("transient") is False
    assert not (divergent_issue_branch / "data" / "worktrees" / "4").exists()
    assert len(operator_alerts) == 1


def test_b_the_real_retry_loop_makes_no_second_attempt(
    tmp_path, divergent_issue_branch, monkeypatch
):
    """The real ``_run_stage_node`` drives the real ``run_impl_stage`` once.

    The runner is wrapped only to COUNT its calls; it is the real function.
    State is saved under ``tmp_path`` (``STATE_DIR`` is relative to the cwd).
    """
    monkeypatch.chdir(tmp_path)
    calls: list[int] = []
    real = stages.run_impl_stage

    def counted(state):
        calls.append(1)
        return real(state)

    monkeypatch.setitem(graph_mod.STAGE_RUNNERS, "impl", counted)
    state = _impl_state(tmp_path, divergent_issue_branch)
    state["current_stage"] = "impl"
    state["config"]["retry_delay_seconds"] = 0
    state["config"]["max_stage_retries"] = 3

    out = graph_mod._run_stage_node(state)

    assert out["stage_results"]["impl"]["status"] == "failed"
    assert out["stage_results"]["impl"].get("transient") is False
    assert calls == [1]


def test_a_lld_catch_all_is_not_transient(tmp_path, operator_alerts):
    """Seam: ``config["stages"]`` malformed; the stage's own ``.get`` raises."""
    target = tmp_path / "target"
    target.mkdir()
    state = _state(tmp_path, target, issue=7)
    state["config"]["stages"] = "malformed"

    out = stages.run_lld_stage(state)

    result = out["stage_results"]["lld"]
    assert result["status"] == "failed"
    assert result["error_message"].startswith("LLD stage error: ")
    assert "has no attribute 'get'" in result["error_message"]
    assert len(operator_alerts) == 1
    assert result.get("transient") is False


def test_a_spec_catch_all_is_not_transient(tmp_path, operator_alerts):
    """Seam: ``docs`` is a file, so the real lineage mkdir raises."""
    target = tmp_path / "target"
    target.mkdir()
    (target / "docs").write_text("not a directory\n", encoding="utf-8")
    lld = tmp_path / "LLD-007.md"
    lld.write_text("# LLD\n", encoding="utf-8")
    state = _state(tmp_path, target, issue=7)
    state["lld_path"] = str(lld)

    out = stages.run_spec_stage(state)

    result = out["stage_results"]["spec"]
    assert result["status"] == "failed"
    assert "could not create lineage dir" in result["error_message"]
    assert result.get("transient") is False


def test_a_pr_catch_all_is_not_transient(tmp_path, operator_alerts):
    """Seam: a worktree path that is not there; the real git child cannot start."""
    target = tmp_path / "target"
    target.mkdir()
    state = _state(tmp_path, target, issue=7)
    state["worktree_path"] = str(tmp_path / "no-such-worktree")

    out = stages.run_pr_stage(state)

    result = out["stage_results"]["pr"]
    assert result["status"] == "failed"
    assert result["error_message"].startswith("PR stage error: ")
    assert result.get("transient") is False


# ---- (c): every catch-all passes transient= (read by ast) --------------------


def _catch_all_results(func_name: str) -> list[ast.Call]:
    tree = ast.parse(textwrap.dedent(inspect.getsource(getattr(stages, func_name))))
    fn = tree.body[0]
    calls: list[ast.Call] = []
    for node in ast.walk(fn):
        if not isinstance(node, ast.Try):
            continue
        for handler in node.handlers:
            if not (isinstance(handler.type, ast.Name) and handler.type.id == "Exception"):
                continue
            for inner in ast.walk(handler):
                if (
                    isinstance(inner, ast.Call)
                    and isinstance(inner.func, ast.Name)
                    and inner.func.id == "_make_stage_result"
                    and any(
                        kw.arg == "status"
                        and isinstance(kw.value, ast.Constant)
                        and kw.value.value == "failed"
                        for kw in inner.keywords
                    )
                ):
                    calls.append(inner)
    return calls


@pytest.mark.parametrize("func_name", CATCH_ALL_STAGES)
def test_c_every_stage_catch_all_passes_transient(func_name):
    calls = _catch_all_results(func_name)
    assert calls, f"{func_name} has no except-Exception failed result to check"
    for call in calls:
        transient = [kw for kw in call.keywords if kw.arg == "transient"]
        assert transient, f"{func_name}: a catch-all result at line {call.lineno} has no transient="
        assert isinstance(transient[0].value, ast.Constant) and transient[0].value.value is False


# ---- (d): the pr stage's CalledProcessError branch is unchanged (guard) ------
#
# Only the "any other CalledProcessError stays unset" half is driven here. The
# non-fast-forward half has no real-git path left: run_pr_stage no longer
# pushes (#3717, the merge driver pushes), its one check=True git call is
# ``rev-parse``, and ``_reconcile_stale_remote_branch`` runs git with
# check=False and raises RuntimeError on a diverged remote. A test of that half
# would have to fake git's stderr, so it is not written.


def test_d_guard_other_called_process_error_stays_unset(tmp_path, monkeypatch):
    """Fully real: ``git rev-parse`` in a directory that is not a repository.

    ``GIT_CEILING_DIRECTORIES`` stops git climbing out of ``tmp_path`` into
    whatever repository may hold it.
    """
    plain = tmp_path / "plain"
    plain.mkdir()
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    target = tmp_path / "target"
    target.mkdir()
    state = _state(tmp_path, target, issue=7)
    state["worktree_path"] = str(plain)

    result = stages.run_pr_stage(state)["stage_results"]["pr"]

    assert result["status"] == "failed"
    assert result["error_message"].startswith("PR creation error: ")
    assert "not a git repository" in result["error_message"]
    assert "transient" not in result
