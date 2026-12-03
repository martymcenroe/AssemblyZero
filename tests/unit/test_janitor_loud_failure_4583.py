"""Regression tests for Standard 0034 / ADR 0236 loud failure in Janitor workflow.

Covers issues #4583, #4584, #4585, #4588, #4589, #4591, #4595, #4596, #4597.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from assemblyzero.workflows.janitor import fixers, graph, reporter
from assemblyzero.workflows.janitor.probes import run_probe_safe
from assemblyzero.workflows.janitor.probes.drift import probe_drift
from assemblyzero.workflows.janitor.probes.harvest import probe_harvest
from assemblyzero.workflows.janitor.probes.links import (
    extract_internal_links,
    find_likely_target,
    find_markdown_files,
    resolve_link,
)
from assemblyzero.workflows.janitor.probes.todo import (
    extract_todos,
    find_source_files,
    get_line_date,
)
from assemblyzero.workflows.janitor.probes.worktrees import (
    get_branch_last_commit_date,
    is_branch_merged,
    list_worktrees,
)
from assemblyzero.workflows.janitor.state import (
    Finding,
    JanitorState,
    ProbeResult,
)


@pytest.fixture(autouse=True)
def _fake_ses_client(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("assemblyzero.core.alert._ses_client", lambda: MagicMock())


def _base_state(repo_root: str = "/repo", **overrides) -> JanitorState:
    state: JanitorState = {
        "repo_root": repo_root,
        "scope": ["links"],
        "auto_fix": True,
        "dry_run": False,
        "silent": True,
        "create_pr": False,
        "reporter_type": "local",
        "probe_results": [],
        "all_findings": [],
        "fix_actions": [],
        "unfixable_findings": [],
        "report_url": None,
        "exit_code": 0,
        "halt_reason": None,
    }
    state.update(overrides)
    return state


class TestFixersLoudFailure4583:
    """#4583: assemblyzero/workflows/janitor/fixers.py."""

    def test_fix_broken_links_unreadable_file_alerts_and_raises(self, tmp_path: Path) -> None:
        finding = Finding(
            probe="links",
            category="broken_link",
            message="Broken",
            severity="warning",
            fixable=True,
            file_path="missing.md",
            line_number=1,
            fix_data={"old_link": "./a.md", "new_link": "./b.md"},
        )
        with patch("assemblyzero.workflows.janitor.fixers.alert_operator") as mock_alert:
            with pytest.raises(FileNotFoundError):
                fixers.fix_broken_links([finding], str(tmp_path), dry_run=False)
            mock_alert.assert_called_once()

    def test_fix_stale_worktrees_nonzero_alerts_and_raises(self) -> None:
        finding = Finding(
            probe="worktrees",
            category="stale_worktree",
            message="Stale",
            severity="warning",
            fixable=True,
            file_path="/repo-old",
            fix_data={"worktree_path": "/repo-old", "branch": "old"},
        )
        with (
            patch(
                "assemblyzero.workflows.janitor.fixers.run_command",
                return_value=MagicMock(returncode=128, stderr="cannot remove dirty worktree"),
            ),
            patch("assemblyzero.workflows.janitor.fixers.alert_operator") as mock_alert,
        ):
            with pytest.raises(RuntimeError, match="cannot remove dirty worktree"):
                fixers.fix_stale_worktrees([finding], "/repo", dry_run=False)
            mock_alert.assert_called_once()

    def test_create_fix_commit_git_add_failure_alerts_and_raises(self) -> None:
        with (
            patch(
                "assemblyzero.workflows.janitor.fixers.run_command",
                side_effect=subprocess.CalledProcessError(1, ["git", "add", "README.md"]),
            ),
            patch("assemblyzero.workflows.janitor.fixers.alert_operator") as mock_alert,
        ):
            with pytest.raises(subprocess.CalledProcessError):
                fixers.create_fix_commit("/repo", "broken_link", ["README.md"], "msg")
            mock_alert.assert_called_once()

    def test_create_fix_commit_git_commit_failure_alerts_and_raises(self) -> None:
        failed_commit = subprocess.CompletedProcess(
            args=["git", "commit", "-m", "msg"],
            returncode=1,
            stdout="",
            stderr="pre-commit hook failed",
        )
        with (
            patch(
                "assemblyzero.workflows.janitor.fixers.run_command",
                side_effect=[MagicMock(returncode=0), failed_commit],
            ),
            patch("assemblyzero.workflows.janitor.fixers.alert_operator") as mock_alert,
        ):
            with pytest.raises(subprocess.CalledProcessError):
                fixers.create_fix_commit("/repo", "broken_link", ["README.md"], "msg")
            mock_alert.assert_called_once()

    def test_create_fix_commit_nothing_to_commit_tolerated(self) -> None:
        nothing = subprocess.CompletedProcess(
            args=["git", "commit", "-m", "msg"],
            returncode=1,
            stdout="nothing to commit, working tree clean",
            stderr="",
        )
        with (
            patch(
                "assemblyzero.workflows.janitor.fixers.run_command",
                side_effect=[MagicMock(returncode=0), nothing],
            ),
            patch("assemblyzero.workflows.janitor.fixers.alert_operator") as mock_alert,
        ):
            fixers.create_fix_commit("/repo", "broken_link", ["README.md"], "msg")
            mock_alert.assert_not_called()

    def test_create_fix_pr_gh_nonzero_alerts_and_raises(self) -> None:
        with (
            patch(
                "assemblyzero.workflows.janitor.fixers.run_command",
                side_effect=[
                    MagicMock(returncode=0),
                    MagicMock(returncode=0),
                    MagicMock(returncode=1, stdout="", stderr="GraphQL error"),
                ],
            ),
            patch("assemblyzero.workflows.janitor.fixers.alert_operator") as mock_alert,
        ):
            with pytest.raises(RuntimeError, match="GraphQL error"):
                fixers.create_fix_pr("/repo", "janitor/fixes", "msg")
            mock_alert.assert_called_once()

    def test_create_fix_pr_push_failure_alerts_and_raises(self) -> None:
        with (
            patch(
                "assemblyzero.workflows.janitor.fixers.run_command",
                side_effect=[
                    MagicMock(returncode=0),
                    subprocess.CalledProcessError(1, ["git", "push"]),
                ],
            ),
            patch("assemblyzero.workflows.janitor.fixers.alert_operator") as mock_alert,
        ):
            with pytest.raises(subprocess.CalledProcessError):
                fixers.create_fix_pr("/repo", "janitor/fixes", "msg")
            mock_alert.assert_called_once()


