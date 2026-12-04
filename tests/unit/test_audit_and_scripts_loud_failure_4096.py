"""Standard 0034 loud-failure regression tests for run_audit and shell scripts.

Covers all 30 non-compliant sweep sites across four issues plus tools/emit_alert.py:
- #4096 tools/run_audit.py (19 sites)
- #4102 tools/secret-inventory.sh (3 sites)
- #4661 tools/auth-preflight.sh (2 sites)
- #4667 tools/batch-workflow.sh (6 sites)
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import emit_alert
import run_audit

POSIX_ONLY = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None,
    reason="POSIX bash required for shell script tests",
)


def _completed(stdout: str = "", stderr: str = "", returncode: int = 0):
    return subprocess.CompletedProcess(
        args=[], returncode=returncode, stdout=stdout, stderr=stderr
    )


def _make_executable(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _git_init(path: Path) -> Path:
    """A real git repository: run_audit refuses a target that is not one (#3230)."""
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True, capture_output=True)
    return path


def _make_alert_recorder(tmp_path: Path) -> tuple[Path, Path]:
    log_file = tmp_path / "recorded-alerts.log"
    recorder = _make_executable(
        tmp_path / "record-alert.sh",
        f"#!/usr/bin/env bash\nprintf '%s\\n' \"$*\" >> {str(log_file)!r}\n",
    )
    return recorder, log_file


# ---------------------------------------------------------------------------
# tools/emit_alert.py CLI bridge
# ---------------------------------------------------------------------------


def test_emit_alert_cli_bridge_invokes_alert_operator(operator_alerts) -> None:
    rc = emit_alert.main([
        "--what", "run shell check",
        "--where", "tools/sample.sh",
        "--cause", "rc=2: boom",
        "--consequence", "aborted",
        "--repo", "demo",
        "--issue", "42",
    ])
    assert rc == 0
    assert len(operator_alerts) == 1
    assert operator_alerts[0]["what"] == "run shell check"
    assert operator_alerts[0]["issue"] == 42


# ---------------------------------------------------------------------------
# #4096 tools/run_audit.py (19 sites)
# ---------------------------------------------------------------------------


