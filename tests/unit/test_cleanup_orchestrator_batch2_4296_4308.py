"""Regression tests for orchestrator & cleanup Batch 2 (#4296, #4298, #4302, #4308).

Covers every requirement and test case across all four issues:
- #4296: _best_measured_attempt reads measurements from the same repo its git
  commands use (cwd when target_repo is empty), agreeing with _recoverable_attempt_branch.
- #4298: remove_worktree, get_worktree_branch, and delete_local_branch require
  repo_root and pass `git -C <repo>` with canonical porcelain path matching;
  both _remove_orchestrator_worktrees and N9 cleanup pass their repository.
- #4302: _remove_orchestrator_worktrees reports get_worktree_branch errors at
  ERROR + note, notes when no branch is found for a merged LLD worktree, keeps
  the squash-orphan note ONLY for git's not-fully-merged refusal, and fails the
  cleanup stage loudly on any other delete_local_branch failure.
- #4308: N8's edge map includes HALT (recording missing issue_number via
  _records_its_stop), N9's edge is conditional (error_message -> HALT, else END),
  and HALT alerts name the N8 or N9 cause.
"""

from __future__ import annotations

import importlib
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

import assemblyzero.core.halt_node as hn
import assemblyzero.core.state_persistence as sp
from assemblyzero.workflows.orchestrator import stages
from assemblyzero.workflows.orchestrator.config import get_default_config
from assemblyzero.workflows.orchestrator.state import create_initial_state
from assemblyzero.workflows.testing import graph
from assemblyzero.workflows.testing.checkpoints import record_measurement
from assemblyzero.workflows.testing.nodes.cleanup_helpers import (
    delete_local_branch,
    get_worktree_branch,
    remove_worktree,
)

n9_module = importlib.import_module("assemblyzero.workflows.testing.nodes.cleanup")


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, f"git {' '.join(args)} failed: {res.stderr}"
    return res.stdout.strip()


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q", "-b", "main")
    _git(path, "config", "user.email", "test@example.com")
    _git(path, "config", "user.name", "Test")
    (path / "README.md").write_text("base\n", encoding="utf-8")
    _git(path, "add", ".")
    _git(path, "commit", "-qm", "base")
    return path


# =============================================================================
# #4296: _best_measured_attempt with empty target_repo
# =============================================================================


