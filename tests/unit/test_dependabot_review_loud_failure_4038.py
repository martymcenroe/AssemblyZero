"""Standard 0034 (ADR 0236) loud-failure regression tests for tools/dependabot_review.py (#4038).

Covers all 41 non-compliant sweep-ledger sites in tools/dependabot_review.py.
Every test injects the site's failure and asserts loud stderr diagnostics,
stop/error classification where required, and alert_operator delivery.
"""

from __future__ import annotations

import importlib.util
import io
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

import pytest

TOOLS_DIR = Path(__file__).resolve().parents[2] / "tools"
_spec = importlib.util.spec_from_file_location(
    "dependabot_review_4038", TOOLS_DIR / "dependabot_review.py"
)
assert _spec is not None and _spec.loader is not None
dr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(dr)

# #4743: every test file that loads tools/dependabot_review.py must opt in.
pytestmark = pytest.mark.usefixtures("no_network_commands")


def _completed(
    returncode: int = 0, stdout: str = "", stderr: str = ""
) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(
        args=["cmd"], returncode=returncode, stdout=stdout, stderr=stderr
    )


def _pr(number: int = 42, body: str = "Updates `foo`", head_oid: str = "abc1234567") -> dr.PRInfo:
    return dr.PRInfo(
        number=number,
        title=f"bump pkg {number}",
        author_login="app/dependabot",
        body=body,
        head_ref=f"dependabot/pip/pkg-{number}",
        head_oid=head_oid,
    )


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-c", "init.defaultBranch=main", "-c", "commit.gpgsign=false", *args],
        cwd=str(cwd),
        check=True,
        capture_output=True,
        text=True,
    )


@pytest.fixture
def alerts(monkeypatch) -> list[dict]:
    recorded: list[dict] = []
    monkeypatch.setattr(dr, "alert_operator", lambda **kw: recorded.append(kw))
    return recorded


class TestTeeAndLoggingSites:
    """Sites :121, :160, :164, :221."""

    def test_site_121_log_write_failure_logs_once_and_alerts(self, alerts) -> None:
        stream = io.StringIO()
        logfile = io.StringIO()
        logfile.close()
        tee = dr._Tee(stream, logfile)
        tee.write("first line\n")
        tee.write("second line\n")
        out = stream.getvalue()
        assert out.count("ERROR: run log write failed") == 1
        assert "first line" in out and "second line" in out
        assert any("write dependabot run log" in a["what"] for a in alerts)

    def test_site_160_log_flush_failure_logs_once_and_alerts(self, alerts) -> None:
        class _BadFlushLog(io.StringIO):
            def flush(self) -> None:
                raise OSError("disk full")

        stream = io.StringIO()
        tee = dr._Tee(stream, _BadFlushLog())
        tee.flush()
        tee.flush()
        assert stream.getvalue().count("ERROR: run log flush failed") == 1
        assert len(alerts) == 1

    def test_site_164_stream_flush_failure_logs_to_logfile_and_alerts(self, alerts) -> None:
        class _BadFlushStream(io.StringIO):
            def flush(self) -> None:
                raise OSError("broken pipe")

        logfile = io.StringIO()
        tee = dr._Tee(_BadFlushStream(), logfile)
        tee.flush()
        tee.flush()
        assert logfile.getvalue().count("ERROR: terminal stream flush failed") == 1
        assert len(alerts) == 1

    def test_site_221_setup_run_log_error_writes_stderr_and_alerts(
        self, tmp_path, capsys, alerts
    ) -> None:
        blocker = tmp_path / "blocker"
        blocker.write_text("file", encoding="utf-8")
        orig_out, orig_err = sys.stdout, sys.stderr
        try:
            res = dr.setup_run_log(blocker / "runs")
        finally:
            sys.stdout, sys.stderr = orig_out, orig_err
        assert res is None
        err = capsys.readouterr().err
        assert "ERROR: run log unavailable" in err
        assert len(alerts) == 1


class TestSubprocessWorktreeAndVenvSites:
    """Sites :410, :552, :589."""

    def test_site_410_run_timeout_writes_stderr_and_alerts(
        self, monkeypatch, capsys, alerts
    ) -> None:
        monkeypatch.setattr(
            dr.subprocess,
            "run",
            mock.Mock(side_effect=subprocess.TimeoutExpired(cmd=["git", "status"], timeout=5)),
        )
        res = dr.run(["git", "status"], timeout=5)
        assert res.returncode == dr.TIMEOUT_EXIT
        err = capsys.readouterr().err
        assert "ERROR:" in err and "git status" in err
        assert len(alerts) == 1

    def test_site_552_create_audit_worktree_failure_alerts(
        self, tmp_path, monkeypatch, capsys, alerts
    ) -> None:
        monkeypatch.setattr(dr, "run", lambda *_a, **_k: _completed(128, stderr="already exists"))
        wt, br = dr.create_audit_worktree(tmp_path / "repo", 7)
        assert (wt, br) == (None, None)
        assert "ERROR:" in capsys.readouterr().err
        assert len(alerts) == 1

    def test_site_589_evict_poetry_venv_failure_returns_false_and_alerts(
        self, tmp_path, monkeypatch, capsys, alerts
    ) -> None:
        (tmp_path / "pyproject.toml").write_text('[project]\nname="x"\n', encoding="utf-8")
        monkeypatch.setattr(dr, "run", lambda *_a, **_k: _completed(1, stderr="venv locked"))
        assert dr.evict_poetry_venv(tmp_path) is False
        assert "ERROR:" in capsys.readouterr().err
        assert len(alerts) == 1


class TestJsGateSites:
    """Sites :776, :806, :817, :844."""

    def test_site_776_unreadable_package_json_raises_and_surfaces_in_gate(
        self, tmp_path, capsys, alerts
    ) -> None:
        (tmp_path / "package.json").write_text("{bad json", encoding="utf-8")
        with pytest.raises(ValueError, match="package.json"):
            dr._npm_test_script(tmp_path)
        assert "ERROR:" in capsys.readouterr().err
        assert alerts

        ok, desc = dr.run_js_gate(tmp_path, ["."])
        assert ok is False
        assert "unreadable package.json" in desc

    def test_site_806_remove_node_modules_git_failure_returns_false_and_alerts(
        self, tmp_path, capsys, alerts
    ) -> None:
        nm = tmp_path / "node_modules"
        nm.mkdir()
        assert dr._remove_node_modules(tmp_path) is False
        err = capsys.readouterr().err
        assert "ERROR:" in err and "REFUSED:" in err and "not inside a linked worktree" in err
        assert len(alerts) == 1

    def test_site_817_remove_node_modules_rmtree_oserror_returns_false_and_alerts(
        self, tmp_path, monkeypatch, capsys, alerts
    ) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        _git(repo, "init", "-q")
        _git(repo, "config", "user.email", "t@example.com")
        _git(repo, "config", "user.name", "Test")
        (repo / "f.txt").write_text("x", encoding="utf-8")
        _git(repo, "add", "f.txt")
        _git(repo, "commit", "-q", "-m", "init")
        wt = tmp_path / "wt"
        _git(repo, "worktree", "add", "-q", "-b", "wt-b", str(wt))
        (wt / "node_modules").mkdir()
        monkeypatch.setattr(dr.shutil, "rmtree", mock.Mock(side_effect=PermissionError("locked")))
        assert dr._remove_node_modules(wt) is False
        assert "ERROR: could not fully remove" in capsys.readouterr().err
        assert len(alerts) == 1

    def test_site_844_missing_package_json_fails_js_gate_and_alerts(
        self, tmp_path, capsys, alerts
    ) -> None:
        ok, desc = dr.run_js_gate(tmp_path, ["web"])
        assert ok is False
        assert "has no package.json" in desc
        assert "ERROR:" in capsys.readouterr().err
        assert len(alerts) == 1


