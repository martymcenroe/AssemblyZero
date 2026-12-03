"""Regression tests for Standard 0034 loud failure across 9 analytics/lint tools.

Covers 34 sweep sites across:
- #4033: tools/collect-cross-project-metrics.py (6 sites)
- #4034: tools/collect_cross_project_metrics.py (4 sites)
- #4045: tools/derive_stage_nominals.py (4 sites)
- #4060: tools/harvest_reviewer_idioms.py (4 sites)
- #4075: tools/lint_per_repo_claude_md.py (5 sites)
- #4079: tools/mine_quality_patterns.py (3 sites)
- #4080: tools/mine_verdict_patterns.py (4 sites)
- #4086: tools/prompt_failure_report.py (2 sites)
- #4087: tools/prompt_revision_rank.py (2 sites)
"""

from __future__ import annotations

import importlib.util
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock, patch

import pytest

from assemblyzero.metrics.collector import CollectionError
from assemblyzero.metrics.config import ConfigError
from assemblyzero.metrics.models import RepoMetrics

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_TOOLS_DIR = _PROJECT_ROOT / "tools"


def _load_tool(module_name: str, filename: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(module_name, _TOOLS_DIR / filename)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _sample_repo_metrics(repo: str) -> RepoMetrics:
    return RepoMetrics(
        repo=repo,
        period_start="2026-01-26T00:00:00+00:00",
        period_end="2026-02-25T00:00:00+00:00",
        issues_created=1,
        issues_closed=1,
        issues_open=0,
        workflows_used={"requirements": 1},
        llds_generated=1,
        gemini_reviews=1,
        gemini_approvals=1,
        gemini_blocks=0,
        collection_timestamp="2026-02-25T14:30:00+00:00",
    )


class TestCollectCrossProjectMetricsHyphen4033:
    """#4033: tools/collect-cross-project-metrics.py (6 sites)."""

    def test_site1_config_load_error_alerts_and_exits_2(
        self, tmp_path: Path, operator_alerts: list[dict]
    ) -> None:
        mod = _load_tool("collect_metrics_hyphen_4033", "collect-cross-project-metrics.py")
        with patch.object(mod, "load_config", side_effect=ConfigError("bad config")):
            rc = mod.main(["--output-dir", str(tmp_path), "--format", "json"])
        assert rc == 2
        assert len(operator_alerts) == 1
        assert "bad config" in operator_alerts[0]["cause"]

    def test_site2_missing_token_env_aborts_and_alerts(
        self, tmp_path: Path, operator_alerts: list[dict], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mod = _load_tool("collect_metrics_hyphen_4033", "collect-cross-project-metrics.py")
        monkeypatch.delenv("MISSING_METRICS_TOKEN_4033", raising=False)
        cfg = {
            "repos": ["owner/a"],
            "cache_ttl_minutes": 60,
            "github_token_env": "MISSING_METRICS_TOKEN_4033",
        }
        with (
            patch.object(mod, "load_config", return_value=cfg),
            patch.object(mod, "collect_repo_metrics") as mock_collect,
        ):
            rc = mod.main(["--no-cache", "--output-dir", str(tmp_path), "--format", "json"])
        assert rc == 2
        mock_collect.assert_not_called()
        assert len(operator_alerts) == 1
        assert "MISSING_METRICS_TOKEN_4033" in operator_alerts[0]["cause"]

    def test_site3_single_repo_collection_error_logs_error_and_alerts(
        self,
        tmp_path: Path,
        operator_alerts: list[dict],
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        mod = _load_tool("collect_metrics_hyphen_4033", "collect-cross-project-metrics.py")
        monkeypatch.setenv("METRICS_TOKEN_4033", "tok")
        cfg = {
            "repos": ["owner/good", "owner/bad"],
            "cache_ttl_minutes": 60,
            "github_token_env": "METRICS_TOKEN_4033",
        }
        with (
            patch.object(mod, "load_config", return_value=cfg),
            patch.object(
                mod,
                "collect_repo_metrics",
                side_effect=[_sample_repo_metrics("owner/good"), CollectionError("boom")],
            ),
            caplog.at_level("ERROR"),
        ):
            rc = mod.main(["--no-cache", "--output-dir", str(tmp_path), "--format", "json"])
        assert rc == 1
        assert any("owner/bad" in rec.message for rec in caplog.records)
        assert any(a.get("repo") == "owner/bad" for a in operator_alerts)

    def test_site4_all_repos_failed_alerts_and_exits_2(
        self, tmp_path: Path, operator_alerts: list[dict], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mod = _load_tool("collect_metrics_hyphen_4033", "collect-cross-project-metrics.py")
        monkeypatch.setenv("METRICS_TOKEN_4033", "tok")
        cfg = {
            "repos": ["owner/a", "owner/b"],
            "cache_ttl_minutes": 60,
            "github_token_env": "METRICS_TOKEN_4033",
        }
        with (
            patch.object(mod, "load_config", return_value=cfg),
            patch.object(mod, "collect_repo_metrics", side_effect=CollectionError("down")),
        ):
            rc = mod.main(["--no-cache", "--output-dir", str(tmp_path), "--format", "json"])
        assert rc == 2
        assert any("all 2 repositories failed" in a["cause"] for a in operator_alerts)

    def test_site5_partial_failure_writes_no_output_and_alerts(
        self, tmp_path: Path, operator_alerts: list[dict], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mod = _load_tool("collect_metrics_hyphen_4033", "collect-cross-project-metrics.py")
        monkeypatch.setenv("METRICS_TOKEN_4033", "tok")
        cfg = {
            "repos": ["owner/ok", "owner/fail"],
            "cache_ttl_minutes": 60,
            "github_token_env": "METRICS_TOKEN_4033",
        }
        with (
            patch.object(mod, "load_config", return_value=cfg),
            patch.object(
                mod,
                "collect_repo_metrics",
                side_effect=[_sample_repo_metrics("owner/ok"), CollectionError("timeout")],
            ),
        ):
            rc = mod.main(["--no-cache", "--output-dir", str(tmp_path), "--format", "both"])
        assert rc == 1
        assert list(tmp_path.iterdir()) == []
        assert any("partial collection failure" in a["cause"] for a in operator_alerts)

    def test_site6_cli_entry_unhandled_exception_alerts_and_exits_1(
        self, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        mod = _load_tool("collect_metrics_hyphen_4033", "collect-cross-project-metrics.py")
        with patch.object(mod, "main", side_effect=RuntimeError("disk full")):
            rc = mod._cli_entry([])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "disk full" in operator_alerts[0]["cause"]


class TestCollectCrossProjectMetricsUnderscore4034:
    """#4034: tools/collect_cross_project_metrics.py (4 sites)."""

    def test_site1_config_load_error_alerts_and_exits_2(
        self, operator_alerts: list[dict]
    ) -> None:
        from tools import collect_cross_project_metrics as mod

        with patch.object(mod, "load_config", side_effect=FileNotFoundError("no cfg")):
            rc = mod.main(config_path="missing.json")
        assert rc == 2
        assert len(operator_alerts) == 1
        assert "no cfg" in operator_alerts[0]["cause"]

    def test_site2_repo_collection_error_logs_error_writes_no_partial_and_alerts(
        self, operator_alerts: list[dict], caplog: pytest.LogCaptureFixture
    ) -> None:
        from tools import collect_cross_project_metrics as mod

        cfg = {
            "repos": [
                {"owner": "a", "name": "ok", "full_name": "a/ok", "enabled": True},
                {"owner": "a", "name": "bad", "full_name": "a/bad", "enabled": True},
            ],
            "lookback_days": 30,
            "output_dir": "docs/metrics",
            "cache_ttl_seconds": 300,
            "github_token_env": "GITHUB_TOKEN",
        }
        client = MagicMock()
        client.get_rate_limit_remaining.return_value = {"remaining": 5000, "limit": 5000}
        agg = MagicMock()
        agg.collect_repo_metrics.side_effect = [{"repo": "a/ok"}, RuntimeError("api 502")]

        with (
            patch.object(mod, "load_config", return_value=cfg),
            patch.object(mod, "GitHubMetricsClient", return_value=client),
            patch.object(mod, "MetricsAggregator", return_value=agg),
            patch.object(mod, "write_metrics_output") as mock_write,
            caplog.at_level("ERROR"),
        ):
            rc = mod.main(config_path="cfg.json")
        assert rc == 1
        mock_write.assert_not_called()
        assert any("a/bad" in rec.message for rec in caplog.records)
        assert any(a.get("repo") == "a/bad" for a in operator_alerts)
        assert any("partial collection failure" in a["cause"] for a in operator_alerts)

    def test_site3_all_repos_failed_alerts_and_exits_2(
        self, operator_alerts: list[dict]
    ) -> None:
        from tools import collect_cross_project_metrics as mod

        cfg = {
            "repos": [{"owner": "a", "name": "bad", "full_name": "a/bad", "enabled": True}],
            "lookback_days": 30,
            "output_dir": "docs/metrics",
            "cache_ttl_seconds": 300,
            "github_token_env": "GITHUB_TOKEN",
        }
        client = MagicMock()
        client.get_rate_limit_remaining.return_value = {"remaining": 5000, "limit": 5000}
        agg = MagicMock()
        agg.collect_repo_metrics.side_effect = RuntimeError("rate limited")

        with (
            patch.object(mod, "load_config", return_value=cfg),
            patch.object(mod, "GitHubMetricsClient", return_value=client),
            patch.object(mod, "MetricsAggregator", return_value=agg),
        ):
            rc = mod.main(config_path="cfg.json")
        assert rc == 2
        assert any("all 1 enabled repos failed" in a["cause"] for a in operator_alerts)

    def test_site4_output_write_error_alerts_and_exits_2(
        self, operator_alerts: list[dict]
    ) -> None:
        from tools import collect_cross_project_metrics as mod

        cfg = {
            "repos": [{"owner": "a", "name": "ok", "full_name": "a/ok", "enabled": True}],
            "lookback_days": 30,
            "output_dir": "/nonexistent/metrics-dir",
            "cache_ttl_seconds": 300,
            "github_token_env": "GITHUB_TOKEN",
        }
        client = MagicMock()
        client.get_rate_limit_remaining.return_value = {"remaining": 5000, "limit": 5000}
        agg = MagicMock()
        agg.collect_repo_metrics.return_value = {"repo": "a/ok"}
        agg.aggregate.return_value = {"repos_failed": []}

        with (
            patch.object(mod, "load_config", return_value=cfg),
            patch.object(mod, "GitHubMetricsClient", return_value=client),
            patch.object(mod, "MetricsAggregator", return_value=agg),
            patch.object(mod, "write_metrics_output", side_effect=OSError("read-only fs")),
        ):
            rc = mod.main(config_path="cfg.json")
        assert rc == 2
        assert len(operator_alerts) == 1
        assert "read-only fs" in operator_alerts[0]["cause"]


class TestDeriveStageNominals4045:
    """#4045: tools/derive_stage_nominals.py (4 sites)."""

    def test_site1_unreadable_run_log_raises_naming_log_and_alerts(
        self, tmp_path: Path, operator_alerts: list[dict]
    ) -> None:
        mod = _load_tool("derive_stage_nominals_4045", "derive_stage_nominals.py")
        runs = tmp_path / "runs"
        runs.mkdir()
        bad_log = runs / "run-1.log"
        bad_log.write_text("lld passed 10.0s\n", encoding="utf-8")
        with (
            patch.object(Path, "read_text", side_effect=OSError("permission denied")),
            pytest.raises(RuntimeError, match="run-1.log"),
        ):
            mod.collect(runs)
        assert len(operator_alerts) == 1
        assert "run-1.log" in operator_alerts[0]["what"]

    def test_site2_missing_runs_dir_errors_stderr_alerts_and_exits_2(
        self, tmp_path: Path, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        mod = _load_tool("derive_stage_nominals_4045", "derive_stage_nominals.py")
        rc = mod.main(["--runs", str(tmp_path / "missing-runs")])
        assert rc == 2
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_site3_no_passed_rows_errors_stderr_alerts_and_exits_1(
        self, tmp_path: Path, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        mod = _load_tool("derive_stage_nominals_4045", "derive_stage_nominals.py")
        runs = tmp_path / "runs"
        runs.mkdir()
        rc = mod.main(["--runs", str(runs)])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_site4_cli_entry_unhandled_exception_alerts_and_exits_1(
        self, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        mod = _load_tool("derive_stage_nominals_4045", "derive_stage_nominals.py")
        with patch.object(mod, "main", side_effect=RuntimeError("unexpected crash")):
            rc = mod._cli_entry(["--runs", "x"])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "unexpected crash" in operator_alerts[0]["cause"]


class TestHarvestReviewerIdioms4060:
    """#4060: tools/harvest_reviewer_idioms.py (4 sites)."""

    def test_site1_missing_corpus_raises_and_alerts(
        self, tmp_path: Path, operator_alerts: list[dict], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mod = _load_tool("harvest_reviewer_idioms_4060", "harvest_reviewer_idioms.py")
        monkeypatch.setattr(mod, "_CORPUS", tmp_path / "missing-corpus.py")
        with pytest.raises(FileNotFoundError, match="missing-corpus.py"):
            mod._corpus_text()
        assert len(operator_alerts) == 1

    def test_site2_missing_lineage_dir_errors_alerts_and_exits_2(
        self, tmp_path: Path, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        mod = _load_tool("harvest_reviewer_idioms_4060", "harvest_reviewer_idioms.py")
        rc = mod.main(["--repo", str(tmp_path)])
        assert rc == 2
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_site3_no_readiness_verdicts_errors_alerts_and_exits_2(
        self, tmp_path: Path, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        mod = _load_tool("harvest_reviewer_idioms_4060", "harvest_reviewer_idioms.py")
        (tmp_path / "docs" / "lineage").mkdir(parents=True)
        rc = mod.main(["--repo", str(tmp_path)])
        assert rc == 2
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_site4_unreadable_verdict_raises_with_path_and_alerts(
        self, tmp_path: Path, operator_alerts: list[dict], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mod = _load_tool("harvest_reviewer_idioms_4060", "harvest_reviewer_idioms.py")
        verdict = tmp_path / "docs" / "lineage" / "1-spec" / "002-readiness-verdict.md"
        verdict.parent.mkdir(parents=True)
        verdict.write_text("use `pytest.raises()`\n", encoding="utf-8")
        corpus = tmp_path / "corpus.py"
        corpus.write_text("# corpus\n", encoding="utf-8")
        monkeypatch.setattr(mod, "_CORPUS", corpus)

        real_read_text = Path.read_text

        def _fail_on_verdict(self: Path, *args, **kwargs) -> str:
            if self == verdict:
                raise OSError("cannot read verdict")
            return real_read_text(self, *args, **kwargs)

        with (
            patch.object(Path, "read_text", _fail_on_verdict),
            pytest.raises(RuntimeError, match="002-readiness-verdict.md"),
        ):
            mod.main(["--repo", str(tmp_path)])
        assert len(operator_alerts) == 1
        assert "002-readiness-verdict.md" in operator_alerts[0]["what"]


class TestLintPerRepoClaudeMd4075:
    """#4075: tools/lint_per_repo_claude_md.py (5 sites)."""

    def test_site1_unreadable_repo_marker_config_raises_and_alerts(
        self, tmp_path: Path, operator_alerts: list[dict]
    ) -> None:
        mod = _load_tool("lint_per_repo_claude_md_4075", "lint_per_repo_claude_md.py")
        repo = tmp_path / "broken-cfg"
        repo.mkdir()
        cfg_name = "." + "unleashed" + ".json"
        (repo / cfg_name).write_text("{not valid json", encoding="utf-8")
        with pytest.raises(RuntimeError, match=cfg_name):
            mod.load_unleashed_assemblyzero(repo)
        assert len(operator_alerts) == 1
        assert "JSONDecodeError" in operator_alerts[0]["cause"]

    def test_site2_git_show_failure_raises_while_absent_returns_none(
        self, tmp_path: Path, operator_alerts: list[dict]
    ) -> None:
        mod = _load_tool("lint_per_repo_claude_md_4075", "lint_per_repo_claude_md.py")
        repo = tmp_path / "bad-git"
        repo.mkdir()
        failed = subprocess.CompletedProcess(
            args=["git"],
            returncode=128,
            stdout="",
            stderr="fatal: detected dubious ownership in repository",
        )
        with (
            patch.object(mod.subprocess, "run", return_value=failed),
            pytest.raises(RuntimeError, match="dubious ownership"),
        ):
            mod.read_claude_md_text(repo / "CLAUDE.md", repo, source="origin-main")
        assert len(operator_alerts) == 1

        absent = subprocess.CompletedProcess(
            args=["git"],
            returncode=128,
            stdout="",
            stderr="fatal: path 'CLAUDE.md' does not exist in 'origin/main'",
        )
        with patch.object(mod.subprocess, "run", return_value=absent):
            assert mod.read_claude_md_text(repo / "CLAUDE.md", repo, source="origin-main") is None

    def test_site3_missing_projects_root_alerts_and_exits_1(
        self, tmp_path: Path, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        mod = _load_tool("lint_per_repo_claude_md_4075", "lint_per_repo_claude_md.py")
        rc = mod.main(["--projects-root", str(tmp_path / "does-not-exist")])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_site4_missing_allowlist_alerts_and_exits_1(
        self, tmp_path: Path, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        mod = _load_tool("lint_per_repo_claude_md_4075", "lint_per_repo_claude_md.py")
        rc = mod.main(
            [
                "--projects-root",
                str(tmp_path),
                "--allowlist",
                str(tmp_path / "missing-allowlist.txt"),
            ]
        )
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_site5_cli_entry_unhandled_exception_alerts_and_exits_1(
        self, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        mod = _load_tool("lint_per_repo_claude_md_4075", "lint_per_repo_claude_md.py")
        with patch.object(mod, "main", side_effect=RuntimeError("boom")):
            rc = mod._cli_entry([])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "boom" in operator_alerts[0]["cause"]


class TestMineQualityPatterns4079:
    """#4079: tools/mine_quality_patterns.py (3 sites)."""

    def test_site1_schema_mismatch_caught_in_main_errors_alerts_and_exits_1(
        self, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        mod = _load_tool("mine_quality_patterns_4079", "mine_quality_patterns.py")
        with patch.object(
            mod,
            "load_telemetry_events",
            side_effect=KeyError("Schema mismatch: missing column detail"),
        ):
            rc = mod.main(["--db-path", "fake.db"])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "Schema mismatch" in operator_alerts[0]["cause"]

    def test_site2_missing_db_errors_alerts_and_exits_1(
        self, tmp_path: Path, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        mod = _load_tool("mine_quality_patterns_4079", "mine_quality_patterns.py")
        rc = mod.main(["--db-path", str(tmp_path / "missing.db")])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_site3_corrupt_db_errors_alerts_and_exits_1(
        self, tmp_path: Path, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        mod = _load_tool("mine_quality_patterns_4079", "mine_quality_patterns.py")
        corrupt = tmp_path / "corrupt.db"
        corrupt.write_bytes(b"not a sqlite database")
        with patch.object(
            mod,
            "load_telemetry_events",
            side_effect=sqlite3.DatabaseError("file is not a database"),
        ):
            rc = mod.main(["--db-path", str(corrupt)])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "file is not a database" in operator_alerts[0]["cause"]


class TestMineVerdictPatterns4080:
    """#4080: tools/mine_verdict_patterns.py (4 sites)."""

    def test_site1_unreadable_verdict_file_errors_alerts_and_exits_1(
        self, tmp_path: Path, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        from tools import mine_verdict_patterns as mod

        lineage = tmp_path / "lineage"
        vf = lineage / "10-lld" / "003-verdict.md"
        vf.parent.mkdir(parents=True)
        vf.write_bytes(b"\xff\xfe invalid utf-8")

        rc = mod.main(["--lineage-dir", str(lineage)])
        assert rc == 1
        err = capsys.readouterr().err
        assert "ERROR:" in err
        assert "003-verdict.md" in err
        assert len(operator_alerts) == 1

    def test_site2_missing_verdict_line_raises_naming_file_and_alerts(
        self, tmp_path: Path, operator_alerts: list[dict]
    ) -> None:
        from tools import mine_verdict_patterns as mod

        vf = tmp_path / "10-lld" / "003-verdict.md"
        vf.parent.mkdir(parents=True)
        vf.write_text("# Review with no decision\n\nJust notes.\n", encoding="utf-8")
        with pytest.raises(ValueError, match="003-verdict.md"):
            mod.parse_verdict_file(vf)
        assert len(operator_alerts) == 1
        assert "003-verdict.md" in operator_alerts[0]["cause"]

    def test_site3_missing_lineage_dir_errors_alerts_and_exits_1(
        self, tmp_path: Path, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        from tools import mine_verdict_patterns as mod

        rc = mod.main(["--lineage-dir", str(tmp_path / "no-lineage")])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_site4_no_verdict_files_errors_alerts_and_exits_1(
        self, tmp_path: Path, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        from tools import mine_verdict_patterns as mod

        lineage = tmp_path / "empty-lineage"
        lineage.mkdir()
        rc = mod.main(["--lineage-dir", str(lineage)])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1


class TestPromptFailureReport4086:
    """#4086: tools/prompt_failure_report.py (2 sites)."""

    def test_site1_docstring_policy_documents_nonzero_exit_on_missing_file(self) -> None:
        mod = _load_tool("prompt_failure_report_4086", "prompt_failure_report.py")
        doc = mod.__doc__ or ""
        assert "0 always" not in doc
        assert "missing" in doc.lower()

    def test_site2_missing_telemetry_file_errors_alerts_and_exits_1(
        self, tmp_path: Path, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        mod = _load_tool("prompt_failure_report_4086", "prompt_failure_report.py")
        rc = mod.main(["--repo", str(tmp_path)])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1


class TestPromptRevisionRank4087:
    """#4087: tools/prompt_revision_rank.py (2 sites)."""

    def test_site1_missing_or_unreadable_telemetry_fails_while_empty_exits_0(
        self, tmp_path: Path, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        mod = _load_tool("prompt_revision_rank_4087", "prompt_revision_rank.py")
        # Absent file fails loudly
        rc = mod.main(["--repo", str(tmp_path)])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

        # Existing empty file succeeds with exit 0
        tpath = tmp_path / "data" / "speedrun" / "telemetry" / "prompt-failures.jsonl"
        tpath.parent.mkdir(parents=True)
        tpath.write_text("", encoding="utf-8")
        assert mod.main(["--repo", str(tmp_path)]) == 0
        assert "No validation failures recorded" in capsys.readouterr().out

    def test_site2_cli_entry_unhandled_exception_alerts_and_exits_1(
        self, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        mod = _load_tool("prompt_revision_rank_4087", "prompt_revision_rank.py")
        with patch.object(mod, "main", side_effect=RuntimeError("rank boom")):
            rc = mod._cli_entry(["--repo", "x"])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "rank boom" in operator_alerts[0]["cause"]