class TestBestMeasuredAttemptEmptyTargetRepo4296:
    def _repo_with_grave(self, tmp_path: Path, *, with_note: bool) -> tuple[Path, str, str]:
        repo = _init_repo(tmp_path / "repo")
        grave = "graveyard/issue-7-20261203T000000Z"
        _git(repo, "checkout", "-qb", grave)
        (repo / "work.py").write_text("x = 1\n", encoding="utf-8")
        _git(repo, "add", ".")
        _git(repo, "commit", "-qm", "attempt commit")
        commit_sha = _git(repo, "rev-parse", "HEAD")
        if with_note:
            assert record_measurement(repo, passed=9, total=10, coverage=92.5) is True
        _git(repo, "checkout", "-q", "main")
        return repo, grave, commit_sha

    def test_t1_and_t2_empty_and_explicit_target_repo_agree(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo, grave, commit_sha = self._repo_with_grave(tmp_path, with_note=True)

        # T1: empty target_repo uses cwd
        monkeypatch.chdir(repo)
        from_cwd = stages._best_measured_attempt("", 7, "main")
        assert from_cwd is not None
        assert from_cwd.branch == grave
        assert from_cwd.commit == commit_sha
        assert from_cwd.measurement.passed == 9
        assert from_cwd.measurement.total == 10
        assert from_cwd.measurement.coverage == 92.5

        # T2: explicit target_repo from a different working directory returns the same answer
        other_dir = tmp_path / "elsewhere"
        other_dir.mkdir()
        monkeypatch.chdir(other_dir)
        from_explicit = stages._best_measured_attempt(str(repo), 7, "main")
        assert from_explicit == from_cwd

    def test_t3_unmeasured_grave_agrees_with_recoverable_attempt_branch(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo, grave, _commit_sha = self._repo_with_grave(tmp_path, with_note=False)
        monkeypatch.chdir(repo)

        assert stages._best_measured_attempt("", 7, "main") is None
        recovered = stages._recoverable_attempt_branch("", 7, "main")
        assert recovered == (grave, 1)


# =============================================================================
# #4298: cleanup helpers run git -C <repo>, never cwd
# =============================================================================


class TestCleanupHelpersExplicitRepoRoot4298:
    def test_empty_repo_root_refused(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError, match="repo_root"):
            get_worktree_branch("", tmp_path)
        with pytest.raises(ValueError, match="repo_root"):
            remove_worktree("", tmp_path)
        with pytest.raises(ValueError, match="repo_root"):
            delete_local_branch("", "main")

    def test_t1_and_t2_helpers_target_named_repo_from_unrelated_cwd(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo = _init_repo(tmp_path / "target-repo")
        other = _init_repo(tmp_path / "other-repo")

        # Create a worktree in `repo` on branch `issue-4298`
        wt = tmp_path / "target-wt"
        _git(repo, "worktree", "add", "-b", "issue-4298", str(wt), "main")

        # Create a branch of the SAME name in `other` so T2 proves `other` is untouched
        _git(other, "branch", "issue-4298", "main")

        monkeypatch.chdir(other)

        # T1: get_worktree_branch and remove_worktree act on `repo`, not `other`
        assert get_worktree_branch(repo, wt) == "issue-4298"
        assert remove_worktree(repo, wt) is True
        assert not wt.exists()

        # T2: delete_local_branch deletes in `repo` and leaves `other`'s branch intact
        assert delete_local_branch(repo, "issue-4298") is True
        assert _git(repo, "branch", "--list", "issue-4298") == ""
        assert _git(other, "branch", "--list", "issue-4298") == "issue-4298"

    def test_t3_remove_orchestrator_worktrees_from_unrelated_cwd(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo = _init_repo(tmp_path / "target-repo")
        other = _init_repo(tmp_path / "other-repo")

        lld_wt = repo / "data" / "worktrees" / "4298-lld"
        impl_wt = repo / "data" / "worktrees" / "4298"
        lld_wt.parent.mkdir(parents=True, exist_ok=True)
        _git(repo, "worktree", "add", "-b", "4298-lld", str(lld_wt), "main")
        _git(repo, "worktree", "add", "-b", "issue-4298", str(impl_wt), "main")

        monkeypatch.chdir(other)
        notes: list[str] = []
        with (
            patch(
                "assemblyzero.workflows.requirements.git_operations.lld_worktree_path_for",
                return_value=lld_wt,
            ),
            patch.object(stages, "worktree_path_for", return_value=impl_wt),
        ):
            stages._remove_orchestrator_worktrees(str(repo), 4298, lld_merged=True, notes=notes)

        assert not lld_wt.exists()
        assert not impl_wt.exists()
        assert _git(repo, "branch", "--list", "4298-lld") == ""
        assert not any("residue" in n.lower() for n in notes), notes

    def test_t4_n9_cleanup_acts_on_repo_root_from_unrelated_cwd(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        repo = _init_repo(tmp_path / "target-repo")
        other = _init_repo(tmp_path / "other-repo")
        wt = tmp_path / "n9-wt"
        _git(repo, "worktree", "add", "-b", "issue-4298-n9", str(wt), "main")

        monkeypatch.chdir(other)
        monkeypatch.setattr(n9_module, "check_pr_merged", lambda _url: True)

        state = {
            "issue_number": 4298,
            "repo_root": str(repo),
            "pr_url": "https://github.com/o/r/pull/4298",
            "worktree_path": str(wt),
            "coverage_achieved": 97.0,
            "coverage_target": 95,
            "workflow_status": "completed",
        }
        result = n9_module.cleanup(state)

        assert result["error_message"] == ""
        assert result["pr_merged"] is True
        assert not wt.exists()
        assert _git(repo, "branch", "--list", "issue-4298-n9") == ""


# =============================================================================
# #4302: orchestrator cleanup stage loud failure & squash-orphan precision
# =============================================================================


class TestOrchestratorCleanupLoudFailure4302:
    def _cleanup_state(self, target: Path) -> dict:
        state = create_initial_state(
            4302,
            get_default_config(),
            target_repo=str(target),
            assemblyzero_root=str(target),
        )
        state["lld_pr_url"] = "https://github.com/o/r/pull/99"
        return state

    def test_t1_get_worktree_branch_exception_logs_error_notes_and_fails_stage(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], operator_alerts,
    ) -> None:
        target = tmp_path / "target"
        target.mkdir()
        lld_wt = tmp_path / "target-4302-lld"
        lld_wt.mkdir()

        notes: list[str] = []
        with (
            patch(
                "assemblyzero.workflows.requirements.git_operations.lld_worktree_path_for",
                return_value=lld_wt,
            ),
            patch.object(stages, "worktree_path_for", return_value=tmp_path / "absent-impl"),
            patch(
                "assemblyzero.workflows.testing.nodes.cleanup_helpers.get_worktree_branch",
                side_effect=subprocess.TimeoutExpired(cmd=["git"], timeout=10),
            ),
            pytest.raises(RuntimeError, match="LLD branch was not checked"),
        ):
            stages._remove_orchestrator_worktrees(str(target), 4302, lld_merged=True, notes=notes)

        err = capsys.readouterr().err
        assert "ERROR" in err
        assert str(lld_wt) in err
        assert "TimeoutExpired" in err
        assert any(str(lld_wt) in n and "LLD branch was not checked" in n for n in notes), notes

        # Stage result also reports failure naming that the LLD branch was not checked
        state = self._cleanup_state(target)
        with (
            patch.object(stages, "_delete_landed_working_copies"),
            patch(
                "assemblyzero.workflows.requirements.git_operations.lld_worktree_path_for",
                return_value=lld_wt,
            ),
            patch.object(stages, "worktree_path_for", return_value=tmp_path / "absent-impl"),
            patch(
                "assemblyzero.workflows.testing.nodes.cleanup_helpers.get_worktree_branch",
                side_effect=subprocess.TimeoutExpired(cmd=["git"], timeout=10),
            ),
        ):
            out = stages.run_cleanup_stage(state)

        res = out["stage_results"]["cleanup"]
        assert res["status"] == "failed"
        assert "LLD branch was not checked" in res["error_message"]

    def test_t2_no_branch_found_with_lld_merged_writes_explicit_note(
        self, tmp_path: Path,
    ) -> None:
        target = tmp_path / "target"
        target.mkdir()
        lld_wt = tmp_path / "target-4302-lld"
        lld_wt.mkdir()

        notes: list[str] = []
        with (
            patch(
                "assemblyzero.workflows.requirements.git_operations.lld_worktree_path_for",
                return_value=lld_wt,
            ),
            patch.object(stages, "worktree_path_for", return_value=tmp_path / "absent-impl"),
            patch(
                "assemblyzero.workflows.testing.nodes.cleanup_helpers.get_worktree_branch",
                return_value=None,
            ),
            patch(
                "assemblyzero.workflows.testing.nodes.cleanup_helpers.remove_worktree",
                return_value=True,
            ),
        ):
            stages._remove_orchestrator_worktrees(str(target), 4302, lld_merged=True, notes=notes)

        assert any(str(lld_wt) in n and "no branch found" in n for n in notes), notes

    def test_t3_squash_orphan_refusal_keeps_note_and_passes_stage(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], operator_alerts,
    ) -> None:
        target = tmp_path / "target"
        target.mkdir()
        lld_wt = tmp_path / "target-4302-lld"
        lld_wt.mkdir()

        orphan_err = subprocess.CalledProcessError(
            returncode=1,
            cmd=["git", "-C", str(target), "branch", "-d", "4302-lld"],
            stderr="error: The branch '4302-lld' is not fully merged.\n",
        )
        state = self._cleanup_state(target)
        with (
            patch.object(stages, "_delete_landed_working_copies"),
            patch(
                "assemblyzero.workflows.requirements.git_operations.lld_worktree_path_for",
                return_value=lld_wt,
            ),
            patch.object(stages, "worktree_path_for", return_value=tmp_path / "absent-impl"),
            patch(
                "assemblyzero.workflows.testing.nodes.cleanup_helpers.get_worktree_branch",
                return_value="4302-lld",
            ),
            patch(
                "assemblyzero.workflows.testing.nodes.cleanup_helpers.remove_worktree",
                return_value=True,
            ),
            patch(
                "assemblyzero.workflows.testing.nodes.cleanup_helpers.delete_local_branch",
                side_effect=orphan_err,
            ),
        ):
            out = stages.run_cleanup_stage(state)

        captured = capsys.readouterr()
        assert "squash orphan" in captured.out
        assert out["stage_results"]["cleanup"]["status"] == "passed"
        assert operator_alerts == []

    def test_t4_non_orphan_delete_failure_logs_error_and_fails_stage(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], operator_alerts,
    ) -> None:
        target = tmp_path / "target"
        target.mkdir()
        lld_wt = tmp_path / "target-4302-lld"
        lld_wt.mkdir()

        state = self._cleanup_state(target)
        with (
            patch.object(stages, "_delete_landed_working_copies"),
            patch(
                "assemblyzero.workflows.requirements.git_operations.lld_worktree_path_for",
                return_value=lld_wt,
            ),
            patch.object(stages, "worktree_path_for", return_value=tmp_path / "absent-impl"),
            patch(
                "assemblyzero.workflows.testing.nodes.cleanup_helpers.get_worktree_branch",
                return_value="4302-lld",
            ),
            patch(
                "assemblyzero.workflows.testing.nodes.cleanup_helpers.remove_worktree",
                return_value=True,
            ),
            patch(
                "assemblyzero.workflows.testing.nodes.cleanup_helpers.delete_local_branch",
                side_effect=subprocess.TimeoutExpired(cmd=["git", "branch", "-d"], timeout=10),
            ),
        ):
            out = stages.run_cleanup_stage(state)

        err = capsys.readouterr().err
        assert "ERROR" in err
        assert "TimeoutExpired" in err
        res = out["stage_results"]["cleanup"]
        assert res["status"] == "failed"
        assert "TimeoutExpired" in res["error_message"]
        assert operator_alerts


# =============================================================================
# #4308: Testing graph N8 and N9 route failures through HALT
# =============================================================================


class TestN8N9HaltRouting4308:
    @pytest.fixture(autouse=True)
    def _isolate_halt_state(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        state_dir = tmp_path / "halt-state"
        state_dir.mkdir()
        monkeypatch.setattr(hn, "STATE_DIR", state_dir, raising=False)
        monkeypatch.setattr(sp, "STATE_DIR", state_dir, raising=False)

    def test_t1_and_t3_n8_missing_issue_number_routes_to_halt_and_alerts(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operator_alerts,
    ) -> None:
        from assemblyzero.core.halt_paths import UnkeyableRun

        monkeypatch.setattr(graph, "document", lambda _state: {})
        monkeypatch.setattr(graph, "commit_checkpoint", lambda *_a: False)

        wf = graph.build_testing_workflow()
        wf.edges.discard(("__start__", "N0_load_lld"))
        wf.set_entry_point("N8_document")
        compiled = wf.compile()

        edges = {(e.source, e.target) for e in compiled.get_graph().edges}
        assert ("N8_document", "HALT") in edges
        assert ("N8_document", "__end__") not in edges

        # Case A: missing issue_number (0) — N8 records the reason, routes to
        # HALT, and HALT alerts naming the N8 cause (then raises UnkeyableRun
        # per #4292 because issue_number=0 has no key for halt files).
        visited: list[str] = []
        n8_state: dict = {}
        with pytest.raises(UnkeyableRun):
            for event in compiled.stream({"issue_number": 0, "repo_root": str(tmp_path)}):
                for node_name, update in event.items():
                    visited.append(node_name)
                    if isinstance(update, dict):
                        n8_state.update(update)

        assert visited == ["N8_document"]
        assert "issue_number" in n8_state.get("error_message", "")
        assert len(operator_alerts) == 1
        assert "N8 finished with no issue_number" in operator_alerts[0]["cause"]

        # Case B: N8 error with a keyed issue_number — runs N8 -> HALT -> END
        # and records the N8 cause in HALT's state and alert.
        operator_alerts.clear()
        monkeypatch.setattr(
            graph,
            "document",
            lambda _state: {"error_message": "N8 documentation failure for #4308"},
        )
        wf_err = graph.build_testing_workflow()
        wf_err.edges.discard(("__start__", "N0_load_lld"))
        wf_err.set_entry_point("N8_document")
        compiled_err = wf_err.compile()

        visited_err: list[str] = []
        err_state: dict = {}
        for event in compiled_err.stream({"issue_number": 4308, "repo_root": str(tmp_path)}):
            for node_name, update in event.items():
                visited_err.append(node_name)
                if isinstance(update, dict):
                    err_state.update(update)

        assert visited_err == ["N8_document", "HALT"]
        assert "N8 documentation failure for #4308" in err_state.get("error_message", "")
        assert len(operator_alerts) == 1
        assert "N8 documentation failure for #4308" in operator_alerts[0]["cause"]

    def test_t2_and_t3_n9_error_routes_to_halt_and_alerts_while_clean_reaches_end(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operator_alerts,
    ) -> None:
        wf = graph.build_testing_workflow()
        wf.edges.discard(("__start__", "N0_load_lld"))
        wf.set_entry_point("N9_cleanup")
        compiled = wf.compile()

        edges = {(e.source, e.target) for e in compiled.get_graph().edges}
        assert ("N9_cleanup", "HALT") in edges
        assert ("N9_cleanup", "__end__") in edges

        # Failing N9: missing coverage_achieved -> routes to HALT and alerts naming cause
        visited_fail: list[str] = []
        fail_state: dict = {}
        for event in compiled.stream({
            "issue_number": 4308,
            "repo_root": str(tmp_path),
            "coverage_target": 95,
            "workflow_status": "completed",
        }):
            for node_name, update in event.items():
                visited_fail.append(node_name)
                if isinstance(update, dict):
                    fail_state.update(update)

        assert visited_fail == ["N9_cleanup", "HALT"]
        assert "coverage_achieved" in fail_state.get("error_message", "")
        assert len(operator_alerts) == 1
        assert "coverage_achieved" in operator_alerts[0]["cause"]

        # Clean N9: reaches END directly without visiting HALT or alerting
        operator_alerts.clear()
        visited_ok: list[str] = []
        for event in compiled.stream({
            "issue_number": 4308,
            "repo_root": str(tmp_path),
            "coverage_achieved": 98.0,
            "coverage_target": 95,
            "workflow_status": "completed",
        }):
            visited_ok.extend(event)

        assert visited_ok == ["N9_cleanup"]
        assert operator_alerts == []
