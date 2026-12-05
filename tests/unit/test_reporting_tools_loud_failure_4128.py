"""Standard 0034 loud-failure tests for nine reporting/utility tools (#4128 batch).

One test per ledger 0908 sweep site (34 sites total):
- #4121 tools/validate_skill.py: sites :122, :124, :146
- #4128 tools/view_audit.py: sites :40, :86, :133, :171, :240
- #4048 tools/factory_report.py: sites :88, :97, :100, :115
- #4122 tools/verdict-analyzer.py: sites :67, :88, :119
- #4032 tools/clean_transcript.py: sites :235, :347, :364
- #4036 tools/consolidate_logs.py: sites :42, :148, :153, :160, :174
- #4107 tools/speedrun_overlay.py: sites :66, :69, :122, :141
- #4110 tools/speedrun_summarize.py: sites :109, :113, :131
- #4093 tools/replay_run.py: sites :162, :232, :368, :398
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from assemblyzero.speedrun.replay import KIND_SPEC, ReplayResult

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"


def _load_tool(filename: str, mod_name: str):
    spec = importlib.util.spec_from_file_location(mod_name, TOOLS_DIR / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


validate_skill_mod = _load_tool("validate_skill.py", "tool_4128_validate_skill")
view_audit_mod = _load_tool("view_audit.py", "tool_4128_view_audit")
factory_report_mod = _load_tool("factory_report.py", "tool_4128_factory_report")
verdict_analyzer_mod = _load_tool("verdict-analyzer.py", "tool_4128_verdict_analyzer")
clean_transcript_mod = _load_tool("clean_transcript.py", "tool_4128_clean_transcript")
consolidate_logs_mod = _load_tool("consolidate_logs.py", "tool_4128_consolidate_logs")
speedrun_overlay_mod = _load_tool("speedrun_overlay.py", "tool_4128_speedrun_overlay")
speedrun_summarize_mod = _load_tool("speedrun_summarize.py", "tool_4128_speedrun_summarize")
replay_run_mod = _load_tool("replay_run.py", "tool_4128_replay_run")


# ---------------------------------------------------------------------------
# #4121: tools/validate_skill.py (3 sites)
# ---------------------------------------------------------------------------


class TestValidateSkillLoudFailure4121:
    def test_122_unreadable_file_errors_alerts_and_exits_2(
        self, tmp_path, operator_alerts, capsys,
    ):
        skill = tmp_path / "skill.md"
        skill.write_text("---\nscope: global\n---\n", encoding="utf-8")
        with patch.object(Path, "read_text", side_effect=PermissionError("denied")):
            with pytest.raises(OSError, match="skill.md"):
                validate_skill_mod.validate(skill)
            rc = validate_skill_mod.main([str(skill)])
        assert rc == 2
        assert "ERROR" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_124_non_utf8_file_errors_alerts_and_exits_2(
        self, tmp_path, operator_alerts, capsys,
    ):
        bad = tmp_path / "binary.md"
        bad.write_bytes(b"\xff\xfe\x80\x81")
        with pytest.raises(UnicodeDecodeError):
            validate_skill_mod.validate(bad)
        rc = validate_skill_mod.main([str(bad)])
        assert rc == 2
        assert "ERROR" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_146_missing_path_alerts_and_exits_2(
        self, tmp_path, operator_alerts, capsys,
    ):
        missing = tmp_path / "missing.md"
        rc = validate_skill_mod.main([str(missing)])
        assert rc == 2
        assert "not a file" in capsys.readouterr().err
        assert len(operator_alerts) == 1


# ---------------------------------------------------------------------------
# #4128: tools/view_audit.py (5 sites)
# ---------------------------------------------------------------------------


class TestViewAuditLoudFailure4128:
    def test_40_unknown_verdict_displayed_distinctly(self):
        assert view_audit_mod.format_verdict("APPROVED") == "APPROVED"
        assert view_audit_mod.format_verdict("BLOCKED") == "BLOCKED"
        assert view_audit_mod.format_verdict("UNKNOWN") == "UNKNOWN"
        assert view_audit_mod.format_verdict("") == "UNKNOWN"
        assert view_audit_mod.format_verdict("REVISE") == "UNKNOWN(REVISE)"

    def test_86_missing_log_alerts_and_exits_1(
        self, tmp_path, operator_alerts, capsys,
    ):
        missing = tmp_path / "missing.jsonl"
        rc = view_audit_mod.main(["--log-path", str(missing)])
        assert rc == 1
        assert "ERROR" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert str(missing) in operator_alerts[0]["cause"]

    def test_133_unparseable_line_watchdog_raises_naming_file_and_line(
        self, tmp_path, capsys,
    ):
        log = tmp_path / "audit.jsonl"
        log.write_text("{corrupt json\n", encoding="utf-8")
        with pytest.raises(ValueError, match="line 1"):
            view_audit_mod._read_new_lines(log, 0, False)
        err = capsys.readouterr().err
        assert "ERROR" in err
        assert str(log) in err

    def test_171_unparseable_line_polling_raises_naming_file_and_line(
        self, tmp_path, monkeypatch, capsys,
    ):
        log = tmp_path / "audit.jsonl"
        log.write_text("", encoding="utf-8")
        monkeypatch.setitem(sys.modules, "watchdog", None)
        monkeypatch.setitem(sys.modules, "watchdog.events", None)
        monkeypatch.setitem(sys.modules, "watchdog.observers", None)

        def append_corrupt(_seconds: float) -> None:
            log.write_text("{not valid json\n", encoding="utf-8")

        with (
            patch.object(view_audit_mod.time, "sleep", side_effect=append_corrupt),
            pytest.raises(ValueError, match="line 1"),
        ):
            view_audit_mod.watch_live(log, False)
        assert "ERROR" in capsys.readouterr().err

    def test_240_unhandled_exception_alerts_and_exits_1(
        self, tmp_path, operator_alerts, capsys,
    ):
        log = tmp_path / "audit.jsonl"
        log.write_text("", encoding="utf-8")
        with patch.object(
            view_audit_mod.ReviewAuditLog, "tail", side_effect=RuntimeError("boom-tail"),
        ):
            rc = view_audit_mod.main(["--log-path", str(log)])
        assert rc == 1
        assert "boom-tail" in capsys.readouterr().err
        assert len(operator_alerts) == 1


# ---------------------------------------------------------------------------
# #4048: tools/factory_report.py (4 sites)
# ---------------------------------------------------------------------------


class TestFactoryReportLoudFailure4048:
    def test_88_missing_repo_errors_alerts_and_exits_2(
        self, tmp_path, operator_alerts, capsys,
    ):
        rc = factory_report_mod.main(["--repo", str(tmp_path / "missing-repo")])
        assert rc == 2
        assert "ERROR" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_97_unparseable_since_alerts_and_exits_2(
        self, tmp_path, operator_alerts, capsys,
    ):
        with pytest.raises(SystemExit) as exc:
            factory_report_mod.main(["--repo", str(tmp_path), "--since", "last tuesday"])
        assert exc.value.code == 2
        assert len(operator_alerts) == 1
        assert "last tuesday" in operator_alerts[0]["cause"]

    def test_100_build_report_exception_alerts_and_exits_1(
        self, tmp_path, operator_alerts, capsys,
    ):
        with patch.object(factory_report_mod, "build_report", side_effect=RuntimeError("boom")):
            rc = factory_report_mod.main(["--repo", str(tmp_path)])
        assert rc == 1
        assert "boom" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_115_save_failure_errors_alerts_and_exits_1(
        self, tmp_path, operator_alerts, capsys,
    ):
        bad_save = tmp_path / "save_is_dir"
        bad_save.mkdir()
        rc = factory_report_mod.main(["--repo", str(tmp_path), "--save-path", str(bad_save)])
        assert rc == 1
        assert "ERROR" in capsys.readouterr().err
        assert len(operator_alerts) == 1


# ---------------------------------------------------------------------------
# #4122: tools/verdict-analyzer.py (3 sites)
# ---------------------------------------------------------------------------


class TestVerdictAnalyzerLoudFailure4122:
    def test_67_missing_registry_without_repos_refuses_and_alerts(
        self, tmp_path, operator_alerts, capsys,
    ):
        with patch.object(verdict_analyzer_mod, "find_registry", return_value=None):
            rc = verdict_analyzer_mod.main(["--db", str(tmp_path / "v.db"), "scan"])
        assert rc == 1
        assert "ERROR" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_88_verdict_parse_failure_alerts_and_exits_1(
        self, tmp_path, operator_alerts, capsys,
    ):
        repo = tmp_path / "sample_repo"
        repo.mkdir()
        verdict_file = repo / "verdict.md"
        verdict_file.write_text("bad verdict", encoding="utf-8")
        with (
            patch("tools.verdict_analyzer.scanner.discover_verdicts", return_value=[verdict_file]),
            patch.object(
                verdict_analyzer_mod, "parse_verdict", side_effect=ValueError("bad verdict"),
            ),
        ):
            rc = verdict_analyzer_mod.main(
                ["--db", str(tmp_path / "v.db"), "scan", "--repos", str(repo)],
            )
        assert rc == 1
        assert "ERROR" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "bad verdict" in operator_alerts[0]["cause"]

    def test_119_missing_template_alerts_and_exits_1(
        self, tmp_path, operator_alerts, capsys,
    ):
        missing_tpl = tmp_path / "missing-template.md"
        rc = verdict_analyzer_mod.main(
            ["--db", str(tmp_path / "v.db"), "recommend", str(missing_tpl)],
        )
        assert rc == 1
        assert "Template not found" in capsys.readouterr().err
        assert len(operator_alerts) == 1


# ---------------------------------------------------------------------------
# #4032: tools/clean_transcript.py (3 sites)
# ---------------------------------------------------------------------------


class TestCleanTranscriptLoudFailure4032:
    def test_235_fix_spaces_without_wordninja_raises(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "wordninja", None)
        with pytest.raises(RuntimeError, match="wordninja"):
            clean_transcript_mod.fix_merged_spaces("SomeLongMergedSentenceHere")

    def test_347_missing_input_errors_alerts_and_exits_1(
        self, tmp_path, operator_alerts, capsys,
    ):
        missing = tmp_path / "missing.txt"
        rc = clean_transcript_mod.main([str(missing)])
        assert rc == 1
        assert "ERROR" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_364_unhandled_read_error_alerts_and_exits_1(
        self, tmp_path, operator_alerts, capsys,
    ):
        bad_input = tmp_path / "dir_as_file.txt"
        bad_input.mkdir()
        rc = clean_transcript_mod.main([str(bad_input)])
        assert rc == 1
        assert "ERROR" in capsys.readouterr().err
        assert len(operator_alerts) == 1


# ---------------------------------------------------------------------------
# #4036: tools/consolidate_logs.py (5 sites)
# ---------------------------------------------------------------------------


class TestConsolidateLogsLoudFailure4036:
    def _seed_shard(self, repo: Path, body: str) -> Path:
        active = repo / "logs" / "active"
        active.mkdir(parents=True, exist_ok=True)
        shard = active / "shard_001.jsonl"
        shard.write_text(body, encoding="utf-8")
        return shard

    def test_42_malformed_shard_is_kept_aside_and_alerts(self, tmp_path, operator_alerts):
        shard = self._seed_shard(tmp_path, "{malformed json\n")
        with pytest.raises(consolidate_logs_mod._MalformedLinesKept, match="shard_001.jsonl"):
            consolidate_logs_mod.consolidate(tmp_path)
        assert not shard.exists()
        aside = shard.with_name("shard_001.jsonl.bad")
        assert aside.read_text(encoding="utf-8") == "{malformed json\n"
        assert len(operator_alerts) == 1

    def test_148_cleanup_close_fd_oserror_logs_and_alerts(
        self, tmp_path, operator_alerts, capsys,
    ):
        self._seed_shard(tmp_path, json.dumps({"timestamp": "2026-01-01T00:00:00Z"}) + "\n")
        with (
            patch.object(consolidate_logs_mod.os, "fdopen", side_effect=OSError("fdopen failed")),
            patch.object(consolidate_logs_mod.os, "close", side_effect=OSError("bad fd")),
            pytest.raises(OSError, match="fdopen failed"),
        ):
            consolidate_logs_mod.consolidate(tmp_path)
        assert "ERROR" in capsys.readouterr().err
        assert len(operator_alerts) >= 1
        assert any("bad fd" in a["cause"] for a in operator_alerts)

    def test_153_cleanup_unlink_temp_oserror_logs_and_alerts(
        self, tmp_path, operator_alerts, capsys,
    ):
        self._seed_shard(tmp_path, json.dumps({"timestamp": "2026-01-01T00:00:00Z"}) + "\n")
        with (
            patch.object(consolidate_logs_mod.os, "replace", side_effect=OSError("replace failed")),
            patch.object(consolidate_logs_mod.os, "unlink", side_effect=OSError("unlink failed")),
            pytest.raises(OSError, match="replace failed"),
        ):
            consolidate_logs_mod.consolidate(tmp_path)
        assert "ERROR" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "unlink failed" in operator_alerts[0]["cause"]

    def test_160_shard_delete_failure_logs_alerts_and_raises(
        self, tmp_path, operator_alerts, capsys,
    ):
        self._seed_shard(tmp_path, json.dumps({"timestamp": "2026-01-01T00:00:00Z"}) + "\n")
        with (
            patch.object(Path, "unlink", side_effect=PermissionError("shard locked")),
            pytest.raises(OSError, match="failed deleting merged shard"),
        ):
            consolidate_logs_mod.consolidate(tmp_path)
        assert "ERROR" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_174_main_failure_errors_alerts_and_exits_1(
        self, operator_alerts, capsys,
    ):
        with patch.object(
            consolidate_logs_mod, "detect_repo_root", side_effect=RuntimeError("not a git repo"),
        ):
            rc = consolidate_logs_mod.main()
        assert rc == 1
        assert "ERROR" in capsys.readouterr().err
        assert len(operator_alerts) == 1


# ---------------------------------------------------------------------------
# #4107: tools/speedrun_overlay.py (4 sites)
# ---------------------------------------------------------------------------


class TestSpeedrunOverlayLoudFailure4107:
    def test_66_missing_splits_raises_and_main_alerts_exit_1(
        self, tmp_path, operator_alerts, capsys,
    ):
        missing = tmp_path / "data" / "speedrun" / "5-1.json"
        with pytest.raises(FileNotFoundError):
            speedrun_overlay_mod.render(missing)
        rc = speedrun_overlay_mod.main(["--repo", str(tmp_path), "--issue", "5", "--attempt", "1"])
        assert rc == 1
        assert "ERROR" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_69_unreadable_splits_raises_and_main_alerts_exit_1(
        self, tmp_path, operator_alerts, capsys,
    ):
        splits = tmp_path / "data" / "speedrun" / "5-1.json"
        splits.parent.mkdir(parents=True)
        splits.write_text("{corrupt json", encoding="utf-8")
        with pytest.raises(ValueError, match="5-1.json"):
            speedrun_overlay_mod.render(splits)
        rc = speedrun_overlay_mod.main(["--repo", str(tmp_path), "--issue", "5", "--attempt", "1"])
        assert rc == 1
        assert "ERROR" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_122_no_attempts_errors_alerts_and_exits_1(
        self, tmp_path, operator_alerts, capsys,
    ):
        rc = speedrun_overlay_mod.main(["--repo", str(tmp_path), "--issue", "99"])
        assert rc == 1
        assert "ERROR" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_141_unhandled_exception_alerts_and_exits_1(
        self, tmp_path, operator_alerts, capsys,
    ):
        with patch.object(speedrun_overlay_mod, "render", side_effect=RuntimeError("boom-render")):
            rc = speedrun_overlay_mod.main(
                ["--repo", str(tmp_path), "--issue", "5", "--attempt", "1"],
            )
        assert rc == 1
        assert "boom-render" in capsys.readouterr().err
        assert len(operator_alerts) == 1


# ---------------------------------------------------------------------------
# #4110: tools/speedrun_summarize.py (3 sites)
# ---------------------------------------------------------------------------


class TestSpeedrunSummarizeLoudFailure4110:
    def test_109_missing_repo_errors_alerts_and_exits_1(
        self, tmp_path, operator_alerts, capsys,
    ):
        rc = speedrun_summarize_mod.main(["--repo", str(tmp_path / "no-such-repo")])
        assert rc == 1
        assert "ERROR" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_113_missing_run_log_errors_alerts_and_exits_1(
        self, tmp_path, operator_alerts, capsys,
    ):
        rc = speedrun_summarize_mod.main(["--repo", str(tmp_path)])
        assert rc == 1
        assert "run-log.jsonl" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_131_unhandled_exception_alerts_and_exits_1(
        self, tmp_path, operator_alerts, capsys,
    ):
        log = tmp_path / "data" / "speedrun" / "run-log.jsonl"
        log.parent.mkdir(parents=True)
        log.write_text("", encoding="utf-8")
        with patch.object(
            speedrun_summarize_mod.RunLogger, "read_all", side_effect=RuntimeError("corrupt log"),
        ):
            rc = speedrun_summarize_mod.main(["--repo", str(tmp_path)])
        assert rc == 1
        assert "corrupt log" in capsys.readouterr().err
        assert len(operator_alerts) == 1


# ---------------------------------------------------------------------------
# #4093: tools/replay_run.py (4 sites)
# ---------------------------------------------------------------------------


class TestReplayRunLoudFailure4093:
    def test_162_missing_final_lld_logs_error_and_alerts(
        self, tmp_path, operator_alerts, capsys,
    ):
        lld_dir = tmp_path / "lld_empty"
        lld_dir.mkdir()
        spec_dir = tmp_path / "spec_dir"
        spec_dir.mkdir()
        (spec_dir / "001-spec-draft.md").write_text("# Spec\n", encoding="utf-8")

        result = replay_run_mod.replay_spec_stage(
            tag="run-issue4-000001",
            issue=4,
            clone=tmp_path,
            base_branch="main",
            lld_dir=lld_dir,
            spec_dir=spec_dir,
            out_dir=tmp_path / "out",
            recorded_cause="spec.review_cap",
            recorded_progress=3,
            max_iterations=3,
        )
        assert "holds no final document" in result.divergence
        assert "ERROR" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_232_graph_crash_logs_error_traceback_and_alerts(
        self, tmp_path, operator_alerts, capsys,
    ):
        lld_dir = tmp_path / "lld"
        lld_dir.mkdir()
        (lld_dir / "004-final.md").write_text("# LLD\n", encoding="utf-8")
        spec_dir = tmp_path / "spec"
        spec_dir.mkdir()
        (spec_dir / "001-spec-draft.md").write_text("# Spec\n", encoding="utf-8")

        with patch(
            "assemblyzero.workflows.implementation_spec.graph.create_implementation_spec_graph",
            side_effect=RuntimeError("graph crashed"),
        ):
            result = replay_run_mod.replay_spec_stage(
                tag="run-issue4-000002",
                issue=4,
                clone=tmp_path,
                base_branch="main",
                lld_dir=lld_dir,
                spec_dir=spec_dir,
                out_dir=tmp_path / "out",
                recorded_cause="spec.review_cap",
                recorded_progress=3,
                max_iterations=3,
            )
        err = capsys.readouterr().err
        assert "graph crashed" in result.divergence
        assert "ERROR" in err
        assert "Traceback" in err
        assert len(operator_alerts) == 1

    def test_368_no_runs_matched_errors_alerts_and_exits_1(
        self, tmp_path, operator_alerts, capsys,
    ):
        with patch.object(replay_run_mod, "collect", return_value=([], [])):
            rc = replay_run_mod.main(
                ["--recording", str(tmp_path), "--clone", str(tmp_path), "--issue", "4"],
            )
        assert rc == 1
        assert "ERROR" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_398_crashed_or_all_skipped_exits_nonzero_including_markdown(
        self, tmp_path, operator_alerts, capsys,
    ):
        with patch.object(replay_run_mod, "collect", return_value=([], ["run-1: skipped"])):
            rc_md = replay_run_mod.main(
                [
                    "--recording", str(tmp_path), "--clone", str(tmp_path),
                    "--issue", "4", "--markdown",
                ],
            )
            rc_std = replay_run_mod.main(
                ["--recording", str(tmp_path), "--clone", str(tmp_path), "--issue", "4"],
            )
        assert rc_md == 1
        assert rc_std == 1
        assert len(operator_alerts) == 2

        crashed = ReplayResult(
            tag="run-2",
            stage=KIND_SPEC,
            recorded_cause="spec.review_cap",
            recorded_progress=3,
            divergence="the graph raised RuntimeError: boom",
        )
        with patch.object(replay_run_mod, "collect", return_value=([crashed], [])):
            rc_crash = replay_run_mod.main(
                [
                    "--recording", str(tmp_path), "--clone", str(tmp_path),
                    "--issue", "4", "--markdown",
                ],
            )
        assert rc_crash == 1
        assert "ERROR" in capsys.readouterr().err