class TestGithubQueryAndCommentSites:
    """Sites :950, :1022, :1103, :1152, :1155, :1191, :1194, :1230."""

    def test_site_950_wait_for_mergeable_stops_on_unreadable_and_gh_error(
        self, monkeypatch, capsys, alerts
    ) -> None:
        monkeypatch.setattr(dr, "run", lambda *_a, **_k: _completed(1, stderr="502"))
        with pytest.raises(RuntimeError, match="mergeable_state query failed"):
            dr.wait_for_mergeable(1, "o/r")
        assert "ERROR:" in capsys.readouterr().err
        assert len(alerts) == 1

        monkeypatch.setattr(dr, "run", lambda *_a, **_k: _completed(0, stdout="not-json"))
        with pytest.raises(ValueError, match="not a pull request's state"):
            dr.wait_for_mergeable(1, "o/r")
        assert "ERROR:" in capsys.readouterr().err
        assert len(alerts) == 2

    def test_site_1022_comment_on_pr_failure_returns_false_and_alerts(
        self, monkeypatch, capsys, alerts
    ) -> None:
        monkeypatch.setattr(dr, "run_gh_with_body", lambda *_a, **_k: _completed(1, stderr="403"))
        assert dr.comment_on_pr(5, "o/r", "@dependabot rebase") is False
        assert "ERROR: gh pr comment failed" in capsys.readouterr().err
        assert len(alerts) == 1
        assert dr.request_dependabot_rebase(5, "o/r") is False
        assert dr.request_dependabot_recreate(5, "o/r") is False

    def test_site_1103_is_pr_branch_stale_gh_failure_logs_and_alerts(
        self, monkeypatch, capsys, alerts
    ) -> None:
        monkeypatch.setattr(dr, "run", lambda *_a, **_k: _completed(1, stderr="API down"))
        assert dr.is_pr_branch_stale(1, "o/r") is False
        assert "ERROR: is_pr_branch_stale" in capsys.readouterr().err
        assert len(alerts) == 1

    def test_sites_1152_1155_already_deferred_at_head_errors_log_and_alert(
        self, monkeypatch, capsys, alerts
    ) -> None:
        monkeypatch.setattr(dr, "run", lambda *_a, **_k: _completed(1, stderr="500"))
        assert dr.already_deferred_at_head(_pr(), "o/r") is False
        assert "ERROR: already_deferred_at_head" in capsys.readouterr().err
        assert len(alerts) == 1

        monkeypatch.setattr(dr, "run", lambda *_a, **_k: _completed(0, stdout="{bad"))
        assert dr.already_deferred_at_head(_pr(), "o/r") is False
        assert "ERROR: already_deferred_at_head could not parse" in capsys.readouterr().err
        assert len(alerts) == 2

    def test_sites_1191_1194_has_automated_review_errors_log_and_alert(
        self, monkeypatch, capsys, alerts
    ) -> None:
        monkeypatch.setattr(dr, "run", lambda *_a, **_k: _completed(1, stderr="503"))
        assert dr.has_automated_review(_pr(), "o/r") is True
        assert "ERROR: has_automated_review" in capsys.readouterr().err
        assert len(alerts) == 1

        monkeypatch.setattr(dr, "run", lambda *_a, **_k: _completed(0, stdout="{bad"))
        assert dr.has_automated_review(_pr(), "o/r") is True
        assert "ERROR: has_automated_review could not parse" in capsys.readouterr().err
        assert len(alerts) == 2

    def test_site_1230_build_zero_review_queue_logs_and_alerts_on_list_error(
        self, monkeypatch, capsys, alerts
    ) -> None:
        monkeypatch.setattr(
            dr, "list_dependabot_prs", mock.Mock(side_effect=dr.PRListError("boom"))
        )
        assert dr.build_zero_review_queue(["o/broken"]) == []
        assert "ERROR: zero-review pre-pass could not list PRs for o/broken" in capsys.readouterr().err
        assert len(alerts) == 1


