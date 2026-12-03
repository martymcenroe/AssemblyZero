"""Regression tests for Standard 0034 loud-failure compliance in parallel & scout workflows.

Covers:
- #4603: assemblyzero/workflows/parallel/coordinator.py (3 sites)
- #4604: assemblyzero/workflows/parallel/credential_coordinator.py (1 site)
- #4605: assemblyzero/workflows/scout/budget.py (1 site)
- #4606: assemblyzero/workflows/scout/graph.py (1 site)
- #4607: assemblyzero/workflows/scout/instrumentation.py (2 sites)
- #4608: assemblyzero/workflows/scout/nodes.py (13 sites)
- #4609: assemblyzero/workflows/scout/templates.py (1 site)
"""

from __future__ import annotations

import logging
import subprocess
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from github import GithubException

from assemblyzero.workflows.parallel import coordinator as parallel_coord
from assemblyzero.workflows.parallel.coordinator import (
    ParallelCoordinator,
    ParallelInterruptedError,
)
from assemblyzero.workflows.parallel.credential_coordinator import CredentialCoordinator
from assemblyzero.workflows.scout import budget as scout_budget
from assemblyzero.workflows.scout import graph as scout_graph
from assemblyzero.workflows.scout import instrumentation as scout_inst
from assemblyzero.workflows.scout import nodes as scout_nodes
from assemblyzero.workflows.scout import templates as scout_templates
from assemblyzero.workflows.scout.graph import (
    ExternalRepo,
    build_scout_graph,
    create_initial_state,
    scout_halt_node,
)


def _sample_repo(name: str = "owner/repo") -> ExternalRepo:
    return ExternalRepo(
        name=name,
        url=f"https://github.com/{name}",
        stars=500,
        description="Sample repo",
        license_type="MIT",
        readme_summary="",
        code_snippets="",
    )