class TestGraphLoudFailure4584:
    """#4584: assemblyzero/workflows/janitor/graph.py."""

    def test_sweeper_routes_errored_probe_to_halt_and_alerts(self, tmp_path: Path) -> None:
        def boom(_repo_root: str) -> ProbeResult:
            raise RuntimeError("git exploded")

        with (
            patch(
                "assemblyzero.workflows.janitor.graph.get_probes",
                return_value=[("links", boom)],
            ),
            patch("assemblyzero.workflows.janitor.graph.alert_operator") as mock_halt_alert,
            patch("assemblyzero.workflows.janitor.probes.alert_operator") as mock_probe_alert,
        ):
            compiled = graph.build_janitor_graph()
            final = compiled.invoke(_base_state(str(tmp_path)))

        assert final["exit_code"] == 2
        assert "git exploded" in (final.get("halt_reason") or "")
        mock_probe_alert.assert_called_once()
        mock_halt_alert.assert_called_once()

    def test_route_after_sweep_halts_on_probe_error_even_without_findings(self) -> None:
        state = _base_state(
            probe_results=[
                ProbeResult(probe="links", status="error", error_message="boom")
            ],
            all_findings=[],
        )
        assert graph.route_after_sweep(state) == "HALT"

    def test_n1_fixer_empty_pr_url_halts(self, tmp_path: Path) -> None:
        readme = tmp_path / "README.md"
        readme.write_text("[a](./old.md)\n", encoding="utf-8")
        finding = Finding(
            probe="links",
            category="broken_link",
            message="Broken",
            severity="warning",
            fixable=True,
            file_path="README.md",
            line_number=1,
            fix_data={"old_link": "./old.md", "new_link": "./new.md"},
        )
        state = _base_state(
            str(tmp_path),
            create_pr=True,
            all_findings=[finding],
        )
        with patch(
            "assemblyzero.workflows.janitor.graph._fixers.create_fix_pr",
            return_value=None,
        ):
            out = graph.n1_fixer(state)
        assert out["exit_code"] == 2
        assert out.get("halt_reason")
        assert graph.route_after_fix({**state, **out}) == "HALT"

    def test_n2_reporter_refuses_errored_probes(self, tmp_path: Path) -> None:
        state = _base_state(
            str(tmp_path),
            probe_results=[
                ProbeResult(probe="harvest", status="error", error_message="crashed")
            ],
        )
        with patch("assemblyzero.workflows.janitor.graph.alert_operator") as mock_alert:
            with pytest.raises(RuntimeError, match="probe failure"):
                graph.n2_reporter(state)
            mock_alert.assert_called_once()