class TestRunAuditLoudFailure:
    def test_site_130_unreadable_command_file_marks_error_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        cmd_dir = tmp_path / ".claude" / "commands"
        cmd_dir.mkdir(parents=True)
        cmd_file = cmd_dir / "broken.md"
        cmd_file.write_text("hi", encoding="utf-8")

        orig_read_text = Path.read_text

        def fail_cmd(self, *a, **k):
            if self == cmd_file:
                raise PermissionError("denied")
            return orig_read_text(self, *a, **k)

        monkeypatch.setattr(Path, "read_text", fail_cmd)
        res = run_audit.check_0832_cost_optimization(tmp_path)
        assert res.status == "ERROR"
        assert "ERROR: [0832]" in capsys.readouterr().err
        assert operator_alerts

    def test_site_173_worktree_list_cannot_run_marks_error_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            run_audit.subprocess,
            "run",
            mock.Mock(side_effect=FileNotFoundError("git missing")),
        )
        res = run_audit.check_0834_worktree_hygiene(tmp_path)
        assert res.status == "ERROR"
        assert "ERROR: [0834]" in capsys.readouterr().err
        assert operator_alerts

    def test_site_182_worktree_list_nonzero_marks_error_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            run_audit.subprocess,
            "run",
            lambda *_a, **_k: _completed(stderr="fatal: not a repo", returncode=128),
        )
        res = run_audit.check_0834_worktree_hygiene(tmp_path)
        assert res.status == "ERROR"
        assert "ERROR: [0834]" in capsys.readouterr().err
        assert operator_alerts

    def test_site_195_empty_worktree_list_raises_runtime_error_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            run_audit.subprocess,
            "run",
            lambda *_a, **_k: _completed(stdout="", returncode=0),
        )
        with pytest.raises(RuntimeError, match="returned no worktrees"):
            run_audit.check_0834_worktree_hygiene(tmp_path)
        assert "ERROR: [0834]" in capsys.readouterr().err
        assert operator_alerts

    def test_site_223_worktree_git_status_nonzero_marks_error_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        main_wt = tmp_path / "main"
        extra_wt = tmp_path / "extra"
        main_wt.mkdir()
        extra_wt.mkdir()
        porcelain = f"worktree {main_wt}\nbranch refs/heads/main\n\nworktree {extra_wt}\nbranch refs/heads/feat\n"

        def fake_run(cmd, **_kw):
            if "worktree" in cmd:
                return _completed(stdout=porcelain, returncode=0)
            return _completed(stderr="index corrupt", returncode=128)

        monkeypatch.setattr(run_audit.subprocess, "run", fake_run)
        res = run_audit.check_0834_worktree_hygiene(main_wt)
        assert res.status == "ERROR"
        assert "ERROR: [0834]" in capsys.readouterr().err
        assert operator_alerts

    def test_site_238_worktree_git_status_timeout_marks_error_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        main_wt = tmp_path / "main"
        extra_wt = tmp_path / "extra"
        main_wt.mkdir()
        extra_wt.mkdir()
        porcelain = f"worktree {main_wt}\nbranch refs/heads/main\n\nworktree {extra_wt}\nbranch refs/heads/feat\n"

        def fake_run(cmd, **_kw):
            if "worktree" in cmd:
                return _completed(stdout=porcelain, returncode=0)
            raise subprocess.TimeoutExpired(cmd, 15)

        monkeypatch.setattr(run_audit.subprocess, "run", fake_run)
        res = run_audit.check_0834_worktree_hygiene(main_wt)
        assert res.status == "ERROR"
        assert "ERROR: [0834]" in capsys.readouterr().err
        assert operator_alerts

    def test_site_271_gitignore_unreadable_marks_error_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        gi = tmp_path / ".gitignore"
        gi.write_text(".env\n", encoding="utf-8")
        orig_read_text = Path.read_text

        def fail_gi(self, *a, **k):
            if self == gi:
                raise PermissionError("blocked")
            return orig_read_text(self, *a, **k)

        monkeypatch.setattr(Path, "read_text", fail_gi)
        res = run_audit.check_0836_gitignore_consistency(tmp_path)
        assert res.status == "ERROR"
        assert "ERROR: [0836]" in capsys.readouterr().err
        assert operator_alerts

    def test_site_277_parent_gitignore_is_never_read(
        self, tmp_path, capsys, operator_alerts
    ) -> None:
        # #3227 removed the parent read this site guarded. A parent .gitignore
        # that cannot be read as a file (here a directory) must not touch the
        # repository's verdict, which comes from its own .gitignore alone.
        (tmp_path / ".gitignore").mkdir()
        repo = _git_init(tmp_path / "subrepo")
        (repo / ".gitignore").write_text("\n".join(run_audit.SECURITY_PATTERNS), encoding="utf-8")

        res = run_audit.check_0836_gitignore_consistency(repo)
        assert res.status == "PASS"
        assert "ERROR: [0836]" not in capsys.readouterr().err
        assert operator_alerts == []

    def test_site_317_git_ls_files_nonzero_marks_error_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        (tmp_path / ".gitignore").write_text("\n".join(run_audit.SECURITY_PATTERNS), encoding="utf-8")
        monkeypatch.setattr(
            run_audit.subprocess,
            "run",
            lambda *_a, **_k: _completed(stderr="fatal: bad index", returncode=128),
        )
        res = run_audit.check_0836_gitignore_consistency(tmp_path)
        assert res.status == "ERROR"
        assert "ERROR: [0836]" in capsys.readouterr().err
        assert operator_alerts

    def test_site_328_git_ls_files_missing_marks_error_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        (tmp_path / ".gitignore").write_text("\n".join(run_audit.SECURITY_PATTERNS), encoding="utf-8")
        monkeypatch.setattr(
            run_audit.subprocess,
            "run",
            mock.Mock(side_effect=FileNotFoundError("no git")),
        )
        res = run_audit.check_0836_gitignore_consistency(tmp_path)
        assert res.status == "ERROR"
        assert "ERROR: [0836]" in capsys.readouterr().err
        assert operator_alerts

    def test_site_360_readme_unreadable_marks_error_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        readme = tmp_path / "README.md"
        readme.write_text("# Demo\n", encoding="utf-8")
        orig_read_text = Path.read_text

        def fail_readme(self, *a, **k):
            if self == readme:
                raise PermissionError("unreadable")
            return orig_read_text(self, *a, **k)

        monkeypatch.setattr(Path, "read_text", fail_readme)
        res = run_audit.check_0837_readme_compliance(tmp_path)
        assert res.status == "ERROR"
        assert "ERROR: [0837]" in capsys.readouterr().err
        assert operator_alerts

    def test_site_445_markdown_unreadable_marks_error_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        md = tmp_path / "guide.md"
        md.write_text("[a](b.md)\n", encoding="utf-8")
        orig_read_text = Path.read_text

        def fail_md(self, *a, **k):
            if self == md:
                raise PermissionError("cannot read md")
            return orig_read_text(self, *a, **k)

        monkeypatch.setattr(Path, "read_text", fail_md)
        res = run_audit.check_0838_broken_references(tmp_path)
        assert res.status == "ERROR"
        assert "ERROR: [0838]" in capsys.readouterr().err
        assert operator_alerts

    def test_site_508_inventory_unreadable_marks_error_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        inv = tmp_path / "docs" / "0003-file-inventory.md"
        inv.parent.mkdir(parents=True)
        inv.write_text("# Inv\n", encoding="utf-8")
        orig_read_text = Path.read_text

        def fail_inv(self, *a, **k):
            if self == inv:
                raise PermissionError("cannot read inv")
            return orig_read_text(self, *a, **k)

        monkeypatch.setattr(Path, "read_text", fail_inv)
        res = run_audit.check_0844_file_inventory_drift(tmp_path)
        assert res.status == "ERROR"
        assert "ERROR: [0844]" in capsys.readouterr().err
        assert operator_alerts

    def test_site_521_unparseable_inventory_marks_error_and_alerts(
        self, tmp_path, capsys, operator_alerts
    ) -> None:
        inv = tmp_path / "docs" / "0003-file-inventory.md"
        inv.parent.mkdir(parents=True)
        inv.write_text("# Inventory\nNo summary statistics table here.\n", encoding="utf-8")
        res = run_audit.check_0844_file_inventory_drift(tmp_path)
        assert res.status == "ERROR"
        assert "ERROR: [0844]" in capsys.readouterr().err
        assert operator_alerts

    def test_site_777_missing_repo_path_alerts_and_exits_one(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(sys, "argv", ["run_audit.py", "--repo", str(tmp_path / "nope"), "--no-save"])
        rc = run_audit.main()
        assert rc == 1
        assert "ERROR: Repository path does not exist" in capsys.readouterr().err
        assert operator_alerts

    def test_site_801_crashing_audit_check_stderr_alerts_and_exits_one(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setitem(
            run_audit.AUDIT_REGISTRY,
            "0832",
            ("Cost Optimization", mock.Mock(side_effect=RuntimeError("check exploded"))),
        )
        _git_init(tmp_path)
        monkeypatch.setattr(sys, "argv", ["run_audit.py", "0832", "--repo", str(tmp_path), "--no-save"])
        rc = run_audit.main()
        assert rc == 1
        err = capsys.readouterr().err
        assert "ERROR: Audit [0832]" in err
        assert operator_alerts

    def test_site_840_critical_finding_stderr_alerts_and_exits_two(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        crit = run_audit.AuditResult(
            audit_id="0836",
            name="Gitignore Consistency",
            status="FAIL",
            findings=[run_audit.AuditFinding(severity="CRITICAL", audit_id="0836", message="SECRET TRACKED")],
        )
        monkeypatch.setitem(run_audit.AUDIT_REGISTRY, "0836", ("Gitignore Consistency", lambda _r: crit))
        _git_init(tmp_path)
        monkeypatch.setattr(sys, "argv", ["run_audit.py", "0836", "--repo", str(tmp_path), "--no-save"])
        rc = run_audit.main()
        assert rc == 2
        assert "ERROR: CRITICAL:" in capsys.readouterr().err
        assert operator_alerts

    def test_site_843_failed_audit_stderr_alerts_and_exits_one(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        fail = run_audit.AuditResult(
            audit_id="0837",
            name="README Compliance",
            status="FAIL",
            findings=[run_audit.AuditFinding(severity="HIGH", audit_id="0837", message="No README")],
        )
        monkeypatch.setitem(run_audit.AUDIT_REGISTRY, "0837", ("README Compliance", lambda _r: fail))
        _git_init(tmp_path)
        monkeypatch.setattr(sys, "argv", ["run_audit.py", "0837", "--repo", str(tmp_path), "--no-save"])
        rc = run_audit.main()
        assert rc == 1
        assert "ERROR: FAILED:" in capsys.readouterr().err
        assert operator_alerts

    def test_site_852_unhandled_exception_in_cli_entry_alerts_and_exits_one(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(run_audit, "main", mock.Mock(side_effect=OSError("disk full")))
        rc = run_audit._cli_entry()
        assert rc == 1
        assert "ERROR: Unhandled exception in run_audit" in capsys.readouterr().err
        assert operator_alerts


# ---------------------------------------------------------------------------
# #4102 tools/secret-inventory.sh (3 sites)
# ---------------------------------------------------------------------------


@POSIX_ONLY
class TestSecretInventoryLoudFailure:
    def _base_env(self, tmp_path: Path, projects_dir: Path, bin_dir: Path, recorder: Path) -> dict[str, str]:
        env = dict(os.environ)
        env["HOME"] = str(tmp_path)
        env["TMPDIR"] = str(tmp_path)
        env["PROJECTS_DIR"] = str(projects_dir)
        env["AZ_ALERT_CMD"] = str(recorder)
        env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
        return env

    def test_site_84_git_check_ignore_error_fails_and_alerts(self, tmp_path: Path) -> None:
        projects = tmp_path / "projects"
        repo = projects / "demo"
        (repo / ".git").mkdir(parents=True)
        (repo / "sample.env").write_text("PLACEHOLDER=1\n", encoding="utf-8")
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        _make_executable(
            bin_dir / "git",
            "#!/usr/bin/env bash\necho 'fatal: corrupt git index' >&2\nexit 128\n",
        )
        recorder, log_file = _make_alert_recorder(tmp_path)
        proc = subprocess.run(
            ["bash", str(TOOLS_DIR / "secret-inventory.sh")],
            env=self._base_env(tmp_path, projects, bin_dir, recorder),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 1
        assert "ERROR:" in proc.stderr
        assert "git check-ignore failed" in proc.stderr
        assert log_file.is_file() and "check_gitignored" in log_file.read_text(encoding="utf-8")

    def test_site_106_find_error_fails_and_alerts(self, tmp_path: Path) -> None:
        missing_projects = tmp_path / "does-not-exist"
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        recorder, log_file = _make_alert_recorder(tmp_path)
        proc = subprocess.run(
            ["bash", str(TOOLS_DIR / "secret-inventory.sh")],
            env=self._base_env(tmp_path, missing_projects, bin_dir, recorder),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 1
        assert "ERROR:" in proc.stderr
        assert "find failed" in proc.stderr
        assert log_file.is_file() and "find failed" in log_file.read_text(encoding="utf-8")

    def test_site_140_grep_error_gt_1_fails_and_alerts(self, tmp_path: Path) -> None:
        projects = tmp_path / "projects"
        projects.mkdir()
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        _make_executable(
            bin_dir / "grep",
            "#!/usr/bin/env bash\necho 'grep: simulated read error' >&2\nexit 2\n",
        )
        recorder, log_file = _make_alert_recorder(tmp_path)
        proc = subprocess.run(
            ["bash", str(TOOLS_DIR / "secret-inventory.sh")],
            env=self._base_env(tmp_path, projects, bin_dir, recorder),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 1
        assert "ERROR:" in proc.stderr
        assert "grep failed" in proc.stderr
        assert log_file.is_file() and "grep failed" in log_file.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# #4661 tools/auth-preflight.sh (2 sites)
# ---------------------------------------------------------------------------


@POSIX_ONLY
class TestAuthPreflightLoudFailure:
    def test_sites_14_and_15_failed_attempts_log_cause_alert_and_exit_one(self, tmp_path: Path) -> None:
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        _make_executable(
            bin_dir / "claude",
            "#!/usr/bin/env bash\necho 'token refresh failed: EACCES' >&2\nexit 1\n",
        )
        recorder, log_file = _make_alert_recorder(tmp_path)
        env = dict(os.environ)
        env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
        env["AZ_AUTH_RETRY_SLEEP_BASE"] = "0"
        env["AZ_ALERT_CMD"] = str(recorder)

        proc = subprocess.run(
            ["bash", str(TOOLS_DIR / "auth-preflight.sh")],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 1
        assert "ERROR: Auth check attempt 1 failed" in proc.stderr
        assert "token refresh failed: EACCES" in proc.stderr
        assert "claude auth status failed all 3 attempts" in proc.stderr
        assert log_file.is_file() and "auth-preflight.sh" in log_file.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# #4667 tools/batch-workflow.sh (6 sites)
# ---------------------------------------------------------------------------


@POSIX_ONLY
class TestBatchWorkflowLoudFailure:
    def _env(self, tmp_path: Path, bin_dir: Path, recorder: Path) -> dict[str, str]:
        env = dict(os.environ)
        env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
        env["TMPDIR"] = str(tmp_path)
        env["AZ_BATCH_LOG_DIR"] = str(tmp_path / "batch-logs")
        env["AZ_ALERT_CMD"] = str(recorder)
        return env

    def test_site_73_and_91_invalid_issue_writes_stderr_alerts_and_exits_one(self, tmp_path: Path) -> None:
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        recorder, log_file = _make_alert_recorder(tmp_path)
        proc = subprocess.run(
            ["bash", str(TOOLS_DIR / "batch-workflow.sh"), "--type", "lld", "--repo", "o/r", "12,badnum"],
            env=self._env(tmp_path, bin_dir, recorder),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 1
        assert "ERROR:" in proc.stderr
        assert "Invalid issue number: badnum" in proc.stderr
        assert log_file.is_file() and "Invalid issue number: badnum" in log_file.read_text(encoding="utf-8")

    def test_site_167_failed_workflow_writes_stderr_banner_alerts_and_exits_one(self, tmp_path: Path) -> None:
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        _make_executable(
            bin_dir / "poetry",
            "#!/usr/bin/env bash\necho 'simulated workflow crash'\nexit 7\n",
        )
        recorder, log_file = _make_alert_recorder(tmp_path)
        proc = subprocess.run(
            ["bash", str(TOOLS_DIR / "batch-workflow.sh"), "--type", "lld", "--repo", "o/r", "123"],
            env=self._env(tmp_path, bin_dir, recorder),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 1
        assert "Issue #123 failed with exit code 7" in proc.stderr
        assert "FAILURE DETAILS" in proc.stderr
        assert log_file.is_file() and "Issue #123 failed" in log_file.read_text(encoding="utf-8")

    def test_site_315_git_remote_failure_exits_one_and_alerts(self, tmp_path: Path) -> None:
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        _make_executable(
            bin_dir / "git",
            "#!/usr/bin/env bash\necho 'fatal: No such remote origin' >&2\nexit 2\n",
        )
        recorder, log_file = _make_alert_recorder(tmp_path)
        proc = subprocess.run(
            ["bash", str(TOOLS_DIR / "batch-workflow.sh"), "--type", "lld", "123"],
            cwd=str(tmp_path),
            env=self._env(tmp_path, bin_dir, recorder),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 1
        assert "Could not determine git origin URL" in proc.stderr
        assert log_file.is_file() and "git origin URL" in log_file.read_text(encoding="utf-8")

    def test_site_332_gh_issue_list_failure_and_limit_truncation_fail_loudly(self, tmp_path: Path) -> None:
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        recorder, log_file = _make_alert_recorder(tmp_path)

        # Case A: gh fails
        _make_executable(
            bin_dir / "gh",
            "#!/usr/bin/env bash\necho 'GraphQL: rate limit exceeded' >&2\nexit 1\n",
        )
        proc = subprocess.run(
            ["bash", str(TOOLS_DIR / "batch-workflow.sh"), "--type", "lld", "--repo", "o/r", "--all", "needs-lld"],
            env=self._env(tmp_path, bin_dir, recorder),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 1
        assert "gh issue list failed" in proc.stderr
        assert "rate limit exceeded" in proc.stderr
        assert log_file.is_file()

        # Case B: gh returns 100 issues (hits truncation limit)
        log_file.unlink()
        _make_executable(
            bin_dir / "gh",
            "#!/usr/bin/env bash\nseq 1 100\n",
        )
        proc2 = subprocess.run(
            ["bash", str(TOOLS_DIR / "batch-workflow.sh"), "--type", "lld", "--repo", "o/r", "--all", "needs-lld"],
            env=self._env(tmp_path, bin_dir, recorder),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc2.returncode == 1
        assert "refusing truncated list" in proc2.stderr
        assert log_file.is_file()

    def test_site_373_empty_log_dir_rotation_succeeds_without_silent_grep_exit(self, tmp_path: Path) -> None:
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        recorder, _log_file = _make_alert_recorder(tmp_path)
        log_dir = tmp_path / "batch-logs"
        log_dir.mkdir()
        (log_dir / "unrelated-note.txt").write_text("no timestamp prefix\n", encoding="utf-8")

        proc = subprocess.run(
            ["bash", str(TOOLS_DIR / "batch-workflow.sh"), "--type", "lld", "--repo", "o/r", "--dry-run", "42"],
            env=self._env(tmp_path, bin_dir, recorder),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "DRY RUN" in proc.stdout
