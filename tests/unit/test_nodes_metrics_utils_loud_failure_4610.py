"""Loud-failure regression tests for nodes, metrics, telemetry sync, and utils.

Covers #4610, #4611, #4613, #4614, #4615, #4631, #4632, #4633, and #4634.
"""

from __future__ import annotations

import importlib
import logging
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from github import GithubException

from assemblyzero.metrics import cache as cache_mod
from assemblyzero.metrics import collector as collector_mod
from assemblyzero.metrics.models import RepoMetrics
from assemblyzero.nodes import inventory as inv_mod
from assemblyzero.nodes import smoke_test_node as smoke_mod
from assemblyzero.telemetry import emitter as emitter_mod
from assemblyzero.telemetry import sync as sync_mod
from assemblyzero.utils import github_metrics_client as gh_client_mod
from assemblyzero.utils import markdown_inventory as md_inv_mod
from assemblyzero.utils import metrics_aggregator as agg_mod

rename_mod = importlib.import_module("assemblyzero.nodes.check_type_renames")


def _sample_metrics() -> RepoMetrics:
    return RepoMetrics(
        repo="owner/demo",
        period_start="2026-01-01T00:00:00+00:00",
        period_end="2026-01-31T00:00:00+00:00",
        issues_created=1,
        issues_closed=1,
        issues_open=0,
        workflows_used={},
        llds_generated=0,
        gemini_reviews=0,
        gemini_approvals=0,
        gemini_blocks=0,
        collection_timestamp="2026-01-31T00:00:00+00:00",
    )


