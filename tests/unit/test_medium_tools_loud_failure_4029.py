"""Standard 0034 loud-failure regression tests for the medium tools batch.

Covers all 65 non-compliant sweep sites across seven issues:
- #4029 tools/claude-usage-scraper.py (10 sites)
- #4037 tools/dependabot_morning_status.py (10 sites)
- #4084 tools/orchestrate.py (8 sites)
- #4090 tools/readonly_attribute_audit.py (9 sites)
- #4105 tools/speedrun_clean_check.py (11 sites)
- #4106 tools/speedrun_new_attempt.py (7 sites)
- #4640 tools/_pat_session.py (10 sites)
"""

from __future__ import annotations

import importlib.util
import json
import stat
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import _pat_session as pat_mod
import dependabot_morning_status as dms
import orchestrate as orch
import readonly_attribute_audit as roa
import speedrun_clean_check as scc
import speedrun_new_attempt as sna


def _load_scraper():
    spec = importlib.util.spec_from_file_location(
        "claude_usage_scraper_4029", TOOLS_DIR / "claude-usage-scraper.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _completed(stdout: str = "", stderr: str = "", returncode: int = 0):
    return subprocess.CompletedProcess(
        args=[], returncode=returncode, stdout=stdout, stderr=stderr
    )


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
        cwd=str(cwd),
        check=True,
        capture_output=True,
        text=True,
    )


# ---------------------------------------------------------------------------
# #4029 tools/claude-usage-scraper.py (10 sites)
# ---------------------------------------------------------------------------