class TestProbesLoudFailure4585To4596:
    """#4585, #4588, #4589, #4591, #4595, #4596."""

    def test_run_probe_safe_logs_and_alerts(self) -> None:
        def exploding(_repo: str) -> ProbeResult:
            raise RuntimeError("kaboom")

        with patch("assemblyzero.workflows.janitor.probes.alert_operator") as mock_alert:
            res = run_probe_safe("links", exploding, "/repo")
        assert res.status == "error"
        assert "kaboom" in (res.error_message or "")
        mock_alert.assert_called_once()

    def test_probe_drift_alerts_and_reraises(self) -> None:
        with (
            patch(
                "assemblyzero.workflows.janitor.probes.drift.build_drift_report",
                side_effect=RuntimeError("drift failure"),
            ),
            patch("assemblyzero.workflows.janitor.probes.drift.alert_operator") as mock_alert,
        ):
            with pytest.raises(RuntimeError, match="drift failure"):
                probe_drift("/repo")
            mock_alert.assert_called_once()

    def test_probe_harvest_missing_script_alerts_and_raises(self, tmp_path: Path) -> None:
        with patch("assemblyzero.workflows.janitor.probes.harvest.alert_operator") as mock_alert:
            with pytest.raises(FileNotFoundError, match="assemblyzero-harvest.py"):
                probe_harvest(str(tmp_path))
            mock_alert.assert_called_once()

    def test_probe_harvest_nonzero_exit_alerts_and_raises(self, tmp_path: Path) -> None:
        script = tmp_path / "assemblyzero-harvest.py"
        script.write_text("#!/usr/bin/env python3\n", encoding="utf-8")
        with (
            patch(
                "assemblyzero.workflows.janitor.probes.harvest.run_command",
                return_value=MagicMock(returncode=2, stdout="", stderr="harvest exploded"),
            ),
            patch("assemblyzero.workflows.janitor.probes.harvest.alert_operator") as mock_alert,
        ):
            with pytest.raises(RuntimeError, match="harvest exploded"):
                probe_harvest(str(tmp_path))
            mock_alert.assert_called_once()

    def test_probe_harvest_timeout_alerts_and_raises(self, tmp_path: Path) -> None:
        script = tmp_path / "assemblyzero-harvest.py"
        script.write_text("#!/usr/bin/env python3\n", encoding="utf-8")
        with (
            patch(
                "assemblyzero.workflows.janitor.probes.harvest.run_command",
                side_effect=subprocess.TimeoutExpired(cmd=["python", str(script)], timeout=120),
            ),
            patch("assemblyzero.workflows.janitor.probes.harvest.alert_operator") as mock_alert,
        ):
            with pytest.raises(RuntimeError, match="timed out"):
                probe_harvest(str(tmp_path))
            mock_alert.assert_called_once()

    def test_probe_harvest_unexpected_exception_alerts_and_reraises(self, tmp_path: Path) -> None:
        script = tmp_path / "assemblyzero-harvest.py"
        script.write_text("#!/usr/bin/env python3\n", encoding="utf-8")
        with (
            patch(
                "assemblyzero.workflows.janitor.probes.harvest.run_command",
                side_effect=OSError("exec denied"),
            ),
            patch("assemblyzero.workflows.janitor.probes.harvest.alert_operator") as mock_alert,
        ):
            with pytest.raises(OSError, match="exec denied"):
                probe_harvest(str(tmp_path))
            mock_alert.assert_called_once()

    def test_links_probe_failures_raise_loudly_and_security_contract_kept(
        self, tmp_path: Path
    ) -> None:
        with patch(
            "assemblyzero.workflows.janitor.probes.links.run_command",
            return_value=MagicMock(returncode=128, stdout="", stderr="not a repo"),
        ):
            with pytest.raises(RuntimeError, match="git ls-files"):
                find_markdown_files(str(tmp_path))
            with pytest.raises(RuntimeError, match="git ls-files"):
                find_likely_target("./missing.md", str(tmp_path))

        with pytest.raises(FileNotFoundError):
            extract_internal_links(str(tmp_path / "does-not-exist.md"))

        md = tmp_path / "README.md"
        md.write_text("", encoding="utf-8")
        assert resolve_link(str(md), "../../etc/passwd", str(tmp_path)) is False

    def test_todo_probe_failures_raise_loudly(self, tmp_path: Path) -> None:
        with (
            patch(
                "assemblyzero.workflows.janitor.probes.todo.run_command",
                return_value=MagicMock(returncode=128, stdout="", stderr="bad repo"),
            ),
            pytest.raises(RuntimeError, match="git ls-files"),
        ):
            find_source_files(str(tmp_path))

        with pytest.raises(FileNotFoundError):
            extract_todos(str(tmp_path / "missing.py"))

        with (
            patch(
                "assemblyzero.workflows.janitor.probes.todo.run_command",
                return_value=MagicMock(returncode=128, stdout="", stderr="no such file"),
            ),
            pytest.raises(RuntimeError, match="git blame failed"),
        ):
            get_line_date("/repo", "missing.py", 1)

        with (
            patch(
                "assemblyzero.workflows.janitor.probes.todo.run_command",
                return_value=MagicMock(returncode=0, stdout="author-time not-an-int\n"),
            ),
            pytest.raises(ValueError, match="author-time"),
        ):
            get_line_date("/repo", "a.py", 1)

    def test_worktrees_probe_failures_raise_loudly(self) -> None:
        with (
            patch(
                "assemblyzero.workflows.janitor.probes.worktrees.run_command",
                return_value=MagicMock(returncode=128, stdout="", stderr="bad git"),
            ),
            pytest.raises(RuntimeError, match="git worktree list"),
        ):
            list_worktrees("/repo")

        with (
            patch(
                "assemblyzero.workflows.janitor.probes.worktrees.run_command",
                return_value=MagicMock(returncode=128, stdout="", stderr="unknown rev"),
            ),
            pytest.raises(RuntimeError, match="git log failed"),
        ):
            get_branch_last_commit_date("/repo", "missing")

        with (
            patch(
                "assemblyzero.workflows.janitor.probes.worktrees.run_command",
                return_value=MagicMock(returncode=0, stdout="not-a-date\n"),
            ),
            pytest.raises(ValueError, match="Invalid ISO 8601"),
        ):
            get_branch_last_commit_date("/repo", "main")

        with (
            patch(
                "assemblyzero.workflows.janitor.probes.worktrees.run_command",
                return_value=MagicMock(returncode=128, stdout="", stderr="bad target"),
            ),
            pytest.raises(RuntimeError, match="git branch --merged"),
        ):
            is_branch_merged("/repo", "feat")