class TestMetricsCacheLoudFailure4610:
    """Issue #4610: metrics/cache.py raises loudly on corruption and chmod failure."""

    def test_corrupt_or_non_dict_or_unreadable_cache_raises(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        bad_json = tmp_path / "bad.json"
        bad_json.write_text("{not json", encoding="utf-8")
        with pytest.raises(ValueError, match="bad.json"):
            cache_mod.load_cached_metrics("owner/demo", cache_path=bad_json)
        assert "ERROR:" in capsys.readouterr().err

        non_dict = tmp_path / "list.json"
        non_dict.write_text("[1, 2, 3]", encoding="utf-8")
        with pytest.raises(TypeError, match="not a JSON object"):
            cache_mod.load_cached_metrics("owner/demo", cache_path=non_dict)
        assert "ERROR:" in capsys.readouterr().err

        unreadable = tmp_path / "unreadable.json"
        unreadable.write_text("{}", encoding="utf-8")
        real_read_bytes = Path.read_bytes

        def fail_read(self: Path):
            if self == unreadable:
                raise PermissionError("denied")
            return real_read_bytes(self)

        monkeypatch.setattr(Path, "read_bytes", fail_read)
        with pytest.raises(PermissionError):
            cache_mod.load_cached_metrics("owner/demo", cache_path=unreadable)
        assert "ERROR:" in capsys.readouterr().err

    def test_chmod_failure_alerts_and_raises(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(cache_mod, "alert_operator", lambda **kw: alerts.append(kw) or kw)
        monkeypatch.setattr(cache_mod.os, "chmod", lambda *_a: (_ for _ in ()).throw(OSError("chmod denied")))

        with pytest.raises(OSError, match="chmod denied"):
            cache_mod.save_cached_metrics(
                "owner/demo", _sample_metrics(), ttl_minutes=60, cache_path=tmp_path / "c.json"
            )
        assert "ERROR:" in capsys.readouterr().err
        assert alerts


class TestMetricsCollectorLoudFailure4611:
    """Issue #4611: metrics/collector.py requires token and fails loudly on non-404 API errors."""

    def test_missing_token_raises_collection_error(self) -> None:
        with pytest.raises(collector_mod.CollectionError, match="No GitHub token"):
            collector_mod.collect_repo_metrics("owner/demo", "")

    def test_non_404_api_errors_raise_collection_error(self) -> None:
        repo = MagicMock()
        repo.full_name = "owner/demo"
        repo.get_contents.side_effect = GithubException(500, {"message": "server error"}, {})

        with pytest.raises(collector_mod.CollectionError, match="docs/lld/active"):
            collector_mod._detect_workflows_from_lld_filenames(repo)

        with pytest.raises(collector_mod.CollectionError, match="docs/lld/active"):
            collector_mod.count_lineage_artifacts(repo)

        with pytest.raises(collector_mod.CollectionError, match="docs/reports"):
            collector_mod.count_gemini_verdicts(repo)

    def test_empty_content_and_verdict_read_or_subdir_errors_raise_collection_error(self) -> None:
        cf = MagicMock()
        cf.path = "docs/reports/1/gemini-verdict.md"
        cf.content = None
        with pytest.raises(collector_mod.CollectionError, match="has no content"):
            collector_mod._get_file_content(cf)

        repo = MagicMock()
        repo.full_name = "owner/demo"
        report_dir = MagicMock(type="dir", path="docs/reports/1")
        bad_verdict = MagicMock(name="gemini-1.md", path="docs/reports/1/gemini-1.md")
        bad_verdict.name = "gemini-1.md"
        bad_verdict.content = "!!!not-valid-base64!!!"

        repo.get_contents.side_effect = lambda path: [report_dir] if path == "docs/reports" else [bad_verdict]
        with pytest.raises(collector_mod.CollectionError, match="gemini-1.md"):
            collector_mod.count_gemini_verdicts(repo)

        repo2 = MagicMock()
        repo2.full_name = "owner/demo"
        repo2.get_contents.side_effect = [
            [report_dir],
            GithubException(500, {"message": "subdir error"}, {}),
        ]
        with pytest.raises(collector_mod.CollectionError, match="docs/reports/1"):
            collector_mod.count_gemini_verdicts(repo2)


class TestCheckTypeRenamesLoudFailure4613:
    """Issue #4613: check_type_renames.py checks git returncodes and rejects malformed output."""

    def test_git_grep_failure_and_malformed_lines_raise(self) -> None:
        with (
            patch(
                "subprocess.run",
                return_value=subprocess.CompletedProcess(["git"], 2, stdout="", stderr="fatal grep"),
            ),
            pytest.raises(RuntimeError, match="git grep failed"),
        ):
            rename_mod.find_type_usages("Foo", [Path("/repo")], [])

        with (
            patch(
                "subprocess.run",
                return_value=subprocess.CompletedProcess(["git"], 0, stdout="malformed-line\n", stderr=""),
            ),
            pytest.raises(ValueError, match="Unparseable git grep output"),
        ):
            rename_mod.find_type_usages("Foo", [Path("/repo")], [])

        with (
            patch(
                "subprocess.run",
                return_value=subprocess.CompletedProcess(["git"], 0, stdout="a.py:notint:Foo\n", stderr=""),
            ),
            pytest.raises(ValueError, match="Non-integer line number"),
        ):
            rename_mod.find_type_usages("Foo", [Path("/repo")], [])

        with (
            patch("subprocess.run", side_effect=OSError("git missing")),
            pytest.raises(OSError, match="git missing"),
        ):
            rename_mod.find_type_usages("Foo", [Path("/repo")], [])

    def test_git_diff_and_rev_parse_failures_raise(self) -> None:
        with (
            patch(
                "subprocess.run",
                return_value=subprocess.CompletedProcess(["git"], 128, stdout="", stderr="not a git repo"),
            ),
            pytest.raises(RuntimeError, match="git diff --staged failed"),
        ):
            rename_mod.check_type_renames({})

        diff = "--- a/mod.py\n+++ b/mod.py\n@@ -1,2 +0,0 @@\n-class Foo:\n-    pass\n"
        with (
            patch(
                "subprocess.run",
                side_effect=[
                    subprocess.CompletedProcess(["git"], 0, stdout=diff, stderr=""),
                    subprocess.CompletedProcess(["git"], 128, stdout="", stderr="no toplevel"),
                ],
            ),
            pytest.raises(RuntimeError, match="git rev-parse --show-toplevel failed"),
        ):
            rename_mod.check_type_renames({})


class TestInventoryAndMarkdownInventoryLoudFailure4614And4633:
    """Issues #4614 & #4633: inventory node and markdown_inventory fail loudly."""

    def test_missing_docs_dir_raises_and_node_sets_error_message_and_alerts(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(inv_mod, "alert_operator", lambda **kw: alerts.append(kw) or kw)

        with pytest.raises(FileNotFoundError, match="docs"):
            inv_mod.scan_docs_directory(tmp_path / "docs")

        result = inv_mod.update_inventory_node({"repo_path": str(tmp_path)})
        assert result["inventory_updated"] is False
        assert "error_message" in result
        assert "docs" in result["error_message"]
        assert "ERROR:" in capsys.readouterr().err
        assert alerts

    def test_missing_tags_and_malformed_row_raise_value_error(
        self, tmp_path: Path
    ) -> None:
        no_tags = tmp_path / "no-tags.md"
        no_tags.write_text("# Header only\n", encoding="utf-8")
        with pytest.raises(ValueError, match="bounding tags"):
            md_inv_mod.extract_existing_inventory(no_tags)

        bad_row = tmp_path / "bad-row.md"
        bad_row.write_text(
            f"{md_inv_mod.START_TAG}\n"
            "| Path | Filename | Category | Status |\n"
            "|---|---|---|---|\n"
            "| only-one-cell |\n"
            f"{md_inv_mod.END_TAG}\n",
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="Malformed inventory row"):
            md_inv_mod.extract_existing_inventory(bad_row)


class TestSmokeTestNodeLoudFailure4615:
    """Issue #4615: smoke_test_node fails loudly on missing tools, infra crash, and failures."""

    def test_missing_tools_dir_and_empty_tools_dir_and_missing_project_root(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(smoke_mod, "alert_operator", lambda **kw: alerts.append(kw) or kw)

        with pytest.raises(FileNotFoundError, match="tools"):
            smoke_mod.discover_entry_points(tmp_path)

        # Missing project_root -> error_message + alert
        res_no_root = smoke_mod.integration_smoke_test(
            {"smoke_test_enabled": True, "smoke_test_results": [], "smoke_test_passed": False}  # type: ignore[typeddict-item]
        )
        assert res_no_root["smoke_test_passed"] is False
        assert "project_root" in res_no_root["error_message"]
        assert alerts

        # Empty tools/ dir -> zero entry points -> error_message + alert
        alerts.clear()
        (tmp_path / "tools").mkdir()
        res_empty = smoke_mod.integration_smoke_test(
            {
                "smoke_test_enabled": True,
                "smoke_test_results": [],
                "smoke_test_passed": False,
                "project_root": tmp_path,
            }
        )
        assert res_empty["smoke_test_passed"] is False
        assert "No smoke-test entry points" in res_empty["error_message"]
        assert alerts
        assert "ERROR:" in capsys.readouterr().err

    def test_subprocess_launch_infra_error_alerts_and_raises(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(smoke_mod, "alert_operator", lambda **kw: alerts.append(kw) or kw)
        monkeypatch.setattr(
            smoke_mod.subprocess,
            "run",
            lambda *_a, **_k: (_ for _ in ()).throw(OSError("exec format error")),
        )
        with pytest.raises(OSError, match="exec format error"):
            smoke_mod.run_smoke_test(tmp_path / "run_demo.py")
        assert "ERROR:" in capsys.readouterr().err
        assert alerts

    def test_failed_smoke_test_sets_error_message_naming_entry_point(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(smoke_mod, "alert_operator", lambda **kw: alerts.append(kw) or kw)
        tools = tmp_path / "tools"
        tools.mkdir()
        bad = tools / "run_broken.py"
        bad.write_text("raise SystemExit(2)\n", encoding="utf-8")

        res = smoke_mod.integration_smoke_test(
            {
                "smoke_test_enabled": True,
                "smoke_test_results": [],
                "smoke_test_passed": False,
                "project_root": tmp_path,
            }
        )
        assert res["smoke_test_passed"] is False
        assert "run_broken.py" in res["error_message"]
        assert "ERROR:" in capsys.readouterr().err
        assert alerts


class TestTelemetrySyncLoudFailure4631:
    """Issue #4631: telemetry/sync.py exits non-zero on disabled, no-client, crash, or partial flush."""

    def test_sync_exits_nonzero_on_no_client_flush_error_and_remaining_files(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(sync_mod, "alert_operator", lambda **kw: alerts.append(kw) or kw)

        # 1) Disabled telemetry -> exit 1
        monkeypatch.setattr(emitter_mod, "_is_enabled", lambda: False)
        with pytest.raises(SystemExit) as exc1:
            sync_mod.main()
        assert exc1.value.code == 1
        assert alerts

        # 2) Enabled but no DynamoDB client -> exit 1
        alerts.clear()
        monkeypatch.setattr(emitter_mod, "_is_enabled", lambda: True)
        monkeypatch.setattr(emitter_mod, "_get_dynamo_client", lambda: None)
        with pytest.raises(SystemExit) as exc2:
            sync_mod.main()
        assert exc2.value.code == 1
        assert alerts

        # 3) Flush raises -> exit 1
        alerts.clear()
        monkeypatch.setattr(emitter_mod, "_get_dynamo_client", lambda: object())
        monkeypatch.setattr(sync_mod, "flush", lambda: (_ for _ in ()).throw(OSError("disk error")))
        with pytest.raises(SystemExit) as exc3:
            sync_mod.main()
        assert exc3.value.code == 1
        assert alerts

        # 4) Flush leaves remaining buffer files -> exit 1
        alerts.clear()
        buf_dir = tmp_path / "buf"
        buf_dir.mkdir()
        (buf_dir / "pending.jsonl").write_text('{"x": 1}\n', encoding="utf-8")
        monkeypatch.setattr(emitter_mod, "_BUFFER_DIR", buf_dir)
        monkeypatch.setattr(sync_mod, "flush", lambda: 0)
        with pytest.raises(SystemExit) as exc4:
            sync_mod.main()
        assert exc4.value.code == 1
        assert alerts
        assert "ERROR:" in capsys.readouterr().err

        # 5) Clean empty buffer -> exits cleanly and prints status
        (buf_dir / "pending.jsonl").unlink()
        sync_mod.main()
        assert "No buffered events to sync." in capsys.readouterr().out


class TestGitHubMetricsClientLoudFailure4632:
    """Issue #4632: github_metrics_client reraises original error on retry exhaustion and raises on rate-limit error."""

    @patch("assemblyzero.utils.github_metrics_client.Github")
    def test_retry_exhaustion_logs_error_and_reraises_original_exception(
        self, mock_github_cls: MagicMock, monkeypatch, caplog, capsys
    ) -> None:
        mock_repo = MagicMock()
        mock_repo.get_issues.side_effect = GithubException(502, {"message": "bad gateway"}, {})
        mock_gh = MagicMock()
        mock_gh.get_repo.return_value = mock_repo
        mock_github_cls.return_value = mock_gh

        client = gh_client_mod.GitHubMetricsClient(token="ghp_test")
        # Speed up tenacity sleep in test
        monkeypatch.setattr(client.fetch_issues.retry, "sleep", lambda _s: None)

        with (
            caplog.at_level(logging.ERROR, logger="assemblyzero.utils.github_metrics_client"),
            pytest.raises(GithubException),
        ):
            client.fetch_issues("owner/demo", "2026-01-01T00:00:00Z")

        assert mock_repo.get_issues.call_count == 3
        assert "ERROR:" in capsys.readouterr().err
        assert any("exhausted 3 attempts" in rec.message for rec in caplog.records)

    @patch("assemblyzero.utils.github_metrics_client.Github")
    def test_rate_limit_failure_alerts_and_raises(
        self, mock_github_cls: MagicMock, monkeypatch, capsys
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(gh_client_mod, "alert_operator", lambda **kw: alerts.append(kw) or kw)
        mock_gh = MagicMock()
        mock_gh.get_rate_limit.side_effect = GithubException(503, {"message": "unavailable"}, {})
        mock_github_cls.return_value = mock_gh

        client = gh_client_mod.GitHubMetricsClient(token="ghp_test")
        with pytest.raises(GithubException):
            client.get_rate_limit_remaining()
        assert "ERROR:" in capsys.readouterr().err
        assert alerts


class TestMetricsAggregatorLoudFailure4634:
    """Issue #4634: MetricsAggregator raises and alerts instead of fabricating zeroes or approvals."""

    def _agg(self, client: MagicMock) -> agg_mod.MetricsAggregator:
        return agg_mod.MetricsAggregator(
            client,
            {
                "repos": [],
                "lookback_days": 30,
                "output_dir": "docs/metrics",
                "cache_ttl_seconds": 300,
                "github_token_env": "GITHUB_TOKEN",
            },
        )

    def test_collect_repo_metrics_sub_collection_failures_alert_and_raise(
        self, monkeypatch, capsys
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(agg_mod, "alert_operator", lambda **kw: alerts.append(kw) or kw)
        repo_cfg = {"owner": "o", "name": "r", "full_name": "o/r", "enabled": True}

        # 1) Issue metrics fail
        agg = self._agg(MagicMock())
        monkeypatch.setattr(agg, "collect_issue_metrics", lambda *_a: (_ for _ in ()).throw(RuntimeError("issues boom")))
        with pytest.raises(RuntimeError, match="issues boom"):
            agg.collect_repo_metrics(repo_cfg)
        assert len(alerts) == 1

        # 2) Workflow metrics fail
        alerts.clear()
        monkeypatch.setattr(agg, "collect_issue_metrics", lambda *_a: {"repo": "o/r"})
        monkeypatch.setattr(agg, "collect_workflow_metrics", lambda *_a: (_ for _ in ()).throw(RuntimeError("wf boom")))
        with pytest.raises(RuntimeError, match="wf boom"):
            agg.collect_repo_metrics(repo_cfg)
        assert len(alerts) == 1

        # 3) Gemini metrics fail
        alerts.clear()
        monkeypatch.setattr(agg, "collect_workflow_metrics", lambda *_a: {"repo": "o/r"})
        monkeypatch.setattr(agg, "collect_gemini_metrics", lambda *_a: (_ for _ in ()).throw(RuntimeError("gem boom")))
        with pytest.raises(RuntimeError, match="gem boom"):
            agg.collect_repo_metrics(repo_cfg)
        assert len(alerts) == 1
        assert "ERROR:" in capsys.readouterr().err

    def test_bad_issue_timestamp_label_fetch_failure_and_ambiguous_verdict_raise(
        self, monkeypatch, capsys
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(agg_mod, "alert_operator", lambda **kw: alerts.append(kw) or kw)

        # Bad timestamp raises naming issue number
        client = MagicMock()
        client.fetch_issues.return_value = [
            {
                "number": 77,
                "state": "closed",
                "created_at": "not-a-timestamp",
                "closed_at": "2026-02-01T00:00:00Z",
                "labels": [],
            }
        ]
        agg = self._agg(client)
        with pytest.raises(ValueError, match="#77"):
            agg.collect_issue_metrics("o/r", "2026-01-01", "2026-02-01")

        # Label fetch failure in collect_workflow_metrics alerts & raises
        client2 = MagicMock()
        client2.fetch_repo_contents.return_value = []
        client2.fetch_issues.side_effect = RuntimeError("gh api down")
        agg2 = self._agg(client2)
        with pytest.raises(RuntimeError, match="gh api down"):
            agg2.collect_workflow_metrics("o/r")
        assert alerts

        # Ambiguous verdict filename raises instead of counting as approval
        client3 = MagicMock()
        client3.fetch_repo_contents.side_effect = [
            [{"type": "dir", "path": "docs/reports/1"}],
            [{"type": "file", "name": "gemini-verdict-1.md", "path": "docs/reports/1/gemini-verdict-1.md"}],
        ]
        agg3 = self._agg(client3)
        with pytest.raises(ValueError, match="neither approve nor block"):
            agg3.collect_gemini_metrics("o/r")
        assert "ERROR:" in capsys.readouterr().err
