"""Regression tests for Standard 0034 (ADR 0236) loud failures in tools/speedrun_roll.py (#4109)."""

from __future__ import annotations

import builtins
import signal
import subprocess
import sys
import threading
import types
from pathlib import Path
from unittest.mock import patch

import pytest

TOOLS = Path(__file__).resolve().parents[2] / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import speedrun_roll as sr


def _cp(cmd: list[str], rc: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(cmd, rc, stdout=stdout, stderr=stderr)


def _init_repo(tmp_path: Path, *, with_origin: bool = True, arc: str = "") -> Path:
    repo = tmp_path / "target"
    repo.mkdir()
    for args in (
        ["init", "-q", "-b", "main"],
        ["config", "user.email", "t@example.com"],
        ["config", "user.name", "T"],
    ):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True, text=True)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-qm", "base"],
        check=True, capture_output=True, text=True,
    )
    if with_origin:
        origin = tmp_path / "origin.git"
        subprocess.run(
            ["git", "init", "--bare", "-q", "-b", "main", str(origin)],
            check=True, capture_output=True, text=True,
        )
        subprocess.run(
            ["git", "-C", str(repo), "remote", "add", "origin", str(origin)],
            check=True, capture_output=True, text=True,
        )
        subprocess.run(
            ["git", "-C", str(repo), "push", "-qu", "origin", "main"],
            check=True, capture_output=True, text=True,
        )
        subprocess.run(
            ["git", "-C", str(repo), "remote", "set-head", "origin", "main"],
            check=True, capture_output=True, text=True,
        )
        if arc:
            subprocess.run(
                ["git", "-C", str(repo), "checkout", "-qb", arc],
                check=True, capture_output=True, text=True,
            )
            subprocess.run(
                ["git", "-C", str(repo), "push", "-qu", "origin", arc],
                check=True, capture_output=True, text=True,
            )
            subprocess.run(
                ["git", "-C", str(repo), "checkout", "-q", "main"],
                check=True, capture_output=True, text=True,
            )
    return repo


class TestEventLogAndHeartbeat:
    def test_event_log_failure_prefix_writes_stderr_error(self, tmp_path, capsys):
        log = sr.EventLog(tmp_path / "events.log")
        log.write("ABORT could not establish base")
        captured = capsys.readouterr()
        assert "ABORT could not establish base" in captured.out
        assert "ERROR:" in captured.err

    def test_heartbeat_write_failure_alerts_and_raises(self, tmp_path, capsys, operator_alerts):
        # Point heartbeat at a directory so opening it for append raises OSError.
        bad_path = tmp_path / "hb-dir"
        bad_path.mkdir()
        with pytest.raises(RuntimeError, match="Heartbeat write failed"), sr.Heartbeat(
            bad_path, interval=1
        ):
            # Give the daemon thread a brief beat to attempt its first write.
            import time

            for _ in range(50):
                if operator_alerts:
                    break
                time.sleep(0.02)
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts


class TestBaseAndGitSubprocessErrors:
    def test_next_attempt_name_raises_on_git_branch_failure(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(sr, "_run", lambda cmd, cwd=None: _cp(cmd, 128, "", "not a git repo"))
        with pytest.raises(RuntimeError, match="git branch failed"):
            sr.next_attempt_name(tmp_path, "hardening-run")
        assert "ERROR:" in capsys.readouterr().err

    def test_next_attempt_name_raises_on_ls_remote_failure(self, tmp_path, monkeypatch, capsys):
        def fake_run(cmd, cwd=None):
            if cmd[:2] == ["git", "branch"]:
                return _cp(cmd, 0, "main\n", "")
            return _cp(cmd, 128, "", "could not read from remote")

        monkeypatch.setattr(sr, "_run", fake_run)
        with pytest.raises(RuntimeError, match="git ls-remote failed"):
            sr.next_attempt_name(tmp_path, "hardening-run")
        assert "ERROR:" in capsys.readouterr().err

    def test_resolve_attempt_branch_raises_and_alerts_on_ls_remote_failure(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ):
        monkeypatch.setattr(sr, "attempt_prefix", lambda _r: "hardening-run")
        monkeypatch.setattr(sr, "_run", lambda cmd, cwd=None: _cp(cmd, 128, "", "network down"))
        with pytest.raises(RuntimeError, match="git ls-remote failed"):
            sr.resolve_attempt_branch(tmp_path)
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_establish_new_attempt_alerts_on_nonzero_exit(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ):
        monkeypatch.setattr(sr, "attempt_prefix", lambda _r: "hardening-run")
        monkeypatch.setattr(sr, "next_attempt_name", lambda _r, _p: "hardening-run-9")
        monkeypatch.setattr(sr.attempt, "main", lambda _argv: 1)
        log = sr.EventLog(tmp_path / "events.log")
        assert sr.establish_new_attempt(tmp_path, log) is None
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_find_checkpoint_raises_when_git_log_errors_on_existing_ref(
        self, tmp_path, monkeypatch, capsys
    ):
        def fake_run(cmd, cwd=None):
            if cmd[:2] == ["git", "rev-parse"]:
                return _cp(cmd, 0, "deadbeef\n", "")
            return _cp(cmd, 128, "", "corrupt object")

        monkeypatch.setattr(sr, "_run", fake_run)
        with pytest.raises(RuntimeError, match="git log failed on existing ref"):
            sr.find_checkpoint(tmp_path, 4)
        assert "ERROR:" in capsys.readouterr().err

    def test_settled_artifact_names_raises_on_malformed_record(
        self, tmp_path, monkeypatch, capsys
    ):
        log = sr.EventLog(tmp_path / "events.log")
        monkeypatch.setattr(sr, "settled_stages", lambda _i, _r: ["lld"])
        monkeypatch.setattr(sr, "load_settlement", lambda _i, _s, _r: "corrupt")
        with pytest.raises(TypeError, match="malformed settlement record"):
            sr.settled_artifact_names(tmp_path, 4, log)
        assert "ERROR:" in capsys.readouterr().err

        monkeypatch.setattr(sr, "load_settlement", lambda _i, _s, _r: {"stage": "lld"})
        with pytest.raises(ValueError, match="missing artifact_path"):
            sr.settled_artifact_names(tmp_path, 4, log)

    def test_ensure_base_alerts_on_clean_check_errors(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ):
        log = sr.EventLog(tmp_path / "events.log")
        monkeypatch.setattr(sr, "resolve_attempt_branch", lambda _r: "arc-1")
        monkeypatch.setattr(sr, "base_is_structurally_sound", lambda _r, _b: [])
        monkeypatch.setattr(sr.gate, "check_repo", lambda _r, _i, _b: ["ERROR: git broke"])
        assert sr.ensure_base(tmp_path, 4, log) is None
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_ensure_base_alerts_when_gh_repo_fails_on_fresh_reset(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ):
        log = sr.EventLog(tmp_path / "events.log")
        monkeypatch.setattr(sr, "resolve_attempt_branch", lambda _r: "arc-1")
        monkeypatch.setattr(sr, "base_is_structurally_sound", lambda _r, _b: [])
        monkeypatch.setattr(sr.gate, "check_repo", lambda _r, _i, _b: ["local branch: issue-4"])
        monkeypatch.setattr(sr, "find_checkpoint", lambda _r, _i: None)
        monkeypatch.setattr(
            sr.reset, "_gh_repo", lambda _r: (_ for _ in ()).throw(RuntimeError("no remote"))
        )
        assert sr.ensure_base(tmp_path, 4, log, True) is None
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts


class TestResumeAndSyncErrors:
    def test_lld_landed_on_base_raises_on_fetch_failure(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(sr, "_run", lambda cmd, cwd=None: _cp(cmd, 128, "", "offline"))
        with pytest.raises(RuntimeError, match="git fetch origin"):
            sr._lld_landed_on_base(tmp_path, 4, "arc-1")
        assert "ERROR:" in capsys.readouterr().err

    def test_open_lld_pr_exists_raises_on_gh_failure_and_bad_json(
        self, tmp_path, monkeypatch, capsys
    ):
        monkeypatch.setattr(sr, "_run", lambda cmd, cwd=None: _cp(cmd, 1, "", "gh auth failed"))
        with pytest.raises(RuntimeError, match="gh pr list failed"):
            sr._open_lld_pr_exists(tmp_path, 4)
        assert "ERROR:" in capsys.readouterr().err

        monkeypatch.setattr(sr, "_run", lambda cmd, cwd=None: _cp(cmd, 0, "{not-json", ""))
        with pytest.raises(ValueError, match="unparseable JSON"):
            sr._open_lld_pr_exists(tmp_path, 4)

    def test_sync_binding_docs_reports_fetch_failure_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ):
        log = sr.EventLog(tmp_path / "events.log")
        monkeypatch.setattr(sr.attempt, "default_branch", lambda _r: "main")
        monkeypatch.setattr(sr, "_run", lambda cmd, cwd=None: _cp(cmd, 128, "", "fetch refused"))
        problems = sr.sync_binding_docs_to_arc(tmp_path, "arc-1", log)
        assert problems and "cannot fetch origin" in problems[0]
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_sync_binding_docs_reports_rev_parse_merge_abort_and_worktree_remove_failures(
        self, tmp_path, monkeypatch, capsys
    ):
        log = sr.EventLog(tmp_path / "events.log")
        monkeypatch.setattr(sr.attempt, "default_branch", lambda _r: "main")

        def run_rev_parse_fail(cmd, cwd=None):
            if cmd[:2] == ["git", "fetch"]:
                return _cp(cmd, 0)
            if cmd[:2] == ["git", "log"]:
                return _cp(cmd, 0, "abc123 docs: ruling\n")
            if cmd[:3] == ["git", "worktree", "add"]:
                return _cp(cmd, 0)
            if cmd[:2] == ["git", "rev-parse"]:
                return _cp(cmd, 128, "", "bad ref")
            if cmd[:3] == ["git", "worktree", "remove"]:
                return _cp(cmd, 1, "", "locked worktree")
            return _cp(cmd, 0)

        monkeypatch.setattr(sr, "_run", run_rev_parse_fail)
        problems = sr.sync_binding_docs_to_arc(tmp_path, "arc-1", log)
        assert any("git rev-parse" in p for p in problems)
        assert any("could not remove sync worktree" in p for p in problems)
        assert "ERROR:" in capsys.readouterr().err

        def run_merge_abort_fail(cmd, cwd=None):
            if cmd[:2] == ["git", "fetch"]:
                return _cp(cmd, 0)
            if cmd[:2] == ["git", "log"]:
                return _cp(cmd, 0, "abc123 docs: ruling\n")
            if cmd[:3] == ["git", "worktree", "add"]:
                return _cp(cmd, 0)
            if cmd[:2] == ["git", "rev-parse"]:
                return _cp(cmd, 0, "11111111" if cmd[2] == "arc-1" else "22222222")
            if cmd[:3] == ["git", "merge", "origin/arc-1"]:
                return _cp(cmd, 1, "", "conflict")
            if cmd[:2] == ["git", "diff"]:
                return _cp(cmd, 0, "CLAUDE.md\n")
            if cmd[:3] == ["git", "merge", "--abort"]:
                return _cp(cmd, 128, "", "abort failed")
            return _cp(cmd, 0)

        monkeypatch.setattr(sr, "_run", run_merge_abort_fail)
        problems2 = sr.sync_binding_docs_to_arc(tmp_path, "arc-1", log)
        assert any("git merge --abort failed" in p for p in problems2)

    def test_profile_label_and_persisted_profile_name_raise_and_alert(
        self, tmp_path, capsys, operator_alerts
    ):
        with pytest.raises(ValueError):
            sr._profile_label(tmp_path, ["--models", "no-such-profile"])
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

        operator_alerts.clear()
        state = sr._orchestrator_state_path(tmp_path, 4)
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text("{corrupt", encoding="utf-8")
        with pytest.raises(ValueError):
            sr.persisted_profile_name(tmp_path, 4)
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_resume_plan_raises_and_alerts_on_corrupt_state_and_unresolvable_repo(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ):
        log = sr.EventLog(tmp_path / "events.log")
        state = sr._orchestrator_state_path(tmp_path, 4)
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text("{not-json", encoding="utf-8")
        with pytest.raises(ValueError):
            sr.resume_plan(tmp_path, tmp_path, 4, log)
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

        operator_alerts.clear()
        state.write_text('{"target_repo": "/some/repo"}', encoding="utf-8")
        orig_resolve = Path.resolve

        def boom_resolve(self, *a, **k):
            if str(self) == "/some/repo":
                raise OSError("broken symlink")
            return orig_resolve(self, *a, **k)

        monkeypatch.setattr(Path, "resolve", boom_resolve)
        with pytest.raises(OSError, match="broken symlink"):
            sr.resume_plan(tmp_path, tmp_path, 4, log)
        assert operator_alerts

    def test_preserved_inventory_raises_on_for_each_ref_failure(
        self, tmp_path, monkeypatch, capsys
    ):
        monkeypatch.setattr(sr, "attempt_prefix", lambda _r: "hardening-run")
        monkeypatch.setattr(sr, "_run", lambda cmd, cwd=None: _cp(cmd, 128, "", "corrupt refs"))
        with pytest.raises(RuntimeError, match="git for-each-ref failed"):
            sr._preserved_inventory(tmp_path, 4)
        assert "ERROR:" in capsys.readouterr().err


class TestVisualGateDetachStopKillAndFollow:
    def test_visual_gate_watcher_logs_persistent_corrupt_sentinel_and_scan_oserror(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ):
        round_dir = tmp_path / "data" / "visual-gate" / "4" / "round-001"
        round_dir.mkdir(parents=True)
        (round_dir / "feedback-pending.json").write_text("{bad", encoding="utf-8")
        stop = threading.Event()
        calls = {"n": 0}

        def fast_wait(_timeout):
            calls["n"] += 1
            if calls["n"] >= 3:
                stop.set()
                return True
            return False

        monkeypatch.setattr(stop, "wait", fast_wait)
        sr._watch_visual_gate_urls(tmp_path, stop, poll_seconds=0.01)
        assert "persistently unreadable" in capsys.readouterr().err

        # Now test OSError on glob scan.
        stop2 = threading.Event()
        calls2 = {"n": 0}

        def fast_wait2(_timeout):
            calls2["n"] += 1
            if calls2["n"] >= 2:
                stop2.set()
                return True
            return False

        monkeypatch.setattr(stop2, "wait", fast_wait2)
        monkeypatch.setattr(
            Path, "glob", lambda self, _p: (_ for _ in ()).throw(OSError("disk error"))
        )
        sr._watch_visual_gate_urls(tmp_path, stop2, poll_seconds=0.01)
        assert "visual-gate sentinel scan failed" in capsys.readouterr().err
        assert operator_alerts

    def test_roll_issue_alerts_when_no_usable_base(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ):
        monkeypatch.setattr(sr, "_profile_label", lambda _r, _e: "gemini")
        monkeypatch.setattr(sr, "ensure_base", lambda *_a, **_k: None)
        code = sr.roll_issue(tmp_path, 4, tmp_path / "logs", tmp_path, [])
        assert code == 91
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_current_user_raises_when_username_unset(self, monkeypatch, capsys):
        monkeypatch.delenv("USERNAME", raising=False)
        monkeypatch.delenv("USER", raising=False)
        with pytest.raises(RuntimeError, match="USERNAME/USER environment variable is unset"):
            sr.current_user()
        assert "ERROR:" in capsys.readouterr().err

    def test_launch_detached_alerts_on_non_windows_create_and_run_failures(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ):
        args = sr.build_parser().parse_args(["--repo", str(tmp_path), "--issue", "4"])
        monkeypatch.setattr(sr.sys, "platform", "linux")
        assert sr.launch_detached(args, [], tmp_path, tmp_path, tmp_path / "logs") == 91
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

        operator_alerts.clear()
        monkeypatch.setattr(sr.sys, "platform", "win32")
        monkeypatch.setenv("USERNAME", "tester")
        monkeypatch.setattr(sr, "_run", lambda cmd, cwd=None: _cp(cmd, 1, "", "create denied"))
        assert sr.launch_detached(args, [], tmp_path, tmp_path, tmp_path / "logs") == 91
        assert operator_alerts

        operator_alerts.clear()

        def create_ok_run_fail(cmd, cwd=None):
            if "/Create" in cmd:
                return _cp(cmd, 0)
            return _cp(cmd, 1, "", "start denied")

        monkeypatch.setattr(sr, "_run", create_ok_run_fail)
        assert sr.launch_detached(args, [], tmp_path, tmp_path, tmp_path / "logs") == 91
        assert operator_alerts

    def test_is_live_python_raises_and_alerts_on_tasklist_failure(
        self, monkeypatch, capsys, operator_alerts
    ):
        monkeypatch.setattr(sr, "_run", lambda cmd, cwd=None: _cp(cmd, 1, "", "WMI error"))
        with pytest.raises(RuntimeError, match="tasklist failed"):
            sr.is_live_python("4242")
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_stop_detached_alerts_and_exits_nonzero_on_taskkill_and_end_errors(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ):
        log_dir = tmp_path / "repo" / "data" / "speedrun" / "runs"
        log_dir.mkdir(parents=True)
        sr.pid_file(log_dir).write_text("4242", encoding="utf-8")
        monkeypatch.setattr(sr.sys, "platform", "win32")
        monkeypatch.setattr(sr, "is_live_python", lambda _p: True)

        def fail_kill_and_end(cmd, cwd=None):
            if cmd[0] == "taskkill":
                return _cp(cmd, 1, "", "access denied")
            if cmd[:2] == ["schtasks", "/Query"]:
                return _cp(
                    cmd,
                    0,
                    f"TaskName: \\AZ-SpeedrunRoll\nTask To Run: python --repo {tmp_path / 'repo'}\n",
                    "",
                )
            if cmd[:2] == ["schtasks", "/End"]:
                return _cp(cmd, 1, "", "RPC server unavailable")
            return _cp(cmd, 0)

        monkeypatch.setattr(sr, "_run", fail_kill_and_end)
        code = sr.stop_detached(log_dir, repo_root=tmp_path / "repo")
        assert code == 1
        err = capsys.readouterr().err
        assert "ERROR:" in err
        assert "RPC server unavailable" in err
        assert len(operator_alerts) >= 2

    def test_active_run_event_logs_raises_on_oserror(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(
            Path, "glob", lambda self, _p: (_ for _ in ()).throw(OSError("perm denied"))
        )
        with pytest.raises(OSError, match="perm denied"):
            sr._active_run_event_logs(tmp_path, 4)
        assert "ERROR:" in capsys.readouterr().err

    def test_kill_roll_alerts_and_exits_nonzero_on_tree_kill_and_stamp_errors(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ):
        log_dir = tmp_path / "runs"
        log_dir.mkdir()
        sr.pid_file(log_dir).write_text("9999", encoding="utf-8")
        monkeypatch.setattr(sr.sys, "platform", "linux")
        monkeypatch.setattr(sr, "is_live_python", lambda _p: True)
        monkeypatch.setattr(sr, "tree_kill", lambda _p: (False, "access denied"))
        assert sr.kill_roll(tmp_path, log_dir, 4) == 1
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

        # Now succeed tree_kill, fail stamping run log.
        operator_alerts.clear()
        sr.pid_file(log_dir).write_text("9999", encoding="utf-8")
        run_log = log_dir / "run-issue4-101010-events.log"
        run_log.mkdir()  # directory triggers OSError on open("a")
        monkeypatch.setattr(sr, "tree_kill", lambda _p: (True, ""))
        monkeypatch.setattr(sr, "_dispose_after_kill", lambda _r, _i: ["disposed"])
        assert sr.kill_roll(tmp_path, log_dir, 4) == 1
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_run_still_writing_raises_on_unreadable_log(self, tmp_path, monkeypatch, capsys):
        log = tmp_path / "run-issue4-101010.log"
        log.write_text("alive\n", encoding="utf-8")
        monkeypatch.setattr(
            Path, "read_text", lambda self, *a, **k: (_ for _ in ()).throw(OSError("io fail"))
        )
        with pytest.raises(OSError, match="io fail"):
            sr.run_still_writing(tmp_path)
        assert "ERROR:" in capsys.readouterr().err

    def test_viewer_helpers_log_and_alert_on_errors(
        self, monkeypatch, capsys, operator_alerts
    ):
        real_import = builtins.__import__

        def fail_atlas(name, *a, **k):
            if "atlas" in name:
                raise ImportError("atlas missing")
            return real_import(name, *a, **k)

        monkeypatch.setattr(builtins, "__import__", fail_atlas)
        assert sr._teach_map() == {}
        assert sr._quiz_bank() == {}
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 2

        operator_alerts.clear()
        fake_msvcrt = types.SimpleNamespace(
            kbhit=lambda: (_ for _ in ()).throw(RuntimeError("console broken"))
        )
        monkeypatch.setitem(sys.modules, "msvcrt", fake_msvcrt)
        sr._poll_view_keys(sr._NarrationView("terse"))
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_follow_roll_alerts_on_unknown_scheduler_none_last_result_and_missing_orientation(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ):
        runs = tmp_path / "runs"
        runs.mkdir()
        (runs / "detached-launcher.log").write_bytes(b"")

        # 1) Unqueryable scheduler 30 times
        monkeypatch.setattr(sr, "_task_status", lambda: "")
        monkeypatch.setattr(sr.time, "sleep", lambda _s: None)
        monkeypatch.setattr(sr, "_poll_view_keys", lambda _v: None)
        assert sr.follow_roll(runs) == 1
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

        # 2) Last Result None must report FAILED (exit 1), never 0
        operator_alerts.clear()
        statuses = iter(["Running", "Ready"])
        monkeypatch.setattr(sr, "_task_status", lambda: next(statuses))
        monkeypatch.setattr(sr, "_task_last_result", lambda: None)
        monkeypatch.setattr(sr, "run_still_writing", lambda _d: (False, ""))
        code = sr.follow_roll(runs)
        captured = capsys.readouterr()
        assert code == 1
        assert "FAILED" in captured.out
        assert "ERROR:" in captured.err
        assert operator_alerts

        # 3) Missing orientation file in tutorial mode logs stderr ERROR
        orig_read = Path.read_text

        def fail_orientation(self, *a, **k):
            if self.name == "0001-follow-orientation.md":
                raise OSError("missing")
            return orig_read(self, *a, **k)

        monkeypatch.setattr(Path, "read_text", fail_orientation)
        monkeypatch.setattr(sr, "_task_status", lambda: "Ready")
        sr.follow_roll(runs, wait_for_start=False, level="tutorial")
        assert "ERROR:" in capsys.readouterr().err


class TestLifecycleGatesVerdictAndMain:
    def test_install_signal_handlers_logs_error_on_oserror(self, tmp_path, monkeypatch, capsys):
        log = sr.EventLog(tmp_path / "events.log")
        monkeypatch.setattr(
            signal, "signal", lambda _s, _h: (_ for _ in ()).throw(OSError("not main thread"))
        )
        sr.install_signal_handlers(log)
        assert "ERROR:" in capsys.readouterr().err

    def test_check_assemblyzero_tree_refuses_on_fetch_and_status_failures(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ):
        az = tmp_path / "az"
        (az / ".git").mkdir(parents=True)
        monkeypatch.setattr(sr, "_run", lambda cmd, cwd=None: _cp(cmd, 128, "", "offline"))
        problems = sr.check_assemblyzero_tree(az)
        assert problems and "cannot fetch origin" in problems[0]
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

        operator_alerts.clear()

        def fetch_ok_status_fail(cmd, cwd=None):
            if cmd[:2] == ["git", "fetch"]:
                return _cp(cmd, 0)
            if cmd[:2] == ["git", "rev-list"]:
                return _cp(cmd, 0, "0\n")
            if cmd[:2] == ["git", "status"]:
                return _cp(cmd, 128, "", "index corrupt")
            return _cp(cmd, 0)

        monkeypatch.setattr(sr, "_run", fetch_ok_status_fail)
        problems2 = sr.check_assemblyzero_tree(az)
        assert any("git status failed" in p for p in problems2)
        assert operator_alerts

    def test_restore_repo_records_git_status_failure(self, tmp_path, monkeypatch, capsys):
        repo = _init_repo(tmp_path)
        log = sr.EventLog(tmp_path / "events.log")
        real_run = sr._run

        def fail_status(cmd, cwd=None):
            if cmd[:2] == ["git", "status"]:
                return _cp(cmd, 128, "", "index locked")
            return real_run(cmd, cwd=cwd)

        monkeypatch.setattr(sr, "_run", fail_status)
        failures = sr.restore_repo(repo, [], log)
        assert any("git status failed during RESTORE" in f for f in failures)
        assert "ERROR:" in capsys.readouterr().err

    def test_write_prereqs_alerts_on_empty_blocking_list(self, tmp_path, capsys, operator_alerts):
        assert sr.write_prereqs(tmp_path, [], "blocked #4") is False
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_latest_run_tag_raises_on_oserror(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(
            Path, "glob", lambda self, _p: (_ for _ in ()).throw(OSError("bad dir"))
        )
        with pytest.raises(OSError, match="bad dir"):
            sr._latest_run_tag(tmp_path, 4)
        assert "ERROR:" in capsys.readouterr().err

    def test_check_already_completed_refuses_and_alerts_on_ls_remote_failure(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ):
        monkeypatch.setattr(
            sr,
            "resolve_attempt_branch",
            lambda _r: (_ for _ in ()).throw(RuntimeError("ls-remote broke")),
        )
        assert sr.check_already_completed(tmp_path, [4], override=False) == 91
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_check_already_completed_alerts_on_no_console(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ):
        monkeypatch.setattr(sr, "resolve_attempt_branch", lambda _r: "arc-1")
        monkeypatch.setattr(
            sr, "completed_on", lambda _r, i, _a: {"issue": i, "base_branch": "arc-1", "prs": []}
        )

        class _ClosedStream:
            def readline(self):
                raise EOFError("no tty")

        assert sr.check_already_completed(tmp_path, [4], override=False, stream=_ClosedStream()) == 91
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_check_prereqs_alerts_on_corrupt_file_and_offline_queries(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ):
        p = sr.prereqs_path(tmp_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("{bad", encoding="utf-8")
        monkeypatch.setattr(sr, "open_must_resolve_issues", lambda _r: ([], "gh down"))
        assert sr.check_prereqs(tmp_path, override=False) == 91
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 2

        operator_alerts.clear()
        p.write_text('{"blocking": [{"number": 99, "title": "q"}]}', encoding="utf-8")
        monkeypatch.setattr(sr, "_run", lambda cmd, cwd=None: _cp(cmd, 1, "", "gh offline"))
        assert sr.check_prereqs(tmp_path, override=False) == 91
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_print_verdict_and_archive_failures_alert_and_return_false(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ):
        monkeypatch.setattr(
            sr, "_render_verdict", lambda *_a: (_ for _ in ()).throw(RuntimeError("render boom"))
        )
        assert (
            sr.print_verdict(
                tmp_path, requested=[4], rolled=[4], blocked=[], stopped_at=None, code=0
            )
            is False
        )
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_archive_successful_run_alerts_on_skip_mismatch_and_exception(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ):
        # 1) No attempt branch -> skip
        monkeypatch.setattr(sr, "resolve_attempt_branch", lambda _r: "")
        lines = sr._archive_successful_run(tmp_path)
        assert any("ARCHIVE SKIPPED" in ln for ln in lines)
        assert operator_alerts

        # 2) Manifest mismatch
        operator_alerts.clear()
        monkeypatch.setattr(sr, "resolve_attempt_branch", lambda _r: "arc-1")
        fake_res = types.SimpleNamespace(
            path=tmp_path / "arc",
            index={
                "branches": {"graveyard": [], "integration": {"sha": "abc"}},
                "rolls": [],
                "manifest": {"a": "1"},
            },
            complete=True,
            missing=[],
        )
        monkeypatch.setattr(sr, "archive_run", lambda _r, _n: fake_res)
        monkeypatch.setattr(sr, "verify_manifest", lambda _p: ["logs/run.log"])
        monkeypatch.setattr(sr, "readonly_clearings", list)
        lines2 = sr._archive_successful_run(tmp_path)
        assert any("manifest MISMATCH" in ln for ln in lines2)
        assert operator_alerts

        # 3) Exception
        operator_alerts.clear()
        monkeypatch.setattr(
            sr, "archive_run", lambda _r, _n: (_ for _ in ()).throw(RuntimeError("disk full"))
        )
        lines3 = sr._archive_successful_run(tmp_path)
        assert any("ARCHIVE FAILED" in ln for ln in lines3)
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_main_stops_and_alerts_on_non_git_bad_profile_sweep_janitor_sync_resume_and_restore(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ):
        # 1) Non-git repo
        assert sr.main(["--repo", str(tmp_path), "--issue", "4"]) == 91
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

        # 2) Bad profile
        repo = _init_repo(tmp_path, arc="hardening-run-1")
        operator_alerts.clear()
        assert sr.main(["--repo", str(repo), "--issue", "4", "--models", "nonesuch"]) == 91
        assert operator_alerts

        # Common stubs for main() post-preflight failure paths
        monkeypatch.setattr(sr, "check_assemblyzero_tree", lambda _p: [])
        monkeypatch.setattr(sr, "install_signal_handlers", lambda _s: None)
        monkeypatch.setattr(sr, "sync_binding_docs_to_arc", lambda *_a: [])

        # 3) Sweep raises -> exit 91 + alert
        operator_alerts.clear()
        with patch.object(sr, "sweep_pipeline_worktrees", side_effect=RuntimeError("sweep boom")):
            assert sr.main(["--repo", str(repo), "--issue", "4"]) == 91
        assert operator_alerts

        # 4) Sweep returns problems -> exit 91 + alert
        operator_alerts.clear()
        bad_sweep = types.SimpleNamespace(
            entries=[],
            problems=[types.SimpleNamespace(describe=lambda: "locked worktree")],
        )
        with patch.object(sr, "sweep_pipeline_worktrees", return_value=bad_sweep):
            assert sr.main(["--repo", str(repo), "--issue", "4"]) == 91
        assert operator_alerts

        # 5) Janitor raises -> exit 91 + alert
        operator_alerts.clear()
        ok_sweep = types.SimpleNamespace(entries=[], problems=[])
        with patch.object(sr, "sweep_pipeline_worktrees", return_value=ok_sweep), patch.object(
            sr, "classify_dirt", side_effect=RuntimeError("janitor boom")
        ):
            assert sr.main(["--repo", str(repo), "--issue", "4"]) == 91
        assert operator_alerts

        # 6) Janitor returns problems -> exit 91 + alert
        operator_alerts.clear()
        bad_janitor = types.SimpleNamespace(
            entries=[],
            problems=[types.SimpleNamespace(describe=lambda: "push failed")],
        )
        with patch.object(sr, "sweep_pipeline_worktrees", return_value=ok_sweep), patch.object(
            sr, "classify_dirt", return_value=(["docs/lld/active/LLD-9.md"], [])
        ), patch.object(sr, "preserve_and_clear", return_value=bad_janitor):
            assert sr.main(["--repo", str(repo), "--issue", "4"]) == 91
        assert operator_alerts

        # 7) Binding-doc sync raises -> exit 91 + alert
        operator_alerts.clear()
        with patch.object(sr, "sweep_pipeline_worktrees", return_value=ok_sweep), patch.object(
            sr, "sync_binding_docs_to_arc", side_effect=RuntimeError("sync boom")
        ):
            assert sr.main(["--repo", str(repo), "--issue", "4"]) == 91
        assert operator_alerts

        # 8) Resume planning raises -> exit 91 + alert (does NOT fall through to fresh roll)
        operator_alerts.clear()
        rolled: list[int] = []
        with patch.object(sr, "sweep_pipeline_worktrees", return_value=ok_sweep), patch.object(
            sr, "resume_plan", side_effect=RuntimeError("corrupt state")
        ), patch.object(sr, "roll_issue", lambda *a: rolled.append(1) or 0), patch.object(
            sr, "restore_repo", lambda *a: []
        ):
            assert sr.main(["--repo", str(repo), "--issue", "4"]) == 91
        assert rolled == []
        assert operator_alerts

        # 9) Child roll failure alerts
        operator_alerts.clear()
        with patch.object(sr, "sweep_pipeline_worktrees", return_value=ok_sweep), patch.object(
            sr, "resume_plan", return_value=None
        ), patch.object(sr, "roll_issue", lambda *a: 2), patch.object(
            sr, "restore_repo", lambda *a: []
        ):
            assert sr.main(["--repo", str(repo), "--issue", "4"]) == 2
        assert operator_alerts

        # 10) RESTORE incomplete forces non-zero exit (1) even when child returned 0
        operator_alerts.clear()
        with patch.object(sr, "sweep_pipeline_worktrees", return_value=ok_sweep), patch.object(
            sr, "resume_plan", return_value=None
        ), patch.object(sr, "roll_issue", lambda *a: 0), patch.object(
            sr, "restore_repo", lambda *a: ["untracked file left behind"]
        ), patch.object(sr, "_archive_successful_run", lambda _r: ["  Archive: ok"]):
            assert sr.main(["--repo", str(repo), "--issue", "4"]) == 1
        assert operator_alerts

        # 11) Archive failure forces non-zero exit (1) even when child returned 0
        operator_alerts.clear()
        with patch.object(sr, "sweep_pipeline_worktrees", return_value=ok_sweep), patch.object(
            sr, "resume_plan", return_value=None
        ), patch.object(sr, "roll_issue", lambda *a: 0), patch.object(
            sr, "restore_repo", lambda *a: []
        ), patch.object(
            sr, "_archive_successful_run", lambda _r: ["  ARCHIVE FAILED: disk full"]
        ):
            assert sr.main(["--repo", str(repo), "--issue", "5"]) == 1

    def test_cli_entry_alerts_and_reraises_on_unhandled_exception(
        self, monkeypatch, capsys, operator_alerts
    ):
        monkeypatch.setattr(
            sr, "main", lambda _argv=None: (_ for _ in ()).throw(RuntimeError("unexpected crash"))
        )
        with pytest.raises(RuntimeError, match="unexpected crash"):
            sr._cli_entry([])
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts
