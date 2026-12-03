"""Regression tests for #4258, #4259, #4262, #4263, #4268, and #4269.

- #4258: verdict_summarizer reads the VERDICT_SCHEMA blocking-issue field
  ('issue'), rejects empty/missing text naming the item, and pins the field
  name to VERDICT_SCHEMA.
- #4259: move_lineage_to_done merges active/ into existing done/ non-destructively
  (preserving existing done/ files untouched, disambiguating colliding names
  with -dup{N}, and removing active/ so active/ never remains on success) and
  raises FileExistsError naming both paths when done/ exists as a file;
  ordinary move with no done/ is unchanged.
- #4262: load_input._get_repo_name strips only the exact '.git' suffix via
  removesuffix() and raises RepoNameError naming the URL on unparseable or
  non-GitHub origins instead of returning 'unknown/unknown'.
- #4263: finalize._commit_and_push_files always checks the durable LLD copy
  after landing regardless of whether the driver returned a PR URL, and
  reports a missing PR URL as a failure naming what the driver returned.
- #4268: requirements state carries repo_root (and N0 sets it), narration
  records node.enter for LLD nodes and raises when a node entry cannot name
  its repo, and requirements graph emit() passes the target repo.
- #4269: cold import of assemblyzero.workflows.telemetry succeeds in a fresh
  Python subprocess with no prior imports.
"""

from __future__ import annotations

import importlib
import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from assemblyzero.core.verdict_schema import VERDICT_SCHEMA
from assemblyzero.speedrun.convergence import EVENT_NODE_ENTER, read_records
from assemblyzero.workflows.requirements import audit as req_audit
from assemblyzero.workflows.requirements import graph as req_graph
from assemblyzero.workflows.requirements import state as req_state
from assemblyzero.workflows.requirements import verdict_summarizer as vs

fz = importlib.import_module("assemblyzero.workflows.requirements.nodes.finalize")
li = importlib.import_module("assemblyzero.workflows.requirements.nodes.load_input")

# ---------------------------------------------------------------------------
# #4258: verdict_summarizer reads VERDICT_SCHEMA's 'issue' field
# ---------------------------------------------------------------------------


class TestVerdictSummarizerSchemaAlignment4258:
    def test_t1_verdict_built_to_verdict_schema_summarizes_blocking_item(self):
        verdict = json.dumps(
            {
                "verdict": "BLOCKED",
                "rationale": "Missing timeout handling.",
                "blocking_issues": [
                    {
                        "section": "3.2",
                        "issue": "HTTP client lacks retry budget",
                        "severity": "BLOCKING",
                    }
                ],
                "suggestions": [],
            }
        )
        summary = vs.summarize_verdict(verdict, iteration=1)
        assert summary.verdict == "BLOCKED"
        assert summary.issue_count == 1
        assert summary.new_issues == ["HTTP client lacks retry budget"]

    def test_t1_blocking_item_with_missing_or_empty_text_raises_naming_item(self):
        empty_item = json.dumps(
            {
                "verdict": "BLOCKED",
                "blocking_issues": [
                    {"section": "3.2", "issue": "   ", "severity": "BLOCKING"}
                ],
            }
        )
        with pytest.raises(ValueError, match="item 0") as exc_info:
            vs.extract_blocking_issues(empty_item)
        assert "3.2" in str(exc_info.value)

        legacy_item = json.dumps(
            {
                "verdict": "BLOCKED",
                "blocking_issues": [{"description": "stale schema key"}],
            }
        )
        with pytest.raises(ValueError, match="issue") as exc_info2:
            vs.extract_blocking_issues(legacy_item)
        assert "stale schema key" in str(exc_info2.value)

    def test_t2_field_name_is_pinned_to_verdict_schema(self):
        item_schema = VERDICT_SCHEMA["properties"]["blocking_issues"]["items"]
        assert vs.BLOCKING_ISSUE_TEXT_FIELD in item_schema["properties"]
        assert vs.BLOCKING_ISSUE_TEXT_FIELD in item_schema["required"]
        assert vs.BLOCKING_ISSUE_TEXT_FIELD == "issue"


# ---------------------------------------------------------------------------
# #4259: move_lineage_to_done when done/ already exists
# ---------------------------------------------------------------------------


class TestMoveLineageCollision4259:
    def test_t1_existing_done_merges_non_destructively_and_removes_active(
        self, tmp_path, operator_alerts,
    ):
        repo = tmp_path / "repo"
        active_dir = repo / "docs" / "lineage" / "active" / "42-lld"
        done_dir = repo / "docs" / "lineage" / "done" / "42-lld"
        active_dir.mkdir(parents=True)
        done_dir.mkdir(parents=True)
        (active_dir / "001-issue.md").write_text("new run\n", encoding="utf-8")
        (active_dir / "002-draft.md").write_text("new draft\n", encoding="utf-8")
        (done_dir / "001-issue.md").write_text("prior run\n", encoding="utf-8")

        moved = req_audit.move_lineage_to_done(active_dir, repo)

        assert moved == done_dir
        assert not active_dir.exists(), "must never report success while active/ remains"
        assert operator_alerts == []
        assert (done_dir / "001-issue.md").read_text(encoding="utf-8") == "prior run\n"
        assert (done_dir / "001-issue-dup1.md").read_text(encoding="utf-8") == "new run\n"
        assert (done_dir / "002-draft.md").read_text(encoding="utf-8") == "new draft\n"

    def test_t1_existing_done_non_directory_raises_naming_both_and_alerts(
        self, tmp_path, operator_alerts,
    ):
        repo = tmp_path / "repo"
        active_dir = repo / "docs" / "lineage" / "active" / "42-lld"
        done_file = repo / "docs" / "lineage" / "done" / "42-lld"
        active_dir.mkdir(parents=True)
        done_file.parent.mkdir(parents=True)
        (active_dir / "001-issue.md").write_text("new run\n", encoding="utf-8")
        done_file.write_text("not a dir\n", encoding="utf-8")

        with pytest.raises(FileExistsError) as exc_info:
            req_audit.move_lineage_to_done(active_dir, repo)

        msg = str(exc_info.value)
        assert str(active_dir) in msg
        assert str(done_file) in msg
        assert len(operator_alerts) == 1
        assert active_dir.exists()
        assert done_file.read_text(encoding="utf-8") == "not a dir\n"

    def test_t2_ordinary_move_without_done_succeeds(self, tmp_path, operator_alerts):
        repo = tmp_path / "repo"
        active_dir = repo / "docs" / "lineage" / "active" / "42-lld"
        active_dir.mkdir(parents=True)
        (active_dir / "001-issue.md").write_text("run\n", encoding="utf-8")

        moved = req_audit.move_lineage_to_done(active_dir, repo)

        assert moved == repo / "docs" / "lineage" / "done" / "42-lld"
        assert (moved / "001-issue.md").read_text(encoding="utf-8") == "run\n"
        assert not active_dir.exists()
        assert operator_alerts == []


# ---------------------------------------------------------------------------
# #4262: load_input._get_repo_name removesuffix + strict parsing
# ---------------------------------------------------------------------------


def _git_result(stdout: str = "", stderr: str = "", rc: int = 0) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(
        args=["git"], returncode=rc, stdout=stdout, stderr=stderr,
    )


class TestGetRepoName4262:
    @pytest.mark.parametrize(
        "url,expected",
        [
            ("https://github.com/owner/digit.git\n", "owner/digit"),
            ("https://github.com/owner/git.git\n", "owner/git"),
            ("git@github.com:owner/legit.git\n", "owner/legit"),
            ("https://github.com/owner/digit\n", "owner/digit"),
        ],
    )
    def test_t1_removesuffix_preserves_trailing_git_letters(self, tmp_path, url, expected):
        with patch.object(li, "run_command", return_value=_git_result(stdout=url)):
            assert li._get_repo_name(str(tmp_path)) == expected

    @pytest.mark.parametrize(
        "url",
        [
            "https://gitlab.example.com/owner/repo.git\n",
            "ssh://git.internal.local/team/project.git\n",
            "https://github.com/only-owner\n",
            "\n",
        ],
    )
    def test_t2_unparseable_origin_raises_naming_url(self, tmp_path, capsys, url):
        with (
            patch.object(li, "run_command", return_value=_git_result(stdout=url)),
            pytest.raises(li.RepoNameError) as exc_info,
        ):
            li._get_repo_name(str(tmp_path))
        assert url.strip() in str(exc_info.value)
        assert "unknown/unknown" not in str(exc_info.value)
        assert "ERROR" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# #4263: finalize durable-copy check runs even when driver returns no PR URL
# ---------------------------------------------------------------------------


