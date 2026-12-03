"""Regression tests for Standard 0034 / ADR 0236 loud-failure compliance across
assemblyzero/speedrun/* (#4616-#4626).
"""

from __future__ import annotations

import logging
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from assemblyzero.core.call_recording import RecordingSummary
from assemblyzero.speedrun import (
    answer_key,
    archive,
    box_health,
    emergency_stop,
    golden_disasters,
    healing,
    prompt_ranking,
    replay,
    roll_blockers,
    successes,
    timing,
)


@pytest.fixture(autouse=True)
def _fake_alert_transport(monkeypatch):
    monkeypatch.setattr("assemblyzero.core.alert._ses_client", lambda: MagicMock())


# ---------------------------------------------------------------------------
# #4616: assemblyzero/speedrun/answer_key.py
# ---------------------------------------------------------------------------


class TestAnswerKeyLoudFailure:
    def test_223_empty_lld_paths_recorded_as_not_run_and_alerts(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(answer_key, "alert_operator", lambda **kw: alerts.append(kw))

        (tmp_path / "docs").mkdir()
        (tmp_path / "docs" / "LLD.md").write_text(
            "# LLD without file paths\n\n## 10. Test Mapping\n\n- T1: ok\n",
            encoding="utf-8",
        )
        (tmp_path / "src.py").write_text("def ok() -> int:\n    return 1\n", encoding="utf-8")

        feature = answer_key.Feature(
            issue=1,
            title="no paths",
            sources=("src.py",),
            tests=(),
            lld="docs/LLD.md",
        )
        verdicts, _cov = answer_key.audit(tmp_path, (feature,))
        path_verdicts = [v for v in verdicts if v.gate == "impl.path_enforcement"]
        assert len(path_verdicts) == 1
        assert path_verdicts[0].not_run is True
        assert path_verdicts[0].outcome == "NOT RUN"
        assert any("path enforcement" in a["what"] for a in alerts)

    def test_298_and_303_missing_lld_and_source_alert_and_cli_exits_nonzero(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        import answer_key_audit as cli

        alerts: list[dict] = []
        monkeypatch.setattr(answer_key, "alert_operator", lambda **kw: alerts.append(kw))

        feature = answer_key.Feature(
            issue=99,
            title="missing",
            sources=("src/missing.py",),
            tests=(),
            lld="docs/missing-lld.md",
        )
        monkeypatch.setattr(answer_key, "BOOSTGAUGE_ARC", (feature,))
        monkeypatch.setattr(cli, "audit", lambda repo: answer_key.audit(repo, (feature,)))

        rc = cli.main(["--repo", str(tmp_path)])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(alerts) == 2

    def test_306_undecodable_shipped_file_alerts_and_raises(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(answer_key, "alert_operator", lambda **kw: alerts.append(kw))

        bad = tmp_path / "bad.py"
        bad.write_bytes(b"\xff\xfe\x00invalid-utf8")
        feature = answer_key.Feature(issue=2, title="bad", sources=("bad.py",), tests=())

        with pytest.raises(UnicodeDecodeError):
            answer_key.audit(tmp_path, (feature,))
        assert len(alerts) == 1


# ---------------------------------------------------------------------------
# #4617: assemblyzero/speedrun/archive.py
# ---------------------------------------------------------------------------


class TestArchiveLoudFailure:
    def test_164_local_branches_git_failure_alerts_and_raises(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(archive, "alert_operator", lambda **kw: alerts.append(kw))
        monkeypatch.setattr(
            archive,
            "_git",
            lambda *_a, **_k: subprocess.CompletedProcess(["git"], 128, "", "not a git repo"),
        )
        with pytest.raises(RuntimeError, match="rc=128.*not a git repo"):
            archive.local_branches(tmp_path)
        assert len(alerts) == 1

    def test_295_registered_worktrees_git_failure_alerts_and_raises(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(archive, "alert_operator", lambda **kw: alerts.append(kw))
        monkeypatch.setattr(
            archive,
            "_git",
            lambda *_a, **_k: subprocess.CompletedProcess(["git"], 128, "", "worktree boom"),
        )
        with pytest.raises(RuntimeError, match="rc=128.*worktree boom"):
            archive.registered_worktrees(tmp_path)
        assert len(alerts) == 1

    def test_388_and_396_clear_readonly_and_on_permission_error_re_raise(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(archive, "alert_operator", lambda **kw: alerts.append(kw))
        missing = tmp_path / "does-not-exist"
        with pytest.raises(OSError):
            archive._clear_readonly(missing)
        assert len(alerts) == 1

        orig = PermissionError("original winerror 5")
        with pytest.raises(PermissionError, match="original winerror 5"):
            archive._on_permission_error(lambda _p: None, str(missing), orig)

    def test_440_copy_writable_chmod_failure_alerts_and_raises(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(archive, "alert_operator", lambda **kw: alerts.append(kw))
        src = tmp_path / "src.txt"
        dst = tmp_path / "dst.txt"
        src.write_text("hi", encoding="utf-8")
        monkeypatch.setattr(archive.shutil, "copy2", archive.shutil.copyfile)
        monkeypatch.setattr(
            archive.os,
            "chmod",
            lambda *_a, **_kw: (_ for _ in ()).throw(OSError("chmod denied")),
        )

        with pytest.raises(OSError, match="chmod denied"):
            archive._copy_writable(str(src), str(dst))
        assert len(alerts) == 1

    def test_529_and_638_incomplete_archive_and_null_graveyard_sha_alert_once(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(archive, "alert_operator", lambda **kw: alerts.append(kw))

        repo = tmp_path / "repo"
        repo.mkdir()
        for cmd in (
            ["init", "-q", "-b", "main"],
            ["config", "user.email", "t@e.com"],
            ["config", "user.name", "T"],
        ):
            subprocess.run(["git", "-C", str(repo), *cmd], check=True, capture_output=True)
        (repo / "README.md").write_text("hi\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-qm", "init"], check=True, capture_output=True)

        res = archive.archive_run(repo, "missing-run", extra_branches=["graveyard/ghost"])
        assert res.complete is False
        assert any("graveyard/ghost" in name for name in res.missing)
        assert len(alerts) == 1

    def test_689_materialize_branches_missing_graveyard_sha_raises_and_alerts(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(archive, "alert_operator", lambda **kw: alerts.append(kw))
        index = {"branches": {"graveyard": [{"name": "graveyard/lost", "sha": None}]}}
        with pytest.raises(RuntimeError, match="graveyard/lost"):
            archive._materialize_branches(tmp_path, index)
        assert len(alerts) == 1

    def test_807_verify_archive_unreadable_index_logs_and_alerts(
        self, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(archive, "alert_operator", lambda **kw: alerts.append(kw))
        with caplog.at_level(logging.ERROR):
            res = archive.verify_archive(tmp_path / "missing")
        assert res.ok is False
        assert len(alerts) == 1
        assert any(r.levelno >= logging.ERROR for r in caplog.records)


# ---------------------------------------------------------------------------
# #4618: assemblyzero/speedrun/box_health.py
# ---------------------------------------------------------------------------


class TestBoxHealthLoudFailure:
    def test_122_corrupt_or_unreadable_baseline_alerts_and_raises(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(box_health, "alert_operator", lambda **kw: alerts.append(kw))
        path = box_health.health_file(tmp_path)
        path.write_text("{bad json", encoding="utf-8")
        with pytest.raises(ValueError, match="corrupt JSON"):
            box_health.read_samples(tmp_path)
        assert len(alerts) == 1

        path.write_text("[1, 2, 3]", encoding="utf-8")
        with pytest.raises(TypeError, match="JSON object"):
            box_health.read_samples(tmp_path)
        assert len(alerts) == 2

    def test_176_and_180_canary_oserror_and_failure_preserve_detail_and_alert(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(box_health, "alert_operator", lambda **kw: alerts.append(kw))

        monkeypatch.setattr(
            box_health.subprocess,
            "run",
            lambda *a, **k: (_ for _ in ()).throw(OSError("no pytest")),
        )
        secs, prob = box_health.run_canary(tmp_path)
        assert secs is None and "no pytest" in prob
        assert len(alerts) == 1

        monkeypatch.setattr(
            box_health.subprocess,
            "run",
            lambda cmd, **k: subprocess.CompletedProcess(cmd, 2, "out-tail", "err-tail"),
        )
        secs2, prob2 = box_health.run_canary(tmp_path)
        assert secs2 is None
        assert "exit code 2" in prob2
        assert "err-tail" in prob2

    def test_293_and_300_check_box_health_refusal_emits_stderr_and_alerts(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(box_health, "alert_operator", lambda **kw: alerts.append(kw))

        h1 = box_health.check_box_health(
            tmp_path,
            tmp_path,
            canary=lambda *_a, **_k: (1.0, ""),
            resources=lambda: ({"memory in use": 99.0}, {}),
        )
        assert h1.ok is False
        assert "ERROR:" in capsys.readouterr().err
        assert len(alerts) == 1

        h2 = box_health.check_box_health(
            tmp_path,
            tmp_path,
            canary=lambda *_a, **_k: (None, "canary died"),
            resources=lambda: ({"memory in use": 50.0}, {}),
        )
        assert h2.ok is False
        assert "ERROR:" in capsys.readouterr().err
        assert len(alerts) == 2


# ---------------------------------------------------------------------------
# #4619: assemblyzero/speedrun/emergency_stop.py
# ---------------------------------------------------------------------------


class TestEmergencyStopLoudFailure:
    def test_89_and_109_find_and_clear_kill_file_oserror_alerts_and_raises(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(emergency_stop, "alert_operator", lambda **kw: alerts.append(kw))

        with (
            patch.object(Path, "exists", side_effect=OSError("stat denied")),
            pytest.raises(OSError, match="stat denied"),
        ):
            emergency_stop.find_kill_file(tmp_path, 1)
        assert len(alerts) == 1

        kill = tmp_path / "data" / "speedrun" / "KILL-1"
        kill.parent.mkdir(parents=True)
        kill.write_text("", encoding="utf-8")
        with (
            patch.object(Path, "unlink", side_effect=OSError("unlink locked")),
            pytest.raises(OSError, match="unlink locked"),
        ):
            emergency_stop.clear_kill_files(tmp_path, 1)
        assert len(alerts) == 2

    def test_223_286_292_default_on_kill_and_fire_failures_alert_and_raise(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(emergency_stop, "alert_operator", lambda **kw: alerts.append(kw))

        watch = emergency_stop.KillWatch(tmp_path, 7)
        watch.on_kill("KILLED BY OPERATOR: pid 99 would not die (access denied)")
        assert "ERROR:" in capsys.readouterr().err
        assert len(alerts) == 1

        fake_proc = MagicMock()
        fake_proc.pid = 4242
        fake_proc.poll.return_value = None
        fake_proc.kill.side_effect = OSError("cannot kill 4242")
        watch._proc = fake_proc
        monkeypatch.setattr(emergency_stop, "tree_kill", lambda _pid: (False, "denied"))

        with pytest.raises(OSError, match="cannot kill 4242"):
            watch._fire(tmp_path / "KILL-7")
        assert "ERROR:" in capsys.readouterr().err
        assert len(alerts) == 3  # tree_kill failure + proc.kill failure


# ---------------------------------------------------------------------------
# #4620: assemblyzero/speedrun/golden_disasters.py + tools/golden_disasters.py
# ---------------------------------------------------------------------------


class TestGoldenDisastersLoudFailure:
    def test_273_and_282_tool_logs_error_and_alerts_on_errored_cases(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        import golden_disasters as gd_cli

        alerts: list[dict] = []
        monkeypatch.setattr(gd_cli.alert, "alert_operator", lambda **kw: alerts.append(kw))
        monkeypatch.setattr(gd_cli, "REPO_ROOT", tmp_path)

        rc = gd_cli.main(["--tier", golden_disasters.DETERMINISTIC])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(alerts) == 1

        orphan = golden_disasters.DisasterCase(
            slug="no-runner",
            title="orphan",
            provenance="test",
            guards="#1",
            artifacts=(),
        )
        res = golden_disasters.run_case(orphan, tmp_path)
        assert res.errored is True
        assert "no runner registered" in res.detail


# ---------------------------------------------------------------------------
# #4621: assemblyzero/speedrun/healing.py
# ---------------------------------------------------------------------------


class TestHealingLoudFailure:
    def test_151_and_168_write_failure_and_corrupt_line_alert_and_raise(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(healing, "alert_operator", lambda **kw: alerts.append(kw))

        blocker = tmp_path / "data"
        blocker.write_text("file not dir", encoding="utf-8")
        with pytest.raises(OSError):
            healing.record_heal(tmp_path, "sweep", "t", "healed")
        assert len(alerts) == 1

        repo2 = tmp_path / "repo2"
        path = healing.heals_path(repo2)
        path.parent.mkdir(parents=True)
        path.write_text('{"category":"sweep"}\n{corrupt\n', encoding="utf-8")
        with pytest.raises(ValueError, match=":2:"):
            healing.read_heals(repo2)
        assert len(alerts) == 2


# ---------------------------------------------------------------------------
# #4622: assemblyzero/speedrun/prompt_ranking.py
# ---------------------------------------------------------------------------


class TestPromptRankingLoudFailure:
    def test_62_70_80_89_unreadable_and_corrupt_inputs_alert_and_raise(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(prompt_ranking, "alert_operator", lambda **kw: alerts.append(kw))

        # Absent files return empty collections cleanly.
        assert prompt_ranking.load_telemetry(tmp_path) == []
        assert prompt_ranking.load_durations(tmp_path) == {}

        # Existing but corrupt telemetry line raises ValueError + alert.
        tpath = tmp_path / prompt_ranking.TELEMETRY_REL
        tpath.parent.mkdir(parents=True)
        tpath.write_text("{bad json\n", encoding="utf-8")
        with pytest.raises(ValueError, match=":1:"):
            prompt_ranking.load_telemetry(tmp_path)
        assert len(alerts) == 1

        # Existing but unreadable telemetry file (directory in its place) raises OSError + alert.
        tpath.unlink()
        tpath.mkdir()
        with pytest.raises(OSError):
            prompt_ranking.load_telemetry(tmp_path)
        assert len(alerts) == 2

        # Existing but unreadable runs.csv (directory in its place) raises OSError + alert.
        dpath = tmp_path / prompt_ranking.RUNS_CSV_REL
        dpath.parent.mkdir(parents=True)
        dpath.mkdir()
        with pytest.raises(OSError):
            prompt_ranking.load_durations(tmp_path)
        assert len(alerts) == 3

        # Malformed runs.csv row raises ValueError + alert.
        dpath.rmdir()
        dpath.write_text(
            "start_local,issue,outcome,run_seconds,fix_seconds_attributed,source\n"
            "2026-08-02 10:00:00,not-an-int,failed,10.0,0.0,events\n",
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match=":2:"):
            prompt_ranking.load_durations(tmp_path)
        assert len(alerts) == 4


# ---------------------------------------------------------------------------
# #4623: assemblyzero/speedrun/replay.py
# ---------------------------------------------------------------------------


class TestReplayLoudFailure:
    def test_262_ambiguous_audit_dirs_alert_and_raise(self, monkeypatch) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(replay, "alert_operator", lambda **kw: alerts.append(kw))
        dirs = [
            replay.AuditDir(replay.KIND_SPEC, datetime(2026, 9, 2, 10, 0, tzinfo=UTC), Path("a"), 5),
            replay.AuditDir(replay.KIND_SPEC, datetime(2026, 9, 2, 10, 5, tzinfo=UTC), Path("b"), 5),
        ]
        with pytest.raises(ValueError, match="cannot be told apart"):
            replay.audit_dirs_for_run(
                dirs,
                datetime(2026, 9, 2, 9, 55, tzinfo=UTC),
                datetime(2026, 9, 2, 10, 10, tzinfo=UTC),
            )
        assert len(alerts) == 1

    def test_330_missing_verdict_line_alerts_and_raises_naming_path(
        self, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(replay, "alert_operator", lambda **kw: alerts.append(kw))
        with pytest.raises(ValueError, match="003-readiness-verdict.md"):
            replay.parse_verdict_file(
                "Rationale: missing verdict\n",
                source_path=Path("003-readiness-verdict.md"),
            )
        assert len(alerts) == 1

    def test_680_and_683_partial_and_unreadable_recording_alert_and_raise(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(replay, "alert_operator", lambda **kw: alerts.append(kw))

        monkeypatch.setattr(
            replay,
            "summarize",
            lambda _d: RecordingSummary(calls=3, unreadable=1),
        )
        with pytest.raises(ValueError, match="partial"):
            replay.recording_for(tmp_path)
        assert len(alerts) == 1

        monkeypatch.setattr(
            replay,
            "summarize",
            lambda _d: RecordingSummary(calls=0, unreadable=2),
        )
        with pytest.raises(ValueError, match="wholly unreadable"):
            replay.recording_for(tmp_path)
        assert len(alerts) == 2


# ---------------------------------------------------------------------------
# #4624: assemblyzero/speedrun/roll_blockers.py
# ---------------------------------------------------------------------------


class TestRollBlockersLoudFailure:
    def test_145_154_197_uncheckable_board_emits_error_alerts_and_refuses(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(roll_blockers, "alert_operator", lambda **kw: alerts.append(kw))

        def failing_runner(args: list[str]) -> subprocess.CompletedProcess:
            if args[0] == "git":
                return subprocess.CompletedProcess(args, 1, "", "no remote")
            return subprocess.CompletedProcess(args, 1, "", "gh offline")

        scan = roll_blockers.scan_roll_blockers(
            tmp_path / "t", tmp_path / "az", runner=failing_runner
        )
        assert scan.refuses is True
        assert "ERROR:" in capsys.readouterr().err
        assert len(alerts) == 1
        report = "\n".join(roll_blockers.blocker_report_lines(scan))
        assert "ERROR: could not check" in report
        assert "WARNING:" not in report
        refusal = roll_blockers.blocker_refusal_message(scan)
        assert "BLOCKED:" in refusal

    def test_75_compliant_missing_gh_returns_rc_127(self, monkeypatch) -> None:
        monkeypatch.setattr(
            roll_blockers.subprocess,
            "run",
            lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError("no gh")),
        )
        res = roll_blockers._default_runner(["gh", "issue", "list"])
        assert res.returncode == 127


# ---------------------------------------------------------------------------
# #4625: assemblyzero/speedrun/successes.py
# ---------------------------------------------------------------------------


class TestSuccessesLoudFailure:
    def test_58_62_64_102_unreadable_corrupt_shape_and_write_failure_alert_and_raise(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(successes, "alert_operator", lambda **kw: alerts.append(kw))

        path = successes.successes_path(tmp_path)
        path.parent.mkdir(parents=True)

        # Corrupt JSON raises and is NOT overwritten by record_success.
        path.write_text("{corrupt", encoding="utf-8")
        with pytest.raises(ValueError, match="corrupt JSON"):
            successes.record_success(tmp_path, issue=4, base_branch="arc-1")
        assert path.read_text(encoding="utf-8") == "{corrupt"
        assert len(alerts) == 1

        # Wrong JSON shape raises TypeError.
        path.write_text('{"not": "a list"}', encoding="utf-8")
        with pytest.raises(TypeError, match="JSON list"):
            successes.read_successes(tmp_path)
        assert len(alerts) == 2

        # Unreadable file raises OSError.
        path.unlink()
        path.mkdir()
        with pytest.raises(OSError):
            successes.read_successes(tmp_path)
        assert len(alerts) == 3

        # Write failure alerts and raises.
        path.rmdir()
        with (
            patch.object(Path, "write_text", side_effect=OSError("disk full")),
            pytest.raises(OSError, match="disk full"),
        ):
            successes.record_success(tmp_path, issue=4, base_branch="arc-1")
        assert len(alerts) == 4


# ---------------------------------------------------------------------------
# #4626: assemblyzero/speedrun/timing.py
# ---------------------------------------------------------------------------


class TestTimingLoudFailure:
    def test_91_and_110_unreadable_heartbeat_and_events_log_alert_and_raise(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(timing, "alert_operator", lambda **kw: alerts.append(kw))

        hb_dir = tmp_path / "hb-events.log"
        hb_dir.mkdir()
        with pytest.raises(OSError):
            timing._last_timestamp(hb_dir)
        assert len(alerts) == 1

        ev_dir = tmp_path / "run-issue1-100000-events.log"
        ev_dir.mkdir()
        with pytest.raises(OSError, match="could not read events log"):
            timing.parse_events_log(ev_dir)
        assert len(alerts) == 2

    def test_141_unknown_duration_killed_run_alerts_and_is_excluded_from_day_sums(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(timing, "alert_operator", lambda **kw: alerts.append(kw))

        runs_dir = tmp_path / "data" / "speedrun" / "runs"
        runs_dir.mkdir(parents=True)
        (runs_dir / "run-issue1-100000-events.log").write_text(
            "2026-07-31 10:00:00 START issue=#1 repo=/r pid=1\n"
            "2026-07-31 11:00:00 EXIT rc=0\n",
            encoding="utf-8",
        )
        (runs_dir / "run-issue2-120000-events.log").write_text(
            "2026-07-31 12:00:00 START issue=#2 repo=/r pid=2\n",
            encoding="utf-8",
        )

        runs = timing.load_runs(tmp_path)
        assert len(alerts) == 1
        days = timing.by_day(runs)
        assert len(days) == 1
        assert days[0].run_count == 2
        assert days[0].unknown_duration_count == 1
        assert days[0].run_hours == pytest.approx(1.0)

    def test_185_az_commits_between_git_failure_alerts_and_raises(
        self, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(timing, "alert_operator", lambda **kw: alerts.append(kw))

        def failing(args: list[str]) -> subprocess.CompletedProcess:
            return subprocess.CompletedProcess(args, 128, "", "bad revision")

        with pytest.raises(RuntimeError, match="rc=128.*bad revision"):
            timing.az_commits_between(
                ".",
                datetime(2026, 7, 31, 10, 0),
                datetime(2026, 7, 31, 12, 0),
                runner=failing,
            )
        assert len(alerts) == 1