class TestParallelCoordinatorLoudFailure:
    """Issue #4603: assemblyzero/workflows/parallel/coordinator.py."""

    def test_106_shutdown_during_submission_checkpoints_unsubmitted_and_raises(
        self, monkeypatch, capsys
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(parallel_coord, "alert_operator", lambda **kw: alerts.append(kw))
        with patch("signal.signal"):
            coord = ParallelCoordinator(max_workers=2)
        coord._shutdown_event.set()

        worker = MagicMock()
        with pytest.raises(ParallelInterruptedError) as exc_info:
            coord.execute_parallel(["a", "b", "c"], worker, str)

        worker.assert_not_called()
        assert exc_info.value.checkpoints == ["a", "b", "c"]
        assert coord.get_checkpoints() == ["a", "b", "c"]
        assert "ERROR:" in capsys.readouterr().err
        assert len(alerts) == 1

    def test_119_shutdown_during_collection_raises_with_checkpointed_items(
        self, monkeypatch, capsys
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(parallel_coord, "alert_operator", lambda **kw: alerts.append(kw))
        with patch("signal.signal"):
            coord = ParallelCoordinator(max_workers=1)

        started = threading.Event()

        def slow_worker(item: str, _cred: str | None) -> None:
            if item == "item-1":
                started.set()
                time.sleep(0.25)

        def trigger() -> None:
            started.wait(timeout=2.0)
            time.sleep(0.05)
            coord._shutdown_event.set()

        t = threading.Thread(target=trigger)
        t.start()
        with pytest.raises(ParallelInterruptedError) as exc_info:
            coord.execute_parallel(["item-1", "item-2", "item-3"], slow_worker, str)
        t.join(timeout=2.0)

        assert exc_info.value.checkpoints
        assert "ERROR:" in capsys.readouterr().err
        assert len(alerts) == 1

    def test_169_worker_failure_logs_error_and_alerts_operator(
        self, monkeypatch, capsys
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(parallel_coord, "alert_operator", lambda **kw: alerts.append(kw))
        with patch("signal.signal"):
            coord = ParallelCoordinator(max_workers=1)

        def boom(item: str, _cred: str | None) -> None:
            raise RuntimeError(f"kaboom on {item}")

        stats, results = coord.execute_parallel(["job-7"], boom, str)
        assert stats.failed == 1
        assert results[0].success is False
        assert "kaboom on job-7" in (results[0].error or "")
        err = capsys.readouterr().err
        assert "ERROR:" in err
        assert "job-7" in err
        assert len(alerts) == 1
        assert "job-7" in alerts[0]["what"]


class TestCredentialCoordinatorLoudFailure:
    """Issue #4604: assemblyzero/workflows/parallel/credential_coordinator.py."""

    def test_117_release_unknown_or_unused_credential_raises_value_error(
        self, capsys
    ) -> None:
        coord = CredentialCoordinator(["key-alpha-123456"])
        with pytest.raises(ValueError, match="not currently in use"):
            coord.release("key-alpha-123456")
        assert "ERROR:" in capsys.readouterr().err

        with pytest.raises(ValueError, match="not currently in use"):
            coord.release("completely-unknown-key")


class TestScoutBudgetLoudFailure:
    """Issue #4605: assemblyzero/workflows/scout/budget.py."""

    def test_25_tiktoken_failure_logs_error_and_reraises(
        self, monkeypatch, capsys, caplog
    ) -> None:
        monkeypatch.setattr(
            scout_budget.tiktoken,
            "get_encoding",
            MagicMock(side_effect=RuntimeError("codec broken")),
        )
        with caplog.at_level(logging.ERROR), pytest.raises(RuntimeError, match="codec broken"):
            scout_budget.estimate_tokens("hello world")
        assert "ERROR:" in capsys.readouterr().err
        assert any(r.levelno >= logging.ERROR for r in caplog.records)


class TestScoutGraphLoudFailure:
    """Issue #4606: assemblyzero/workflows/scout/graph.py."""

    def test_34_graph_routes_halt_reason_to_alerting_halt_node(
        self, monkeypatch, capsys
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(scout_graph, "alert_operator", lambda **kw: alerts.append(kw))
        monkeypatch.setattr(scout_nodes, "alert_operator", lambda **kw: alerts.append(kw))

        app = build_scout_graph()
        initial = create_initial_state(
            topic="testing",
            internal_file_path="src/secret.py",
            confirmed=False,
        )
        final_state = app.invoke(initial)

        assert final_state.get("halt_reason")
        assert "confirmation" in final_state["halt_reason"].lower()
        assert final_state.get("final_brief") == ""
        assert "ERROR:" in capsys.readouterr().err
        assert any("HALT" in a["where"] for a in alerts)

    def test_halt_node_synthesizes_message_from_errors_list(self, monkeypatch) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(scout_graph, "alert_operator", lambda **kw: alerts.append(kw))
        state = create_initial_state("testing")
        state["errors"] = ["boom"]
        out = scout_halt_node(state)
        assert out["halt_reason"] == "boom"
        assert len(alerts) == 1


class TestScoutInstrumentationLoudFailure:
    """Issue #4607: assemblyzero/workflows/scout/instrumentation.py."""

    def test_48_langsmith_setup_failure_logs_error_alerts_and_raises(
        self, monkeypatch, capsys
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(scout_inst, "alert_operator", lambda **kw: alerts.append(kw))

        class _ExplodingEnv(dict):
            def __setitem__(self, key: str, value: str) -> None:
                if key.startswith("LANGCHAIN_"):
                    raise OSError("env read-only")
                super().__setitem__(key, value)

        env = _ExplodingEnv({"LANGSMITH_API_KEY": "present"})
        monkeypatch.setattr(scout_inst.os, "environ", env)

        with pytest.raises(OSError, match="env read-only"):
            scout_inst.setup_tracing(enable_langsmith=True, log_to_file=False)

        assert "ERROR:" in capsys.readouterr().err
        assert len(alerts) == 1

    def test_122_failed_api_call_logs_error_and_alerts_operator(
        self, monkeypatch, capsys, caplog
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(scout_inst, "alert_operator", lambda **kw: alerts.append(kw))

        with caplog.at_level(logging.ERROR):
            scout_inst.log_api_call(
                service="github",
                operation="search",
                duration_ms=42.5,
                success=False,
                details={"status": 503},
            )

        assert any(
            r.levelno >= logging.ERROR and "FAILED" in r.getMessage()
            for r in caplog.records
        )
        assert "ERROR:" in capsys.readouterr().err
        assert len(alerts) == 1
        assert "github.search" in alerts[0]["what"]


class TestScoutNodesLoudFailure:
    """Issue #4608: assemblyzero/workflows/scout/nodes.py (13 sites)."""

    def test_33_gh_auth_token_nonzero_raises_with_stderr(self, capsys) -> None:
        proc = subprocess.CompletedProcess(
            ["gh", "auth", "token"], returncode=1, stdout="", stderr="auth expired"
        )
        with (
            patch("assemblyzero.workflows.scout.nodes.run_command", return_value=proc),
            pytest.raises(RuntimeError, match="auth expired"),
        ):
            scout_nodes._get_github_client()
        assert "ERROR:" in capsys.readouterr().err

    def test_36_gh_auth_token_timeout_and_missing_log_error_and_raise(
        self, capsys
    ) -> None:
        with (
            patch(
                "assemblyzero.workflows.scout.nodes.run_command",
                side_effect=subprocess.TimeoutExpired(["gh"], 10),
            ),
            pytest.raises(subprocess.TimeoutExpired),
        ):
            scout_nodes._get_github_client()
        assert "ERROR:" in capsys.readouterr().err

        with (
            patch(
                "assemblyzero.workflows.scout.nodes.run_command",
                side_effect=FileNotFoundError("no gh"),
            ),
            pytest.raises(FileNotFoundError),
        ):
            scout_nodes._get_github_client()
        assert "ERROR:" in capsys.readouterr().err

    def test_80_explorer_empty_topic_returns_halt_reason(
        self, monkeypatch, capsys
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(scout_nodes, "alert_operator", lambda **kw: alerts.append(kw))
        state = create_initial_state("   ")
        out = scout_nodes.explorer_node(state)
        assert out.get("halt_reason")
        assert "topic" in out["halt_reason"].lower()
        assert "ERROR:" in capsys.readouterr().err
        assert len(alerts) == 1

    def test_126_explorer_github_exception_returns_halt_reason(
        self, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(scout_nodes, "alert_operator", lambda **kw: alerts.append(kw))
        mock_client = MagicMock()
        mock_client.search_repositories.side_effect = GithubException(
            502, {"message": "Bad Gateway"}, {}
        )
        state = create_initial_state("langgraph", offline_mode=False)
        with patch(
            "assemblyzero.workflows.scout.nodes._get_github_client",
            return_value=mock_client,
        ):
            out = scout_nodes.explorer_node(state)
        assert out.get("halt_reason")
        assert "found_repos" not in out
        assert len(alerts) == 1

    def test_157_extractor_prefetch_budget_exhaustion_returns_halt_reason(
        self, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(scout_nodes, "alert_operator", lambda **kw: alerts.append(kw))
        state = create_initial_state("topic", offline_mode=True, max_tokens=10)
        state["current_token_usage"] = 10
        state["found_repos"] = [_sample_repo()]
        out = scout_nodes.extractor_node(state)
        assert out.get("halt_reason")
        assert "budget" in out["halt_reason"].lower()
        assert len(alerts) == 1

    def test_174_extractor_readme_fetch_failure_alerts_and_returns_halt_reason(
        self, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(scout_nodes, "alert_operator", lambda **kw: alerts.append(kw))
        gh_repo = MagicMock()
        gh_repo.get_readme.side_effect = RuntimeError("403 rate limited")
        mock_client = MagicMock()
        mock_client.get_repo.return_value = gh_repo

        state = create_initial_state("topic", offline_mode=False)
        state["found_repos"] = [_sample_repo()]
        with patch(
            "assemblyzero.workflows.scout.nodes._get_github_client",
            return_value=mock_client,
        ):
            out = scout_nodes.extractor_node(state)
        assert out.get("halt_reason")
        assert "403 rate limited" in out["halt_reason"]
        assert len(alerts) == 1

    def test_179_extractor_repo_fetch_failure_alerts_and_returns_halt_reason(
        self, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(scout_nodes, "alert_operator", lambda **kw: alerts.append(kw))
        mock_client = MagicMock()
        mock_client.get_repo.side_effect = RuntimeError("network reset")

        state = create_initial_state("topic", offline_mode=False)
        state["found_repos"] = [_sample_repo()]
        with patch(
            "assemblyzero.workflows.scout.nodes._get_github_client",
            return_value=mock_client,
        ):
            out = scout_nodes.extractor_node(state)
        assert out.get("halt_reason")
        assert "network reset" in out["halt_reason"]
        assert len(alerts) == 1

    def test_197_extractor_postfetch_budget_exceeded_returns_halt_reason(
        self, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(scout_nodes, "alert_operator", lambda **kw: alerts.append(kw))
        state = create_initial_state("topic", offline_mode=True, max_tokens=5)
        state["found_repos"] = [_sample_repo()]
        with patch(
            "assemblyzero.workflows.scout.nodes.load_fixture",
            return_value={"readme": "word " * 200, "license": "MIT"},
        ):
            out = scout_nodes.extractor_node(state)
        assert out.get("halt_reason")
        assert "budget" in out["halt_reason"].lower()
        assert len(alerts) == 1

    def test_216_gap_analyst_loads_internal_file_or_halts_when_unreadable(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(scout_nodes, "alert_operator", lambda **kw: alerts.append(kw))

        missing = tmp_path / "missing.py"
        state = create_initial_state(
            "topic", internal_file_path=str(missing), offline_mode=True
        )
        out = scout_nodes.gap_analyst_node(state)
        assert out.get("halt_reason")
        assert "missing.py" in out["halt_reason"]
        assert len(alerts) == 1

        real_file = tmp_path / "impl.py"
        real_file.write_text("def real_impl():\n    return 42\n", encoding="utf-8")
        ok_state = create_initial_state(
            "topic", internal_file_path=str(real_file), offline_mode=True
        )
        ok_out = scout_nodes.gap_analyst_node(ok_state)
        assert "gap_analysis" in ok_out
        assert not ok_out.get("halt_reason")

    def test_274_and_277_gap_analyst_empty_llm_or_error_alerts_and_halts(
        self, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(scout_nodes, "alert_operator", lambda **kw: alerts.append(kw))

        empty_res = MagicMock(success=True, response="   ")
        provider = MagicMock()
        provider.invoke.return_value = empty_res
        state = create_initial_state("topic", offline_mode=False)
        state["found_repos"] = [_sample_repo()]

        with patch("assemblyzero.core.llm_provider.get_provider", return_value=provider):
            out = scout_nodes.gap_analyst_node(state)
        assert out.get("halt_reason")
        assert "empty response" in out["halt_reason"].lower()
        assert "gap_analysis" not in out
        assert len(alerts) == 1

    def test_310_scribe_empty_gap_analysis_returns_halt_reason(
        self, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(scout_nodes, "alert_operator", lambda **kw: alerts.append(kw))
        state = create_initial_state("topic")
        state["gap_analysis"] = "   "
        out = scout_nodes.scribe_node(state)
        assert out.get("halt_reason")
        assert "final_brief" not in out
        assert len(alerts) == 1

    def test_327_confirmation_unconfirmed_returns_halt_reason(
        self, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(scout_nodes, "alert_operator", lambda **kw: alerts.append(kw))
        state = create_initial_state(
            "topic", internal_file_path="src/code.py", confirmed=False
        )
        out = scout_nodes.confirmation_node(state)
        assert out.get("halt_reason")
        assert out.get("errors")
        assert len(alerts) == 1


class TestScoutTemplatesLoudFailure:
    """Issue #4609: assemblyzero/workflows/scout/templates.py."""

    def test_60_empty_gap_analysis_raises_value_error(self, capsys) -> None:
        with pytest.raises(ValueError, match="gap_analysis"):
            scout_templates.generate_innovation_brief("topic", [], "   ")
        assert "ERROR:" in capsys.readouterr().err