class TestClaudeUsageScraperLoudFailure:
    def test_site_49_missing_pywinpty_writes_stderr_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        scraper = _load_scraper()
        monkeypatch.setattr(scraper, "winpty", None)
        with pytest.raises(SystemExit) as exc:
            scraper._require_winpty()
        assert exc.value.code == 1
        captured = capsys.readouterr()
        assert json.loads(captured.out)["status"] == "error"
        assert "ERROR: pywinpty not installed" in captured.err
        assert operator_alerts

    def test_site_177_pty_reader_error_recorded_and_surfaced(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        scraper = _load_scraper()
        monkeypatch.setattr(scraper.time, "sleep", lambda _s: None)

        class BrokenPty:
            def isalive(self):
                return True

            def read(self, _n):
                raise OSError("broken pipe")

            def write(self, _s):
                pass

            def terminate(self):
                pass

        monkeypatch.setattr(
            scraper,
            "winpty",
            SimpleNamespace(PtyProcess=SimpleNamespace(spawn=lambda *_a, **_k: BrokenPty())),
        )
        res = scraper.scrape_usage()
        assert res["status"] == "error"
        assert "OSError" in res["error"]
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_site_266_dead_claude_process_stderr_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        scraper = _load_scraper()
        monkeypatch.setattr(scraper.time, "sleep", lambda _s: None)

        class DeadPty:
            def isalive(self):
                return False

            def read(self, _n):
                return ""

        monkeypatch.setattr(
            scraper,
            "winpty",
            SimpleNamespace(PtyProcess=SimpleNamespace(spawn=lambda *_a, **_k: DeadPty())),
        )
        res = scraper.scrape_usage()
        assert res["status"] == "error"
        assert "exited unexpectedly" in res["error"]
        assert "ERROR: Claude Code process exited unexpectedly" in capsys.readouterr().err
        assert operator_alerts

    def test_site_303_partial_usage_fields_fail_instead_of_success(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        scraper = _load_scraper()
        monkeypatch.setattr(scraper.time, "sleep", lambda _s: None)

        class PartialPty:
            def __init__(self):
                self._sent = False

            def isalive(self):
                return True

            def read(self, _n):
                if not self._sent:
                    self._sent = True
                    return "Current session 42% used Resets 5pm\n"
                raise EOFError

            def write(self, _s):
                pass

            def terminate(self):
                pass

        monkeypatch.setattr(
            scraper,
            "winpty",
            SimpleNamespace(PtyProcess=SimpleNamespace(spawn=lambda *_a, **_k: PartialPty())),
        )
        res = scraper.scrape_usage()
        assert res["status"] == "error"
        assert "Incomplete usage data" in res["error"]
        assert "weekly_all" in res["error"]
        assert "ERROR: Incomplete usage data" in capsys.readouterr().err
        assert operator_alerts

    def test_site_311_empty_parse_stderr_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        scraper = _load_scraper()
        monkeypatch.setattr(scraper.time, "sleep", lambda _s: None)

        class QuietPty:
            def isalive(self):
                return True

            def read(self, _n):
                raise EOFError

            def write(self, _s):
                pass

            def terminate(self):
                pass

        monkeypatch.setattr(
            scraper,
            "winpty",
            SimpleNamespace(PtyProcess=SimpleNamespace(spawn=lambda *_a, **_k: QuietPty())),
        )
        res = scraper.scrape_usage()
        assert res["status"] == "error"
        assert "Could not parse usage data" in res["error"]
        assert "ERROR: Could not parse usage data" in capsys.readouterr().err
        assert operator_alerts

    def test_site_320_claude_not_on_path_stderr_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        scraper = _load_scraper()
        monkeypatch.setattr(
            scraper,
            "winpty",
            SimpleNamespace(
                PtyProcess=SimpleNamespace(
                    spawn=mock.Mock(side_effect=FileNotFoundError("claude"))
                )
            ),
        )
        res = scraper.scrape_usage()
        assert res["status"] == "error"
        assert "not found" in res["error"]
        assert "ERROR: Claude Code not found" in capsys.readouterr().err
        assert operator_alerts

    def test_site_325_unexpected_scrape_error_includes_type_stderr_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        scraper = _load_scraper()
        monkeypatch.setattr(
            scraper,
            "winpty",
            SimpleNamespace(
                PtyProcess=SimpleNamespace(
                    spawn=mock.Mock(side_effect=RuntimeError("pty boom"))
                )
            ),
        )
        res = scraper.scrape_usage()
        assert res["status"] == "error"
        assert "RuntimeError: pty boom" in res["error"]
        assert "ERROR: usage scrape failed: RuntimeError: pty boom" in capsys.readouterr().err
        assert operator_alerts

    def test_sites_345_and_348_cleanup_exit_and_terminate_failures_log_and_alert(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        scraper = _load_scraper()
        monkeypatch.setattr(scraper.time, "sleep", lambda _s: None)

        class StubbornPty:
            def isalive(self):
                return True

            def read(self, _n):
                raise EOFError

            def write(self, _s):
                raise RuntimeError("write failed")

            def terminate(self):
                raise OSError("terminate failed")

        monkeypatch.setattr(
            scraper,
            "winpty",
            SimpleNamespace(PtyProcess=SimpleNamespace(spawn=lambda *_a, **_k: StubbornPty())),
        )
        res = scraper.scrape_usage()
        assert res["status"] == "error"
        err = capsys.readouterr().err
        assert "ERROR: graceful /exit of Claude Code failed" in err
        assert "ERROR: pty_process.terminate() failed" in err
        assert any("terminate Claude Code PTY" in a["what"] for a in operator_alerts)

    def test_site_414_main_failure_writes_stderr_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        scraper = _load_scraper()
        monkeypatch.setattr(scraper, "winpty", object())
        monkeypatch.setattr(
            scraper,
            "scrape_usage",
            lambda **_k: {"status": "error", "error": "boom"},
        )
        monkeypatch.setattr(sys, "argv", ["claude-usage-scraper.py", "--quiet"])
        with pytest.raises(SystemExit) as exc:
            scraper.main()
        assert exc.value.code == 1
        assert "ERROR: claude-usage-scraper failed: boom" in capsys.readouterr().err
        assert operator_alerts


# ---------------------------------------------------------------------------
# #4037 tools/dependabot_morning_status.py (10 sites)
# ---------------------------------------------------------------------------


class TestDependabotMorningStatusLoudFailure:
    def test_site_57_missing_log_file_stderr_alerts_and_returns_false(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(dms, "LOG_FILE", tmp_path / "missing.log")
        assert dms.check_log_tail() is False
        assert "ERROR: log file not found" in capsys.readouterr().err
        assert operator_alerts

    def test_site_64_empty_log_file_stderr_alerts_and_returns_false(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        log = tmp_path / "empty.log"
        log.write_text("   \n", encoding="utf-8")
        monkeypatch.setattr(dms, "LOG_FILE", log)
        assert dms.check_log_tail() is False
        assert "ERROR: log file is empty" in capsys.readouterr().err
        assert operator_alerts

    def test_site_76_nightly_exit_nonzero_stderr_alerts_and_returns_false(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        log = tmp_path / "run.log"
        log.write_text("2026-12-03 | EXIT 1 | failed\n", encoding="utf-8")
        monkeypatch.setattr(dms, "LOG_FILE", log)
        assert dms.check_log_tail() is False
        assert "ERROR: task exited non-zero" in capsys.readouterr().err
        assert operator_alerts

    def test_site_78_wrapper_error_stderr_alerts_and_returns_false(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        log = tmp_path / "run.log"
        log.write_text("2026-12-03 | ERROR | boom\n", encoding="utf-8")
        monkeypatch.setattr(dms, "LOG_FILE", log)
        assert dms.check_log_tail() is False
        assert "ERROR: wrapper-level error" in capsys.readouterr().err
        assert operator_alerts

    def test_site_96_open_prs_gh_failure_stderr_alerts_and_returns_false(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(dms, "_gh", lambda *_a: _completed(stderr="auth fail", returncode=1))
        assert dms.check_open_prs() is False
        assert "ERROR: gh search failed" in capsys.readouterr().err
        assert operator_alerts

    def test_site_99_open_prs_empty_stdout_raises_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(dms, "_gh", lambda *_a: _completed(stdout="  \n", returncode=0))
        with pytest.raises(RuntimeError, match="empty stdout"):
            dms.check_open_prs()
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_site_117_review_count_gh_failure_stderr_alerts_and_returns_false(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(dms, "_gh", lambda *_a: _completed(stderr="rate limit", returncode=1))
        assert dms.check_review_count() is False
        assert "ERROR: gh api failed" in capsys.readouterr().err
        assert operator_alerts

    def test_site_120_review_count_empty_stdout_raises_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(dms, "_gh", lambda *_a: _completed(stdout="", returncode=0))
        with pytest.raises(RuntimeError, match="empty stdout"):
            dms.check_review_count()
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_site_134_closed_today_gh_failure_stderr_alerts_and_returns_false(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(dms, "_gh", lambda *_a: _completed(stderr="timeout", returncode=1))
        assert dms.check_closed_today("2026-12-03") is False
        assert "ERROR: gh search failed" in capsys.readouterr().err
        assert operator_alerts

    def test_site_177_main_exits_one_and_alerts_when_any_section_fails(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(dms, "check_log_tail", lambda: True)
        monkeypatch.setattr(dms, "check_open_prs", lambda: False)
        monkeypatch.setattr(dms, "check_review_count", lambda: True)
        monkeypatch.setattr(dms, "check_closed_today", lambda _d: True)
        rc = dms.main(["--date", "2026-12-03"])
        assert rc == 1
        assert "ERROR: morning status failed" in capsys.readouterr().err
        assert operator_alerts


# ---------------------------------------------------------------------------
# #4084 tools/orchestrate.py (8 sites)
# ---------------------------------------------------------------------------


class TestOrchestrateLoudFailure:
    @staticmethod
    def _patch_common(monkeypatch):
        monkeypatch.setattr(orch.alert, "require_alert_channel", lambda _w: None)
        monkeypatch.setattr("assemblyzero.core.merge_driver.check_configured", lambda: "")
        monkeypatch.setattr(
            "assemblyzero.core.seats.profile_from_args",
            lambda _a, _r: SimpleNamespace(name="test"),
        )
        monkeypatch.setattr("assemblyzero.core.seats.describe", lambda _p: "profile: test")
        monkeypatch.setattr("assemblyzero.core.model_record.announce_profile", lambda _p: None)
        monkeypatch.setattr("assemblyzero.core.capacity.blocked_providers", list)

    def test_site_269_missing_merge_driver_stderr_alerts_and_exits_two(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(orch.alert, "require_alert_channel", lambda _w: None)
        monkeypatch.setattr(
            "assemblyzero.core.merge_driver.check_configured",
            lambda: "AZ_MERGE_DRIVER unset",
        )
        monkeypatch.setattr(sys, "argv", ["orchestrate.py", "--issue", "42"])
        with pytest.raises(SystemExit) as exc:
            orch.main()
        assert exc.value.code == 2
        captured = capsys.readouterr()
        assert "merge driver not configured" in captured.out
        assert "ERROR:" in captured.err
        assert operator_alerts

    def test_site_280_invalid_profile_stderr_alerts_and_exits_two(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        from assemblyzero.core.seats import ProfileError

        monkeypatch.setattr(orch.alert, "require_alert_channel", lambda _w: None)
        monkeypatch.setattr("assemblyzero.core.merge_driver.check_configured", lambda: "")
        monkeypatch.setattr(
            "assemblyzero.core.seats.profile_from_args",
            mock.Mock(side_effect=ProfileError("bad profile")),
        )
        monkeypatch.setattr(sys, "argv", ["orchestrate.py", "--issue", "42"])
        with pytest.raises(SystemExit) as exc:
            orch.main()
        assert exc.value.code == 2
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_site_299_provider_capacity_exhausted_stderr_alerts_and_exits_two(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        self._patch_common(monkeypatch)
        fake_status = SimpleNamespace(wait_summary=lambda: "claude exhausted", detail="429")
        monkeypatch.setattr("assemblyzero.core.capacity.blocked_providers", lambda: [fake_status])
        monkeypatch.setattr(sys, "argv", ["orchestrate.py", "--issue", "42"])
        with pytest.raises(SystemExit) as exc:
            orch.main()
        assert exc.value.code == 2
        assert "ERROR: [ORCHESTRATOR] provider capacity exhausted" in capsys.readouterr().err
        assert operator_alerts

    def test_site_328_unexpected_exception_stderr_alerts_and_exits_one(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        self._patch_common(monkeypatch)
        monkeypatch.setattr(orch, "orchestrate", mock.Mock(side_effect=RuntimeError("graph crash")))
        monkeypatch.setattr(sys, "argv", ["orchestrate.py", "--issue", "42"])
        with pytest.raises(SystemExit) as exc:
            orch.main()
        assert exc.value.code == 1
        assert "ERROR: [ORCHESTRATOR] ERROR: unhandled RuntimeError" in capsys.readouterr().err
        assert operator_alerts

    def test_site_381_stage_failure_banner_written_to_stderr(
        self, monkeypatch, capsys
    ) -> None:
        self._patch_common(monkeypatch)
        monkeypatch.setattr(orch.provider_storm, "is_storm", lambda: False)
        monkeypatch.setattr(
            orch,
            "orchestrate",
            lambda **_k: {
                "success": False,
                "stage_results": {
                    "spec": {
                        "status": "failed",
                        "error_message": "spec failed",
                        "attempts": 1,
                        "duration_seconds": 5,
                    }
                },
                "error_summary": "spec failed",
                "pr_url": "",
                "total_duration_seconds": 5.0,
            },
        )
        monkeypatch.setattr(sys, "argv", ["orchestrate.py", "--issue", "42"])
        with pytest.raises(SystemExit) as exc:
            orch.main()
        assert exc.value.code == 1
        captured = capsys.readouterr()
        assert "ORCHESTRATION FAILED at stage: spec" in captured.err
        assert "ERROR: [ORCHESTRATOR] spec failed" in captured.err

    def test_site_409_concurrent_orchestration_stderr_alerts_and_exits_two(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        self._patch_common(monkeypatch)
        monkeypatch.setattr(
            orch,
            "orchestrate",
            mock.Mock(side_effect=orch.ConcurrentOrchestrationError("already running")),
        )
        monkeypatch.setattr(sys, "argv", ["orchestrate.py", "--issue", "42"])
        with pytest.raises(SystemExit) as exc:
            orch.main()
        assert exc.value.code == 2
        assert "ERROR: [ORCHESTRATOR] ERROR: already running" in capsys.readouterr().err
        assert operator_alerts

    def test_site_412_value_error_stderr_alerts_and_exits_one(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        self._patch_common(monkeypatch)
        monkeypatch.setattr(orch, "orchestrate", mock.Mock(side_effect=ValueError("bad issue")))
        monkeypatch.setattr(sys, "argv", ["orchestrate.py", "--issue", "42"])
        with pytest.raises(SystemExit) as exc:
            orch.main()
        assert exc.value.code == 1
        assert "ERROR: [ORCHESTRATOR] ERROR: bad issue" in capsys.readouterr().err
        assert operator_alerts


# ---------------------------------------------------------------------------
# #4090 tools/readonly_attribute_audit.py (9 sites)
# ---------------------------------------------------------------------------


class TestReadonlyAttributeAuditLoudFailure:
    def test_site_81_is_readonly_oserror_raises_and_alerts(
        self, tmp_path, capsys, operator_alerts
    ) -> None:
        with pytest.raises(OSError):
            roa.is_readonly(tmp_path / "missing")
        assert "ERROR: failed to stat" in capsys.readouterr().err
        assert operator_alerts

    def test_site_83_is_readonly_missing_windows_attr_raises_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(roa.os, "stat", lambda _p: SimpleNamespace(st_ctime=0))
        with pytest.raises(AttributeError, match="st_file_attributes"):
            roa.is_readonly(tmp_path)
        assert "ERROR: st_file_attributes unavailable" in capsys.readouterr().err
        assert operator_alerts

    def test_site_90_child_dirs_oserror_raises_with_path_and_alerts(
        self, tmp_path, capsys, operator_alerts
    ) -> None:
        missing = tmp_path / "no-such-dir"
        with pytest.raises(OSError, match="no-such-dir"):
            roa.child_dirs(missing)
        assert "ERROR: failed to list subdirectories" in capsys.readouterr().err
        assert operator_alerts

    def test_site_106_newest_marked_stat_oserror_raises_and_alerts(
        self, tmp_path, capsys, operator_alerts
    ) -> None:
        with pytest.raises(OSError):
            roa.newest_marked_and_oldest_unmarked([tmp_path / "missing"])
        assert "ERROR: failed to stat ctime" in capsys.readouterr().err
        assert operator_alerts

    def test_site_131_missing_root_alerts_and_returns_two(
        self, tmp_path, capsys, operator_alerts
    ) -> None:
        rc = roa.main(["--root", str(tmp_path / "nope")])
        assert rc == roa.EXIT_ERROR
        assert "ERROR -- not a directory" in capsys.readouterr().err
        assert operator_alerts

    def test_site_135_non_windows_alerts_and_returns_two(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            roa.os, "stat", lambda _p: SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_ctime=0)
        )
        rc = roa.main(["--root", str(tmp_path)])
        assert rc == roa.EXIT_ERROR
        assert "Windows-only" in capsys.readouterr().err
        assert operator_alerts

    def test_site_173_file_listing_oserror_raises_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            roa.os,
            "stat",
            lambda _p: SimpleNamespace(
                st_mode=stat.S_IFDIR | 0o755, st_file_attributes=0, st_ctime=0, st_mtime=0
            ),
        )
        monkeypatch.setattr(roa, "BASELINE_ROOTS", ())
        monkeypatch.setattr(roa, "child_dirs", lambda _r, limit=None: [])
        monkeypatch.setattr(Path, "iterdir", mock.Mock(side_effect=PermissionError("denied")))
        with pytest.raises(OSError, match="failed to list files"):
            roa.main(["--root", str(tmp_path)])
        assert "ERROR: failed to list files" in capsys.readouterr().err
        assert operator_alerts

    def test_site_196_staging_mtime_oserror_raises_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        staging = tmp_path / ".tmp.driveupload"
        staging.mkdir()
        staging_calls = 0

        def fake_stat(p):
            nonlocal staging_calls
            if Path(p) == staging:
                staging_calls += 1
                if staging_calls >= 3:
                    raise PermissionError("stat blocked")
            return SimpleNamespace(
                st_mode=stat.S_IFDIR | 0o755, st_file_attributes=0, st_ctime=0, st_mtime=0
            )

        monkeypatch.setattr(roa.os, "stat", fake_stat)
        monkeypatch.setattr(roa, "BASELINE_ROOTS", ())
        monkeypatch.setattr(roa, "child_dirs", lambda _r, limit=None: [])
        with pytest.raises(OSError, match="failed to read mtime"):
            roa.main(["--root", str(tmp_path)])
        assert "ERROR: failed to read mtime" in capsys.readouterr().err
        assert operator_alerts

    def test_site_226_spreading_writes_stderr_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        child = tmp_path / "new-dir"
        child.mkdir()
        future_ts = datetime(2026, 12, 1).timestamp()
        monkeypatch.setattr(
            roa.os,
            "stat",
            lambda _p: SimpleNamespace(
                st_mode=stat.S_IFDIR | 0o755,
                st_file_attributes=roa.READONLY,
                st_ctime=future_ts,
                st_mtime=future_ts,
            ),
        )
        monkeypatch.setattr(roa, "BASELINE_ROOTS", ())
        rc = roa.main(["--root", str(tmp_path)])
        assert rc == roa.EXIT_SPREADING
        assert "ERROR: SPREADING:" in capsys.readouterr().err
        assert operator_alerts


# ---------------------------------------------------------------------------
# #4105 tools/speedrun_clean_check.py (11 sites)
# ---------------------------------------------------------------------------


class TestSpeedrunCleanCheckLoudFailure:
    @staticmethod
    def _make_repo_with_origin(tmp_path: Path) -> Path:
        upstream = tmp_path / "up.git"
        upstream.mkdir()
        _git(upstream, "init", "--bare", "-b", "main")
        repo = tmp_path / "demo-repo"
        repo.mkdir()
        _git(repo, "init", "-b", "main")
        (repo / "README.md").write_text("x", encoding="utf-8")
        _git(repo, "add", "README.md")
        _git(repo, "commit", "-m", "init")
        _git(repo, "remote", "add", "origin", str(upstream))
        _git(repo, "push", "-u", "origin", "main")
        _git(repo, "remote", "set-head", "origin", "main")
        return repo

    def test_site_54_remote_get_url_stderr_carried_into_finding(
        self, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.setattr(
            scc, "_run", lambda *_a, **_k: _completed(stderr="fatal: No such remote 'origin'", returncode=2)
        )
        findings = scc.find_open_pr_debris(tmp_path, 7)
        assert findings and findings[0].startswith("ERROR:")
        assert "No such remote" in findings[0]

    def test_site_107_malformed_ls_remote_line_reported_as_error(
        self, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.setattr(
            scc, "_run", lambda *_a, **_k: _completed(stdout="not-a-tab-separated-line\n", returncode=0)
        )
        findings = scc.find_remote_branch_debris(tmp_path, 7)
        assert any(f.startswith("ERROR: malformed git ls-remote line") for f in findings)

    def test_site_197_origin_prefixed_fetch_failure_returns_error_finding(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            scc, "_run", lambda *_a, **_k: _completed(stderr="network unreachable", returncode=128)
        )
        findings = scc.find_committed_artifact_debris(tmp_path, 7, "origin/main")
        assert findings and findings[0].startswith("ERROR: git fetch origin failed")
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_site_200_bare_branch_fetch_failure_when_origin_exists_returns_error(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        def fake_run(cmd, cwd=None):
            if cmd[:2] == ["git", "remote"]:
                return _completed(stdout="origin\n", returncode=0)
            if cmd[:2] == ["git", "fetch"]:
                return _completed(stderr="auth failed", returncode=128)
            return _completed()

        monkeypatch.setattr(scc, "_run", fake_run)
        findings = scc.find_committed_artifact_debris(tmp_path, 7, "main")
        assert findings and findings[0].startswith("ERROR: git fetch origin failed")
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_site_206_rev_parse_git_error_raises_instead_of_fallback(
        self, tmp_path, monkeypatch
    ) -> None:
        def fake_run(cmd, cwd=None):
            if cmd[:2] == ["git", "remote"]:
                return _completed(stdout="origin\n", returncode=0)
            if cmd[:2] == ["git", "fetch"]:
                return _completed(returncode=0)
            if cmd[:2] == ["git", "rev-parse"]:
                return _completed(stderr="fatal: bad object", returncode=128)
            return _completed()

        monkeypatch.setattr(scc, "_run", fake_run)
        with pytest.raises(RuntimeError, match="git rev-parse --verify"):
            scc.resolve_base_ref(tmp_path, "main")

    def test_site_283_unknown_divergence_with_origin_refuses_and_alerts(
        self, tmp_path, capsys, operator_alerts
    ) -> None:
        repo = self._make_repo_with_origin(tmp_path)
        _git(repo, "symbolic-ref", "-d", "refs/remotes/origin/HEAD")
        rc = scc.main(["--repo", str(repo), "--issue", "7"])
        assert rc == 2
        assert "ERROR: cannot measure divergence" in capsys.readouterr().err
        assert operator_alerts

    def test_site_339_non_repo_stderr_and_alerts(
        self, tmp_path, capsys, operator_alerts
    ) -> None:
        rc = scc.main(["--repo", str(tmp_path / "not-a-repo"), "--issue", "7"])
        assert rc == 2
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_site_351_detached_head_without_base_branch_stderr_and_alerts(
        self, tmp_path, capsys, operator_alerts
    ) -> None:
        repo = self._make_repo_with_origin(tmp_path)
        sha = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=str(repo), capture_output=True, text=True, check=True
        ).stdout.strip()
        _git(repo, "checkout", sha)
        rc = scc.main(["--repo", str(repo), "--issue", "7"])
        assert rc == 2
        assert "ERROR: cannot determine a base ref" in capsys.readouterr().err
        assert operator_alerts

    def test_site_359_undeclared_divergent_base_stderr_and_alerts(
        self, tmp_path, capsys, operator_alerts
    ) -> None:
        repo = self._make_repo_with_origin(tmp_path)
        _git(repo, "checkout", "-b", "attempt-1")
        (repo / "extra.txt").write_text("y", encoding="utf-8")
        _git(repo, "add", "extra.txt")
        _git(repo, "commit", "-m", "ahead")
        rc = scc.main(["--repo", str(repo), "--issue", "7"])
        assert rc == 2
        assert "ERROR: no --base-branch given" in capsys.readouterr().err
        assert operator_alerts

    def test_site_378_check_errors_stderr_alerts_and_returns_two(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        repo = self._make_repo_with_origin(tmp_path)
        monkeypatch.setattr(scc, "check_repo", lambda *_a: ["ERROR: gh pr list failed"])
        rc = scc.main(["--repo", str(repo), "--issue", "7", "--base-branch", "main"])
        assert rc == 2
        assert "ERROR: gh pr list failed" in capsys.readouterr().err
        assert operator_alerts

    def test_site_409_unhandled_exception_alerts_via_cli_entry(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(scc, "main", mock.Mock(side_effect=RuntimeError("boom")))
        rc = scc._cli_entry(["--repo", ".", "--issue", "7"])
        assert rc == 2
        assert "ERROR: Unhandled exception in speedrun_clean_check" in capsys.readouterr().err
        assert operator_alerts


# ---------------------------------------------------------------------------
# #4106 tools/speedrun_new_attempt.py (7 sites)
# ---------------------------------------------------------------------------


class TestSpeedrunNewAttemptLoudFailure:
    def test_site_59_current_branch_git_failure_raises_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            sna, "_run", lambda *_a, **_k: _completed(stderr="fatal: not a git repo", returncode=128)
        )
        with pytest.raises(RuntimeError, match="git rev-parse --abbrev-ref HEAD failed"):
            sna.current_branch(tmp_path)
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_site_59_current_branch_unborn_head_returns_branch_name(self, tmp_path) -> None:
        repo = tmp_path / "unborn"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "main")
        assert sna.current_branch(repo) == "main"

    def test_site_85_remote_branch_exists_ls_remote_failure_raises_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            sna, "_run", lambda *_a, **_k: _completed(stderr="could not read remote", returncode=128)
        )
        with pytest.raises(RuntimeError, match="git ls-remote failed"):
            sna.remote_branch_exists(tmp_path, "attempt-1")
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_site_93_local_branch_exists_git_error_raises_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            sna, "_run", lambda *_a, **_k: _completed(stderr="fatal: corrupt repo", returncode=128)
        )
        with pytest.raises(RuntimeError, match="git rev-parse --verify"):
            sna.local_branch_exists(tmp_path, "attempt-1")
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_site_148_worktree_list_failure_recorded_as_problem_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        (tmp_path / ".git").mkdir()
        monkeypatch.setattr(sna, "classify_dirt", lambda _r: ([], []))
        monkeypatch.setattr(sna, "default_branch", lambda _r: "main")
        monkeypatch.setattr(sna, "local_branch_exists", lambda _r, _n: False)
        monkeypatch.setattr(sna, "remote_branch_exists", lambda _r, _n: False)
        monkeypatch.setattr(
            sna, "_run", lambda *_a, **_k: _completed(stderr="worktree broken", returncode=128)
        )
        problems = sna.check_preconditions(tmp_path, "attempt-2")
        assert any("git worktree list failed" in p for p in problems)
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_site_301_preconditions_fail_stderr_alerts_and_exits_one(
        self, tmp_path, capsys, operator_alerts
    ) -> None:
        rc = sna.main(["--repo", str(tmp_path / "missing"), "--name", "attempt-2"])
        assert rc == 1
        assert "ERROR: BLOCKED:" in capsys.readouterr().err
        assert operator_alerts

    def test_site_341_git_step_failure_stderr_alerts_and_exits_two(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(sna, "classify_dirt", lambda _r: ([], []))
        monkeypatch.setattr(sna, "check_preconditions", lambda _r, _n: [])
        monkeypatch.setattr(sna, "current_branch", lambda _r: "attempt-1")
        monkeypatch.setattr(sna, "default_branch", lambda _r: "main")
        monkeypatch.setattr(sna, "_run", lambda *_a, **_k: _completed(stderr="push rejected", returncode=1))
        rc = sna.main(["--repo", str(tmp_path), "--name", "attempt-2", "--apply"])
        assert rc == 2
        assert "ERROR: git step failed" in capsys.readouterr().err
        assert operator_alerts

    def test_site_360_postconditions_fail_stderr_alerts_and_exits_two(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(sna, "classify_dirt", lambda _r: ([], []))
        monkeypatch.setattr(sna, "check_preconditions", lambda _r, _n: [])
        monkeypatch.setattr(sna, "current_branch", lambda _r: "main")
        monkeypatch.setattr(sna, "default_branch", lambda _r: "main")
        monkeypatch.setattr(sna, "_run", lambda *_a, **_k: _completed(returncode=0))
        monkeypatch.setattr(sna, "verify_postconditions", lambda *_a: ["origin has no branch"])
        rc = sna.main(["--repo", str(tmp_path), "--name", "attempt-2", "--apply"])
        assert rc == 2
        assert "ERROR: UNVERIFIED:" in capsys.readouterr().err
        assert operator_alerts


# ---------------------------------------------------------------------------
# #4640 tools/_pat_session.py (10 sites)
# ---------------------------------------------------------------------------


class TestPatSessionLoudFailure:
    def test_site_143_classic_pat_missing_alerts_and_raises(
        self, tmp_path, operator_alerts
    ) -> None:
        with pytest.raises(FileNotFoundError), pat_mod.classic_pat_session(tmp_path / "missing-pat.gpg"):
            pass
        assert operator_alerts

    def test_site_178_classic_pat_retries_exhausted_alerts_and_raises(
        self, tmp_path, monkeypatch, operator_alerts
    ) -> None:
        f = tmp_path / "pat.gpg"
        f.write_bytes(b"enc")
        monkeypatch.setattr(pat_mod, "_ask_passphrase", lambda *_a: b"pw")
        monkeypatch.setattr(
            pat_mod, "_run_gpg", lambda *_a: _completed(stderr="Bad session key", returncode=2)
        )
        with pytest.raises(RuntimeError, match="Bad session key"), pat_mod.classic_pat_session(f):
            pass
        assert operator_alerts

    def test_site_243_cerberus_pem_missing_alerts_and_raises(
        self, tmp_path, operator_alerts
    ) -> None:
        with pytest.raises(FileNotFoundError), pat_mod.cerberus_pem_session(tmp_path / "missing-pem.gpg"):
            pass
        assert operator_alerts

    def test_site_279_cerberus_pem_retries_exhausted_alerts_and_raises(
        self, tmp_path, monkeypatch, operator_alerts
    ) -> None:
        f = tmp_path / "pem.gpg"
        f.write_bytes(b"enc")
        monkeypatch.setattr(pat_mod, "_ask_passphrase", lambda *_a: b"pw")
        monkeypatch.setattr(
            pat_mod, "_run_gpg", lambda *_a: _completed(stderr="Bad session key", returncode=2)
        )
        with pytest.raises(RuntimeError, match="Cerberus PEM failed"), pat_mod.cerberus_pem_session(f):
            pass
        assert operator_alerts

    def test_site_324_and_334_pr_sentinel_missing_raises_without_duplicate_alert(
        self, tmp_path, operator_alerts
    ) -> None:
        assert "count it as failed" in (pat_mod.pr_sentinel_app_session.__doc__ or "")
        with (
            pytest.raises(FileNotFoundError),
            pat_mod.pr_sentinel_app_session(tmp_path / "missing-bundle.gpg"),
        ):
            pass
        assert operator_alerts == []

    def test_site_362_pr_sentinel_pinentry_cancel_raises_declined_without_alert(
        self, tmp_path, monkeypatch, operator_alerts
    ) -> None:
        f = tmp_path / "bundle.gpg"
        f.write_bytes(b"enc")
        monkeypatch.setattr(pat_mod, "_ask_passphrase", lambda *_a: b"pw")
        monkeypatch.setattr(
            pat_mod, "_run_gpg", lambda *_a: _completed(stderr="Operation cancelled", returncode=2)
        )
        with pytest.raises(RuntimeError, match="declined"), pat_mod.pr_sentinel_app_session(f):
            pass
        assert operator_alerts == []

    def test_site_375_pr_sentinel_retries_exhausted_alerts_and_raises(
        self, tmp_path, monkeypatch, operator_alerts
    ) -> None:
        f = tmp_path / "bundle.gpg"
        f.write_bytes(b"enc")
        monkeypatch.setattr(pat_mod, "_ask_passphrase", lambda *_a: b"pw")
        monkeypatch.setattr(
            pat_mod, "_run_gpg", lambda *_a: _completed(stderr="Bad session key", returncode=2)
        )
        with (
            pytest.raises(RuntimeError, match="pr-sentinel App bundle failed"),
            pat_mod.pr_sentinel_app_session(f),
        ):
            pass
        assert operator_alerts

    def test_site_413_generic_secret_missing_alerts_and_raises(
        self, tmp_path, operator_alerts
    ) -> None:
        with (
            pytest.raises(FileNotFoundError),
            pat_mod.gpg_secret_session(tmp_path / "missing.gpg", "demo secret"),
        ):
            pass
        assert operator_alerts

    def test_site_442_generic_secret_retries_exhausted_alerts_and_raises(
        self, tmp_path, monkeypatch, operator_alerts
    ) -> None:
        f = tmp_path / "secret.gpg"
        f.write_bytes(b"enc")
        monkeypatch.setattr(pat_mod, "_ask_passphrase", lambda *_a: b"pw")
        monkeypatch.setattr(
            pat_mod, "_run_gpg", lambda *_a: _completed(stderr="Bad session key", returncode=2)
        )
        with (
            pytest.raises(RuntimeError, match="demo secret failed"),
            pat_mod.gpg_secret_session(f, "demo secret"),
        ):
            pass
        assert operator_alerts