class TestCleanupCanaryAndBaselineSites:
    """Sites :1373, :1449, :1464, :1529."""

    def test_site_1373_cleanup_worktree_git_status_failure_marks_false_and_alerts(
        self, tmp_path, monkeypatch, capsys, alerts
    ) -> None:
        wt = tmp_path / "wt"
        wt.mkdir()

        def fake_run(cmd, **_kw):
            if "status" in cmd:
                return _completed(128, stderr="corrupt index")
            return _completed(0)

        monkeypatch.setattr(dr, "run", fake_run)
        assert dr.cleanup_worktree(tmp_path, wt, "dependabot-audit-1") is False
        assert "ERROR: `git status --porcelain` failed" in capsys.readouterr().err
        assert len(alerts) == 1

    def test_sites_1449_1464_orphan_canary_git_failures_raise_and_alert(
        self, tmp_path, monkeypatch, capsys, alerts
    ) -> None:
        monkeypatch.setattr(dr, "run", lambda *_a, **_k: _completed(128, stderr="broken git"))
        with pytest.raises(dr.OrphanCanaryError, match="git branch --list"):
            dr.check_for_orphan_worktrees(tmp_path)
        assert "ERROR:" in capsys.readouterr().err
        assert len(alerts) == 1

        def fail_wt_list(cmd, **_kw):
            if "branch" in cmd:
                return _completed(0, stdout="dependabot-audit-1\n")
            return _completed(128, stderr="worktree list broke")

        monkeypatch.setattr(dr, "run", fail_wt_list)
        with pytest.raises(dr.OrphanCanaryError, match="git worktree list"):
            dr.check_for_orphan_worktrees(tmp_path)
        assert "ERROR:" in capsys.readouterr().err
        assert len(alerts) == 2

    def test_site_1529_baseline_unavailable_returns_sentinel_not_zero_and_alerts(
        self, tmp_path, capsys, alerts
    ) -> None:
        code, output = dr.run_baseline_gate(_pr(), tmp_path / "missing", True, [])
        assert code == dr.BASELINE_UNAVAILABLE and code != 0
        assert output == ""
        assert "ERROR: BASELINE:" in capsys.readouterr().err
        assert len(alerts) == 1