class TestFinalizeDurableCheck4263:
    def _state(self, tmp_path: Path) -> dict:
        wt_lld = (
            tmp_path / "data" / "worktrees" / "42-lld"
            / "docs" / "lld" / "active" / "LLD-042.md"
        )
        return {
            "created_files": [str(wt_lld)],
            "workflow_type": "lld",
            "issue_number": 42,
            "target_repo": str(tmp_path),
            "base_branch": "main",
            "final_lld_path": str(wt_lld),
            "error_message": "",
        }

    def test_t1_no_pr_url_still_checks_durable_copy_and_reports_missing_url(
        self, tmp_path, capsys,
    ):
        state = self._state(tmp_path)
        worktree = tmp_path / "data" / "worktrees" / "42-lld"

        with (
            patch.object(fz, "setup_lld_worktree", return_value=(worktree, "42-lld")),
            patch.object(fz, "_mirror_to_worktree", return_value=state["created_files"]),
            patch.object(fz, "commit_and_pr", return_value=("deadbeef", "")),
        ):
            out = fz._commit_and_push_files(state)

        err = out.get("error_message", "")
        assert err, "missing PR URL must fail finalize"
        assert "deadbeef" in err
        assert str(fz.durable_lld_path(tmp_path, 42)) in err
        assert "ERROR" in capsys.readouterr().err

    def test_t1_no_pr_url_with_durable_copy_present_still_reports_missing_url(
        self, tmp_path, capsys,
    ):
        state = self._state(tmp_path)
        worktree = tmp_path / "data" / "worktrees" / "42-lld"
        durable = fz.durable_lld_path(tmp_path, 42)
        durable.parent.mkdir(parents=True, exist_ok=True)
        durable.write_text("# LLD\n", encoding="utf-8")

        with (
            patch.object(fz, "setup_lld_worktree", return_value=(worktree, "42-lld")),
            patch.object(fz, "_mirror_to_worktree", return_value=state["created_files"]),
            patch.object(fz, "commit_and_pr", return_value=("deadbeef", "")),
        ):
            out = fz._commit_and_push_files(state)

        err = out.get("error_message", "")
        assert err
        assert "deadbeef" in err
        assert "no PR URL" in err
        assert "ERROR" in capsys.readouterr().err

    def test_t2_url_and_durable_copy_present_passes(self, tmp_path):
        state = self._state(tmp_path)
        worktree = tmp_path / "data" / "worktrees" / "42-lld"
        durable = fz.durable_lld_path(tmp_path, 42)
        durable.parent.mkdir(parents=True, exist_ok=True)
        durable.write_text("# LLD\n", encoding="utf-8")

        with (
            patch.object(fz, "setup_lld_worktree", return_value=(worktree, "42-lld")),
            patch.object(fz, "_mirror_to_worktree", return_value=state["created_files"]),
            patch.object(
                fz,
                "commit_and_pr",
                return_value=("abc1234", "https://github.com/o/r/pull/9"),
            ),
        ):
            out = fz._commit_and_push_files(state)

        assert out.get("error_message", "") == ""
        assert out["final_lld_pr_url"] == "https://github.com/o/r/pull/9"
        assert out["final_lld_path"] == str(durable)


# ---------------------------------------------------------------------------
# #4268: requirements state repo_root, node.enter recording, and emit() repo
# ---------------------------------------------------------------------------


class TestRequirementsRepoRootAndNarration4268:
    def test_t1_requirements_first_node_records_node_enter_and_emit_receives_repo(
        self, tmp_path, monkeypatch, capsys,
    ):
        monkeypatch.setenv("SPEEDRUN_RUN_TAG", "run-issue4268-000000")
        assert "repo_root" in req_state.RequirementsWorkflowState.__annotations__

        init = req_state.create_initial_state(
            workflow_type="lld",
            assemblyzero_root=str(Path(__file__).resolve().parents[2]),
            target_repo=str(tmp_path),
            issue_number=4268,
            mock_mode=True,
        )
        assert init["repo_root"] == str(tmp_path)

        # Drive the actual narrated N0_load_input node from create_requirements_graph()
        graph = req_graph.create_requirements_graph()
        n0_node = graph.nodes[req_graph.N0_LOAD_INPUT].runnable
        result = n0_node.invoke({"target_repo": str(tmp_path), "issue_number": 4268, "config_mock_mode": True})
        capsys.readouterr()

        assert result["repo_root"] == str(tmp_path)
        records = read_records(tmp_path)
        entries = [r for r in records if r["event"] == EVENT_NODE_ENTER]
        assert len(entries) == 1
        assert entries[0]["stage"] == "lld"
        assert entries[0]["node"] == req_graph.N0_LOAD_INPUT

        # Confirm emit() in requirements/graph.py receives the target repo
        captured: list[dict] = []

        def fake_emit(event_type, *, repo="", metadata=None, **_kwargs):
            captured.append({"event_type": event_type, "repo": repo, "metadata": metadata})

        monkeypatch.setattr(req_graph, "emit", fake_emit)
        route = req_graph.route_after_validate_mechanical(
            {
                "lld_status": "BLOCKED",
                "iteration_count": 3,
                "max_iterations": 3,
                "repo_root": str(tmp_path),
                "issue_number": 4268,
            }
        )
        assert route == "HALT"
        assert len(captured) == 1
        assert captured[0]["repo"] == str(tmp_path)


# ---------------------------------------------------------------------------
# #4269: cold import of assemblyzero.workflows.telemetry in fresh subprocess
# ---------------------------------------------------------------------------


class TestTelemetryColdImport4269:
    def test_t1_cold_import_workflows_telemetry_in_fresh_interpreter(self):
        proc = subprocess.run(
            [sys.executable, "-c", "import assemblyzero.workflows.telemetry"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert proc.returncode == 0, (
            f"Cold import failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
