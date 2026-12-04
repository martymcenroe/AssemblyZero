"""Regression tests for Standard 0034 / ADR 0236 loud failure in orchestrator.

Covers issues #4599, #4600, #4601, #4602.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from assemblyzero.core.llm_provider import LLMCallResult
from assemblyzero.utils.git import GitBranchError
from assemblyzero.workflows.orchestrator import config, graph, resume, stages
from assemblyzero.workflows.orchestrator.state import create_initial_state


@pytest.fixture(autouse=True)
def _fake_ses_client(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("assemblyzero.core.alert._ses_client", lambda: MagicMock())


class TestConfigLoudFailure4599:
    """#4599: assemblyzero/workflows/orchestrator/config.py."""

    def test_unknown_override_key_alerts_and_raises(self) -> None:
        with patch("assemblyzero.workflows.orchestrator.config.alert_operator") as mock_alert:
            with pytest.raises(ValueError, match="max_stage_retrys"):
                config.load_config({"max_stage_retrys": 5})
            mock_alert.assert_called_once()


class TestGraphLoudFailure4600:
    """#4600: assemblyzero/workflows/orchestrator/graph.py."""

    def test_record_stage_entry_alerts_and_reraises(self, tmp_path: Path) -> None:
        state = create_initial_state(1, config.get_default_config(), target_repo=str(tmp_path))
        with (
            patch(
                "assemblyzero.speedrun.convergence.record_stage_enter",
                side_effect=OSError("disk full"),
            ),
            patch("assemblyzero.workflows.orchestrator.graph.alert_operator") as mock_alert,
        ):
            with pytest.raises(OSError, match="disk full"):
                graph._record_stage_entry(state, "lld")
            mock_alert.assert_called_once()

    def test_unknown_stage_alerts_and_raises(self) -> None:
        state = create_initial_state(1, config.get_default_config())
        state["current_stage"] = "bogus_stage"
        with patch("assemblyzero.workflows.orchestrator.graph.alert_operator") as mock_alert:
            with pytest.raises(graph.MissingStageRunnerError, match="bogus_stage"):
                graph._run_stage_node(state)
            mock_alert.assert_called_once()

    def test_terminal_gate_key_never_returns_finalize_on_empty_error(self) -> None:
        key = graph._terminal_gate_key("")
        assert key == graph.KEY_UNKNOWN_FAILURE
        assert key != graph.KEY_FINALIZE

    def test_record_terminal_alerts_and_reraises(self, tmp_path: Path) -> None:
        with (
            patch(
                "assemblyzero.speedrun.convergence.record_terminal",
                side_effect=OSError("cannot append"),
            ),
            patch("assemblyzero.workflows.orchestrator.graph.alert_operator") as mock_alert,
        ):
            with pytest.raises(OSError, match="cannot append"):
                graph._record_terminal(str(tmp_path), False, "impl", {}, "boom")
            mock_alert.assert_called_once()

    def test_write_run_record_alerts_and_reraises(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        blocked = tmp_path / "blocker"
        blocked.write_text("file", encoding="utf-8")
        monkeypatch.setattr(resume, "STATE_DIR", blocked / "nested")
        with patch("assemblyzero.workflows.orchestrator.graph.alert_operator") as mock_alert:
            with pytest.raises(OSError):
                graph._write_run_record(42, "table", True)
            mock_alert.assert_called_once()

    def test_orchestrate_base_branch_and_config_errors_alert(self) -> None:
        with (
            patch(
                "assemblyzero.workflows.orchestrator.graph.current_branch",
                side_effect=GitBranchError("detached HEAD"),
            ),
            patch("assemblyzero.workflows.orchestrator.graph.alert_operator") as mock_alert,
        ):
            res = graph.orchestrate(issue_number=1)
        assert res["success"] is False
        assert "detached HEAD" in res["error_summary"]
        mock_alert.assert_called_once()

        with (
            patch(
                "assemblyzero.workflows.orchestrator.graph.current_branch",
                return_value="main",
            ),
            patch("assemblyzero.workflows.orchestrator.graph.validate_integration_branch"),
            patch("assemblyzero.workflows.orchestrator.graph.alert_operator") as mock_alert2,
        ):
            res2 = graph.orchestrate(issue_number=1, config={"max_stage_retries": -5})
        assert res2["success"] is False
        assert "Configuration errors" in res2["error_summary"]
        mock_alert2.assert_called_once()

    def test_orchestrate_non_success_empty_error_message_gets_non_empty_summary(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(resume, "STATE_DIR", tmp_path / "state")
        monkeypatch.setattr(resume, "LOCK_DIR", tmp_path / "locks")
        fake_app = MagicMock()
        fake_app.invoke.return_value = {
            "current_stage": "impl",
            "pr_url": "",
            "stage_results": {"triage": {"status": "passed"}, "impl": {"status": "failed"}},
            "error_message": "",
        }
        fake_graph = MagicMock()
        fake_graph.compile.return_value = fake_app
        with (
            patch("assemblyzero.workflows.orchestrator.graph.current_branch", return_value="main"),
            patch("assemblyzero.workflows.orchestrator.graph.validate_integration_branch"),
            patch("assemblyzero.workflows.orchestrator.graph.detect_existing_artifacts", return_value={}),
            patch("assemblyzero.workflows.orchestrator.graph.create_orchestration_graph", return_value=fake_graph),
            patch("assemblyzero.workflows.orchestrator.graph._record_terminal"),
        ):
            res = graph.orchestrate(issue_number=7, target_repo=str(tmp_path))
        assert res["success"] is False
        assert "impl" in res["error_summary"]
        assert "impl=failed" in res["error_summary"]


class TestResumeLoudFailure4601:
    """#4601: assemblyzero/workflows/orchestrator/resume.py."""

    def test_load_orchestration_state_corrupt_missing_keys_and_mismatch_raise(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(resume, "STATE_DIR", tmp_path)
        state_file = tmp_path / "7.json"

        state_file.write_text("{bad json", encoding="utf-8")
        with patch("assemblyzero.workflows.orchestrator.resume.alert_operator") as mock_alert:
            with pytest.raises(ValueError, match="Corrupt JSON"):
                resume.load_orchestration_state(7)
            mock_alert.assert_called_once()

        state_file.write_text(json.dumps({"issue_number": 7}), encoding="utf-8")
        with patch("assemblyzero.workflows.orchestrator.resume.alert_operator") as mock_alert:
            with pytest.raises(ValueError, match="current_stage"):
                resume.load_orchestration_state(7)
            mock_alert.assert_called_once()

        state_file.write_text(
            json.dumps({"issue_number": 99, "current_stage": "lld"}),
            encoding="utf-8",
        )
        with patch("assemblyzero.workflows.orchestrator.resume.alert_operator") as mock_alert:
            with pytest.raises(ValueError, match="mismatch"):
                resume.load_orchestration_state(7)
            mock_alert.assert_called_once()

    def test_acquire_and_live_pid_corrupt_lock_alert_and_raise(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(resume, "LOCK_DIR", tmp_path)
        lock_file = tmp_path / "12.lock"
        lock_file.write_text("{corrupt", encoding="utf-8")

        with patch("assemblyzero.workflows.orchestrator.resume.alert_operator") as mock_alert:
            with pytest.raises(RuntimeError, match="Corrupt or unreadable"):
                resume.acquire_orchestration_lock(12)
            mock_alert.assert_called_once()
        assert lock_file.exists()

        with patch("assemblyzero.workflows.orchestrator.resume.alert_operator") as mock_alert:
            with pytest.raises(RuntimeError, match="Unreadable or corrupt"):
                resume.live_orchestrator_pid(12)
            mock_alert.assert_called_once()


class TestStagesLoudFailure4602:
    """#4602: assemblyzero/workflows/orchestrator/stages.py."""

    def test_fetch_issue_body_and_settle_stage_alert_and_raise(self, tmp_path: Path) -> None:
        with (
            patch(
                "assemblyzero.workflows.requirements.precheck.fetch_issue",
                side_effect=RuntimeError("gh down"),
            ),
            patch("assemblyzero.workflows.orchestrator.stages.alert_operator") as mock_alert,
        ):
            with pytest.raises(RuntimeError, match="gh down"):
                stages.fetch_issue_body(str(tmp_path), 10)
            mock_alert.assert_called_once()

        lld = tmp_path / "LLD.md"
        lld.write_text("# LLD\n", encoding="utf-8")
        state = create_initial_state(10, config.get_default_config(), target_repo=str(tmp_path))
        with (
            patch(
                "assemblyzero.workflows.requirements.audit.save_settlement",
                side_effect=OSError("disk full"),
            ),
            patch.object(stages, "fetch_issue_body", return_value="body"),
            patch("assemblyzero.workflows.orchestrator.stages.alert_operator") as mock_alert,
        ):
            with pytest.raises(OSError, match="disk full"):
                stages.settle_stage(state, "lld", str(lld), "APPROVED")
            mock_alert.assert_called_once()

    def test_unresolved_test_failures_distinguishes_unmeasured_from_zero(self) -> None:
        assert stages._unresolved_test_failures({}) is None
        assert stages._unresolved_test_failures({"previous_green_failures": []}) == 0
        assert stages._unresolved_test_failures({"full_suite_regressions": ["t1"]}) == 1

    def test_classify_halt_transience_logs_unreadable_plan(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        bad_plan = tmp_path / "plan.json"
        bad_plan.write_text("{bad", encoding="utf-8")
        with caplog.at_level("ERROR"):
            res = stages._classify_halt_transience({"recovery_plan_path": str(bad_plan)})
        assert res is False
        assert any(str(bad_plan) in rec.message for rec in caplog.records)

    def test_synthesize_brief_summary_alerts_and_raises(self) -> None:
        with (
            patch.object(stages, "get_provider", side_effect=RuntimeError("provider down")),
            patch("assemblyzero.workflows.orchestrator.stages.alert_operator") as mock_alert,
        ):
            with pytest.raises(RuntimeError, match="provider down"):
                stages._synthesize_brief_summary("Title", "Body")
            mock_alert.assert_called_once()

        empty_provider = MagicMock()
        empty_provider.invoke.return_value = LLMCallResult(
            success=False,
            response="",
            raw_response="",
            error_message="empty",
            provider="mock",
            model_used="mock",
            duration_ms=1,
            attempts=1,
        )
        with (
            patch.object(stages, "get_provider", return_value=empty_provider),
            patch("assemblyzero.workflows.orchestrator.stages.alert_operator") as mock_alert,
        ):
            with pytest.raises(RuntimeError, match="empty/failure"):
                stages._synthesize_brief_summary("Title", "Body")
            mock_alert.assert_called_once()

    def test_triage_persist_failure_fails_stage(self, tmp_path: Path) -> None:
        """#2957: the brief helper writes the canonical brief itself (no temp
        copy), so it runs for real here with gh and the summary model faked,
        and the persist step that fails is its rename into place."""
        gh = MagicMock()
        gh.returncode = 0
        gh.stdout = json.dumps({"title": "Brief", "body": "Body."})
        gh.stderr = ""
        state = create_initial_state(5, config.get_default_config(), target_repo=str(tmp_path))
        with (
            patch.object(stages, "detect_existing_artifacts", return_value={}),
            patch.object(stages.subprocess, "run", return_value=gh),
            patch.object(stages, "_synthesize_brief_summary", return_value="Summary."),
            patch.object(stages.os, "replace", side_effect=OSError("read-only")),
            patch("assemblyzero.workflows.orchestrator.stages.alert_operator") as mock_alert,
        ):
            out = stages.run_triage_stage(state)
        assert out["stage_results"]["triage"]["status"] == "failed"
        assert "read-only" in out["stage_results"]["triage"]["error_message"]
        mock_alert.assert_called_once()

    def test_lld_revise_verdict_fails_even_with_gate_off(self, tmp_path: Path) -> None:
        lld = tmp_path / "LLD.md"
        lld.write_text("# LLD\n", encoding="utf-8")
        cfg = config.get_default_config()
        cfg["gates"]["lld"] = False
        cfg["skip_existing_lld"] = False
        state = create_initial_state(8, cfg, target_repo=str(tmp_path))

        fake_graph = MagicMock()
        fake_graph.compile.return_value = MagicMock()
        with (
            patch.object(stages, "detect_existing_artifacts", return_value={}),
            patch(
                "assemblyzero.workflows.requirements.graph.create_requirements_graph",
                return_value=fake_graph,
            ),
            patch(
                "assemblyzero.workflows.requirements.step_budget.invoke_with_budget",
                return_value={"final_lld_path": str(lld), "lld_status": "REVISE"},
            ),
            patch("assemblyzero.workflows.orchestrator.stages.alert_operator") as mock_alert,
        ):
            out = stages.run_lld_stage(state)
        assert out["stage_results"]["lld"]["status"] == "failed"
        assert "REVISE" in out["stage_results"]["lld"]["error_message"]
        mock_alert.assert_called_once()

    def test_ride_spec_on_lld_pr_failures_raise(self, tmp_path: Path) -> None:
        spec = tmp_path / "docs" / "spec.md"
        spec.parent.mkdir(parents=True)
        spec.write_text("# Spec\n", encoding="utf-8")
        missing_wt = tmp_path / "no-such-wt"

        with (
            patch(
                "assemblyzero.workflows.requirements.git_operations.lld_worktree_path_for",
                return_value=missing_wt,
            ),
            pytest.raises(RuntimeError, match="No LLD worktree"),
        ):
            stages._ride_spec_on_lld_pr(str(spec), str(tmp_path), 11)

        wt = tmp_path / "wt"
        wt.mkdir()
        with (
            patch(
                "assemblyzero.workflows.requirements.git_operations.lld_worktree_path_for",
                return_value=wt,
            ),
            pytest.raises(RuntimeError, match="not under target repo"),
        ):
            stages._ride_spec_on_lld_pr("/elsewhere/spec.md", str(tmp_path), 11)

        with (
            patch(
                "assemblyzero.workflows.requirements.git_operations.lld_worktree_path_for",
                return_value=wt,
            ),
            patch.object(
                stages,
                "run_command",
                return_value=subprocess.CompletedProcess(["git"], 128, "", "bad index"),
            ),
            pytest.raises(RuntimeError, match="git check-ignore failed"),
        ):
            stages._ride_spec_on_lld_pr(str(spec), str(tmp_path), 11)

        with (
            patch(
                "assemblyzero.workflows.requirements.git_operations.lld_worktree_path_for",
                return_value=wt,
            ),
            patch.object(
                stages,
                "run_command",
                side_effect=[
                    subprocess.CompletedProcess(["git"], 1, "", ""),
                    subprocess.CompletedProcess(["git"], 0, "", ""),
                    subprocess.CompletedProcess(["git"], 0, "", ""),
                    subprocess.CompletedProcess(["git"], 1, "", "push rejected"),
                ],
            ),
            pytest.raises(RuntimeError, match="push rejected"),
        ):
            stages._ride_spec_on_lld_pr(str(spec), str(tmp_path), 11)

    def test_record_spec_convergence_failure_alerts_and_raises(self, tmp_path: Path) -> None:
        with (
            patch(
                "assemblyzero.speedrun.prompt_telemetry.record_failure",
                side_effect=OSError("disk full"),
            ),
            patch("assemblyzero.workflows.orchestrator.stages.alert_operator") as mock_alert,
        ):
            with pytest.raises(OSError, match="disk full"):
                stages._record_spec_convergence_failure(
                    str(tmp_path),
                    1,
                    {"review_verdict": "REVISE", "review_feedback": "bad table"},
                    10.0,
                    {},
                )
            mock_alert.assert_called_once()

    def test_git_helpers_raise_on_non_expected_exit_codes(self) -> None:
        err = subprocess.CompletedProcess(["git"], 128, "", "corrupt repo")
        with (
            patch.object(stages, "run_command", return_value=err),
            pytest.raises(RuntimeError, match="git show-ref failed"),
        ):
            stages._classify_leftover_branch("/repo", "issue-1", "main")

        with (
            patch.object(stages, "run_command", return_value=err),
            pytest.raises(RuntimeError, match="git branch --list"),
        ):
            stages._recoverable_attempt_branch("/repo", 1, "main")

        with (
            patch.object(stages, "run_command", return_value=err),
            pytest.raises(RuntimeError, match="git branch --list"),
        ):
            stages._best_measured_attempt("/repo", 1, "main")

        with (
            patch.object(stages, "run_command", return_value=err),
            pytest.raises(RuntimeError, match="git fetch origin"),
        ):
            stages._reconcile_stale_remote_branch("/wt", "issue-1")

    def test_cleanup_fails_on_unconfirmed_lld_or_worktree_error(self, tmp_path: Path) -> None:
        state = create_initial_state(15, config.get_default_config(), target_repo=str(tmp_path))
        with (
            patch.object(stages, "_remove_orchestrator_worktrees"),
            patch("assemblyzero.workflows.orchestrator.stages.alert_operator") as mock_alert,
        ):
            out = stages.run_cleanup_stage(state)
        assert out["stage_results"]["cleanup"]["status"] == "failed"
        assert "lld_pr_url" in out["stage_results"]["cleanup"]["error_message"]
        mock_alert.assert_called_once()

        wt = tmp_path / "wt"
        wt.mkdir()
        with (
            patch(
                "assemblyzero.workflows.requirements.git_operations.lld_worktree_path_for",
                return_value=wt,
            ),
            patch(
                "assemblyzero.workflows.testing.nodes.cleanup_helpers.get_worktree_branch",
                side_effect=RuntimeError("branch unreadable"),
            ),
            patch("assemblyzero.workflows.orchestrator.stages.alert_operator") as mock_alert2,
        ):
            with pytest.raises(RuntimeError, match="branch unreadable"):
                stages._remove_orchestrator_worktrees(str(tmp_path), 15, True, [])
            mock_alert2.assert_called_once()