class TestReporterLoudFailure4597:
    """#4597: assemblyzero/workflows/janitor/reporter.py."""

    def test_validate_gh_cli_timeout_alerts_and_raises(self) -> None:
        with (
            patch(
                "assemblyzero.workflows.janitor.reporter.run_command",
                side_effect=subprocess.TimeoutExpired(cmd=["gh", "auth", "status"], timeout=30),
            ),
            patch("assemblyzero.workflows.janitor.reporter.alert_operator") as mock_alert,
        ):
            with pytest.raises(RuntimeError, match="gh auth status timed out"):
                reporter.GitHubReporter("/repo")
            mock_alert.assert_called_once()

    def test_find_existing_report_timeout_nonzero_and_bad_json_alert_and_raise(self) -> None:
        with (
            patch(
                "assemblyzero.workflows.janitor.reporter.run_command",
                side_effect=[
                    MagicMock(returncode=0),
                    subprocess.TimeoutExpired(cmd=["gh", "issue", "list"], timeout=30),
                ],
            ),
            patch("assemblyzero.workflows.janitor.reporter.alert_operator") as mock_alert,
        ):
            gh_rep = reporter.GitHubReporter("/repo")
            with pytest.raises(RuntimeError, match="gh issue list timed out"):
                gh_rep.find_existing_report()
            mock_alert.assert_called_once()

        with (
            patch(
                "assemblyzero.workflows.janitor.reporter.run_command",
                side_effect=[
                    MagicMock(returncode=0),
                    MagicMock(returncode=1, stdout="", stderr="network down"),
                ],
            ),
            patch("assemblyzero.workflows.janitor.reporter.alert_operator") as mock_alert,
        ):
            gh_rep = reporter.GitHubReporter("/repo")
            with pytest.raises(RuntimeError, match="network down"):
                gh_rep.find_existing_report()
            mock_alert.assert_called_once()

        with (
            patch(
                "assemblyzero.workflows.janitor.reporter.run_command",
                side_effect=[
                    MagicMock(returncode=0),
                    MagicMock(returncode=0, stdout="{bad json"),
                ],
            ),
            patch("assemblyzero.workflows.janitor.reporter.alert_operator") as mock_alert,
        ):
            gh_rep = reporter.GitHubReporter("/repo")
            with pytest.raises(ValueError, match="Failed to parse gh issue list"):
                gh_rep.find_existing_report()
            mock_alert.assert_called_once()

    def test_create_and_update_report_timeouts_and_failures_alert(self) -> None:
        with (
            patch(
                "assemblyzero.workflows.janitor.reporter.run_command",
                side_effect=[
                    MagicMock(returncode=0),
                    subprocess.TimeoutExpired(cmd=["gh", "issue", "create"], timeout=30),
                    MagicMock(returncode=1, stderr="forbidden"),
                    subprocess.TimeoutExpired(cmd=["gh", "issue", "edit"], timeout=30),
                    MagicMock(returncode=1, stderr="not found"),
                ],
            ),
            patch("assemblyzero.workflows.janitor.reporter.alert_operator") as mock_alert,
        ):
            gh_rep = reporter.GitHubReporter("/repo")
            with pytest.raises(RuntimeError, match="gh issue create timed out"):
                gh_rep.create_report("t", "b", "warning")
            with pytest.raises(RuntimeError, match="forbidden"):
                gh_rep.create_report("t", "b", "warning")
            with pytest.raises(RuntimeError, match="gh issue edit timed out"):
                gh_rep.update_report("https://github.com/o/r/issues/1", "b", "warning")
            with pytest.raises(RuntimeError, match="not found"):
                gh_rep.update_report("https://github.com/o/r/issues/1", "b", "warning")
            assert mock_alert.call_count == 4

    def test_build_report_body_alerts_on_probe_errors(self) -> None:
        with patch("assemblyzero.workflows.janitor.reporter.alert_operator") as mock_alert:
            body = reporter.build_report_body(
                [],
                [],
                [ProbeResult(probe="links", status="error", error_message="boom")],
            )
        assert "## Probe Errors" in body
        mock_alert.assert_called_once()