class TestPipelineProcessPrAndMainSites:
    """Sites :1564, :1573, :1591, :1594, :1678, :1701, :1725, :1752, :1793,
    :1850, :1866, :1922, :1961, :2034, :2041, :2051, :2302, :2402."""

    def _base_stubs(self, stack: ExitStack) -> None:
        stack.enter_context(mock.patch.object(dr, "checkout_pr_into_worktree", return_value=True))
        stack.enter_context(mock.patch.object(dr, "_pr_changed_files", return_value=["poetry.lock"]))
        stack.enter_context(mock.patch.object(dr, "fake_root_guard_gap", return_value=([], "")))
        stack.enter_context(mock.patch.object(dr, "evict_poetry_venv", return_value=True))
        stack.enter_context(mock.patch.object(dr, "install_deps", return_value=True))
        stack.enter_context(mock.patch.object(dr, "run_tests_detailed", return_value=(0, "")))
        stack.enter_context(mock.patch.object(dr, "run_baseline_gate", return_value=(0, "")))
        stack.enter_context(mock.patch.object(dr, "is_pr_branch_stale", return_value=False))
        stack.enter_context(mock.patch.object(dr, "inject_no_issue", return_value=True))
        stack.enter_context(mock.patch.object(dr, "approve_pr", return_value=True))
        stack.enter_context(mock.patch.object(dr, "wait_for_mergeable", return_value=True))
        stack.enter_context(mock.patch.object(dr, "squash_merge", return_value=True))
        stack.enter_context(mock.patch.object(dr.time, "sleep"))

    def test_site_1564_checkout_failure_stderr_and_alerts(self, tmp_path, capsys, alerts) -> None:
        with ExitStack() as stack:
            self._base_stubs(stack)
            stack.enter_context(mock.patch.object(dr, "checkout_pr_into_worktree", return_value=False))
            out = dr._process_pr_inside_worktree(_pr(), "o/r", tmp_path)
        assert out == "errored"
        assert "ERROR: gh pr checkout failed" in capsys.readouterr().err
        assert len(alerts) == 1

    def test_site_1573_pr_diff_failure_errors_pr_and_alerts(self, tmp_path, capsys, alerts) -> None:
        with ExitStack() as stack:
            self._base_stubs(stack)
            stack.enter_context(mock.patch.object(dr, "_pr_changed_files", return_value=None))
            out = dr._process_pr_inside_worktree(_pr(), "o/r", tmp_path)
        assert out == "errored"
        assert "ERROR: could not list PR #42 changed files" in capsys.readouterr().err
        assert len(alerts) == 1

    def test_sites_1591_1594_install_fail_and_review_fail_alert_and_error(
        self, tmp_path, capsys, alerts
    ) -> None:
        with ExitStack() as stack:
            self._base_stubs(stack)
            stack.enter_context(mock.patch.object(dr, "install_deps", return_value=False))
            stack.enter_context(mock.patch.object(dr, "review_comment_on_pr", return_value=False))
            out = dr._process_pr_inside_worktree(_pr(), "o/r", tmp_path)
        assert out == "errored"
        err = capsys.readouterr().err
        assert "ERROR: poetry install failed" in err
        assert "ERROR: failed to post install-failure review comment" in err
        assert len(alerts) == 2

    def test_site_1678_deferral_review_failure_errors_pr_and_alerts(
        self, tmp_path, capsys, alerts
    ) -> None:
        with ExitStack() as stack:
            self._base_stubs(stack)
            stack.enter_context(mock.patch.object(dr, "run_tests_detailed", return_value=(1, "FAILED t::a")))
            stack.enter_context(mock.patch.object(dr, "review_comment_on_pr", return_value=False))
            out = dr._process_pr_inside_worktree(_pr(), "o/r", tmp_path)
        assert out == "errored"
        assert "ERROR: failed to post deferral review comment" in capsys.readouterr().err
        assert len(alerts) == 1

    def test_site_1701_inject_no_issue_failure_stderr_and_alerts(
        self, tmp_path, capsys, alerts
    ) -> None:
        with ExitStack() as stack:
            self._base_stubs(stack)
            stack.enter_context(mock.patch.object(dr, "inject_no_issue", return_value=False))
            out = dr._process_pr_inside_worktree(_pr(), "o/r", tmp_path)
        assert out == "errored"
        assert "ERROR: inject No-Issue failed" in capsys.readouterr().err
        assert len(alerts) == 1

    def test_site_1725_post_wait_state_query_failure_errors_and_alerts(
        self, tmp_path, capsys, alerts
    ) -> None:
        with ExitStack() as stack:
            self._base_stubs(stack)
            stack.enter_context(mock.patch.object(dr, "wait_for_mergeable", return_value=False))
            stack.enter_context(mock.patch.object(dr, "run", return_value=_completed(1, stderr="502")))
            out = dr._process_pr_inside_worktree(_pr(), "o/r", tmp_path)
        assert out == "errored"
        assert "ERROR: failed to query final mergeable_state" in capsys.readouterr().err
        assert len(alerts) == 1

    def test_site_1752_squash_merge_failure_stderr_and_alerts(
        self, tmp_path, capsys, alerts
    ) -> None:
        with ExitStack() as stack:
            self._base_stubs(stack)
            stack.enter_context(mock.patch.object(dr, "squash_merge", return_value=False))
            out = dr._process_pr_inside_worktree(_pr(), "o/r", tmp_path)
        assert out == "errored"
        assert "ERROR: squash merge failed" in capsys.readouterr().err
        assert len(alerts) == 1

    def test_site_1793_cleanup_failure_flips_pr_to_errored_and_alerts(
        self, tmp_path, capsys, alerts
    ) -> None:
        with (
            mock.patch.object(dr, "verify_author", return_value=True),
            mock.patch.object(dr, "create_audit_worktree", return_value=(tmp_path / "wt", "b")),
            mock.patch.object(
                dr, "_process_pr_inside_worktree", return_value=dr.Outcome("merged", "ok")
            ),
            mock.patch.object(dr, "cleanup_worktree", return_value=False),
        ):
            out = dr.process_pr(_pr(), "o/r", tmp_path)
        assert out == "errored"
        assert "ERROR: WARNING: leftover state" in capsys.readouterr().err
        assert len(alerts) == 1

    def test_sites_1850_1866_list_fleet_repos_failures_alert_and_exit(
        self, monkeypatch, capsys, alerts
    ) -> None:
        monkeypatch.setattr(dr, "run", lambda *_a, **_k: _completed(1, stderr="auth error"))
        with pytest.raises(SystemExit):
            dr.list_fleet_repos("o")
        assert "ERROR: Failed to list fleet repos" in capsys.readouterr().err
        assert len(alerts) == 1

        def fail_search(cmd, **_kw):
            if cmd[:3] == ["gh", "repo", "list"]:
                return _completed(0, stdout="[]")
            return _completed(1, stderr="rate limit")

        monkeypatch.setattr(dr, "run", fail_search)
        with pytest.raises(SystemExit):
            dr.list_fleet_repos("o")
        assert "ERROR: Failed to search open dependabot PRs" in capsys.readouterr().err
        assert len(alerts) == 2

    def test_sites_1922_1961_process_repo_missing_clone_and_list_error_alert(
        self, tmp_path, monkeypatch, capsys, alerts
    ) -> None:
        main_repo = tmp_path / "AssemblyZero"
        (main_repo / ".git").mkdir(parents=True)
        monkeypatch.setattr(dr, "resolve_target_repo_dir", lambda *_a, **_k: None)
        monkeypatch.setattr(dr, "_search_roots", lambda *_a, **_k: [tmp_path])
        sub = dr.process_repo("o/missing", main_repo)
        assert sub["errored"] == ["o/missing#missing-clone"]
        assert "ERROR: SKIP: no local clone" in capsys.readouterr().err
        assert len(alerts) == 1

        monkeypatch.setattr(dr, "resolve_target_repo_dir", lambda *_a, **_k: main_repo)
        monkeypatch.setattr(dr, "check_for_orphan_worktrees", lambda _r: [])
        monkeypatch.setattr(
            dr, "list_dependabot_prs", mock.Mock(side_effect=dr.PRListError("gh failed"))
        )
        sub2 = dr.process_repo("o/fail", main_repo)
        assert sub2["errored"] == ["o/fail#pr-list-failed"]
        assert "ERROR: gh failed" in capsys.readouterr().err
        assert len(alerts) == 2

    def test_sites_2034_2041_2051_is_linked_worktree_errors_raise_and_alert(
        self, tmp_path, monkeypatch, capsys, alerts
    ) -> None:
        repo = tmp_path / "repo"
        (repo / ".git").mkdir(parents=True)

        # :2034 git cannot execute
        monkeypatch.setattr(dr.subprocess, "run", mock.Mock(side_effect=FileNotFoundError("no git")))
        with pytest.raises(RuntimeError, match="could not execute git"):
            dr.is_linked_worktree(repo)
        assert len(alerts) == 1

        # :2041 git rev-parse fails
        monkeypatch.setattr(dr.subprocess, "run", lambda *_a, **_k: _completed(128, stderr="corrupt"))
        with pytest.raises(RuntimeError, match="git rev-parse"):
            dr.is_linked_worktree(repo)
        assert len(alerts) == 2

        # :2051 Path.resolve raises OSError
        monkeypatch.setattr(
            dr.subprocess,
            "run",
            lambda *_a, **_k: _completed(0, stdout=str(repo / ".git")),
        )
        monkeypatch.setattr(Path, "resolve", mock.Mock(side_effect=OSError("bad symlink")))
        with pytest.raises(OSError, match="bad symlink"):
            dr.is_linked_worktree(repo)
        assert "ERROR: worktree guard path resolution failed" in capsys.readouterr().err
        assert len(alerts) == 3

    def test_sites_2302_2402_worker_exception_alerts_and_main_exits_nonzero(
        self, tmp_path, monkeypatch, capsys, alerts
    ) -> None:
        main_repo = tmp_path / "main"
        (main_repo / ".git").mkdir(parents=True)
        argv = [
            "dependabot_review.py",
            "--fleet",
            "--workers",
            "2",
            "--main-repo",
            str(main_repo),
            "--no-run-log",
        ]
        with ExitStack() as stack:
            stack.enter_context(mock.patch.object(sys, "argv", argv))
            stack.enter_context(mock.patch.object(dr, "IN_FLIGHT_LEDGER", tmp_path / "in-flight.json"))
            stack.enter_context(mock.patch.object(dr, "guard_not_worktree"))
            stack.enter_context(mock.patch.object(dr, "_force_utf8_streams"))
            stack.enter_context(mock.patch.object(dr, "list_fleet_repos", return_value=["o/bad"]))
            stack.enter_context(mock.patch.object(dr, "repo_is_public", return_value=(True, "")))
            stack.enter_context(
                mock.patch.object(dr, "process_repo", side_effect=SystemExit("worker crashed"))
            )
            with pytest.raises(SystemExit) as exc:
                dr.main()
        assert exc.value.code == 2
        err = capsys.readouterr().err
        assert "ERROR: worker for o/bad raised: SystemExit: worker crashed" in err
        assert "ERROR: dependabot review finished with 1 errored item(s)" in err
        assert len(alerts) == 2
