"""Standard 0034 loud-failure regression tests for the fleet-ops tools batch.

Covers all 62 non-compliant sweep sites across eight issues:
- #4051 tools/fix_gemini_ack.py (8 sites)
- #4053 tools/fleet_delete_pr_sentinel.py (8 sites)
- #4054 tools/fleet_remove_claude_key.py (7 sites)
- #4055 tools/fleet_set_delete_branch_on_merge.py (7 sites)
- #4056 tools/fleet_set_permission_mode.py (10 sites)
- #4057 tools/generate_dependabot_yml.py (8 sites)
- #4073 tools/land_staged_workflow.py (7 sites)
- #4077 tools/merge_sentinel_permissions_prs.py (7 sites)
"""

from __future__ import annotations

import base64
import json
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

import pytest
import requests

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import fix_gemini_ack as fga
import fleet_delete_pr_sentinel as fdps
import fleet_remove_claude_key as frck
import fleet_set_delete_branch_on_merge as fsdb
import fleet_set_permission_mode as fspm
import generate_dependabot_yml as gdy
import land_staged_workflow as lsw
import merge_sentinel_permissions_prs as mspp


def _mock_response(
    status_code: int = 200,
    json_data: object = None,
    text: str = "",
    headers: dict[str, str] | None = None,
) -> mock.Mock:
    resp = mock.Mock()
    resp.status_code = status_code
    resp.text = text
    resp.headers = headers or {}
    resp.json.return_value = json_data if json_data is not None else {}
    if status_code >= 400:
        err = requests.HTTPError(f"HTTP {status_code}")
        err.response = resp
        resp.raise_for_status.side_effect = err
    else:
        resp.raise_for_status = mock.Mock()
    return resp


@contextmanager
def _fake_pat_session(*_args, **_kwargs):
    yield "fake-pat-token"


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


# ---------------------------------------------------------------------------
# #4051 tools/fix_gemini_ack.py (8 sites)
# ---------------------------------------------------------------------------


class TestFixGeminiAckLoudFailure:
    def test_site_72_gh_auth_token_failure_logs_stderr_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        err = subprocess.CalledProcessError(1, ["gh", "auth", "token"], stderr="token expired")
        monkeypatch.setattr(fga.subprocess, "run", mock.Mock(side_effect=err))
        with pytest.raises(subprocess.CalledProcessError):
            fga._gh_token()
        assert "ERROR:" in capsys.readouterr().err
        assert "token expired" in operator_alerts[0]["cause"]

    def test_site_104_get_gemini_md_http_error_alerts_via_cli_entry(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(fga, "_gh_token", lambda: "tok")
        monkeypatch.setattr(fga.requests, "get", mock.Mock(return_value=_mock_response(500)))
        rc = fga._cli_entry(["--repo", "demo-repo"])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_site_120_discover_targets_http_error_alerts_via_cli_entry(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(fga, "_gh_token", lambda: "tok")
        monkeypatch.setattr(fga.requests, "get", mock.Mock(return_value=_mock_response(502)))
        rc = fga._cli_entry(["--fleet"])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_site_145_wait_mergeable_poll_error_alerts_and_raises(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(fga.requests, "get", mock.Mock(return_value=_mock_response(503)))
        with pytest.raises(requests.HTTPError):
            fga._wait_mergeable("demo-repo", "11", "tok")
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_site_150_wait_mergeable_timeout_raises_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        times = iter([0.0, 0.0, 9999.0])
        monkeypatch.setattr(fga.time, "time", lambda: next(times))
        monkeypatch.setattr(fga.time, "sleep", lambda _s: None)
        monkeypatch.setattr(
            fga.requests,
            "get",
            mock.Mock(return_value=_mock_response(200, {"mergeable_state": "blocked"})),
        )
        with pytest.raises(TimeoutError, match="blocked"):
            fga._wait_mergeable("demo-repo", "11", "tok")
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_site_192_pr_never_mergeable_counts_as_failure_and_exits_one(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(fga, "_gh_token", lambda: "tok")
        monkeypatch.setattr(fga, "get_gemini_md", lambda _r, _t: "## Session Initialization\nACK\n")

        def fake_run(cmd, cwd=None):
            if cmd[:3] == ["gh", "repo", "clone"]:
                target = Path(cmd[4])
                target.mkdir(parents=True, exist_ok=True)
                (target / "GEMINI.md").write_text("## Session Initialization\nACK\n", encoding="utf-8")
                return mock.Mock(stdout="", stderr="", returncode=0)
            if cmd[:3] == ["gh", "pr", "create"]:
                return mock.Mock(stdout="https://github.com/o/demo-repo/pull/7\n", stderr="", returncode=0)
            return mock.Mock(stdout="", stderr="", returncode=0)

        monkeypatch.setattr(fga, "_run", fake_run)
        monkeypatch.setattr(fga, "_wait_mergeable", lambda _r, _n, _t: "dirty")
        rc = fga.main(["--repo", "demo-repo", "--apply", "--merge"])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) >= 2

    def test_site_228_per_repo_failure_logs_stderr_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(fga, "_gh_token", lambda: "tok")
        monkeypatch.setattr(fga, "discover_targets", lambda _t: ["demo-repo"])
        monkeypatch.setattr(fga, "fix_repo", mock.Mock(side_effect=RuntimeError("clone failed")))
        rc = fga.main(["--fleet", "--apply"])
        assert rc == 1
        assert "ERROR: demo-repo: RuntimeError: clone failed" in capsys.readouterr().err
        assert any(a["where"] == "tools/fix_gemini_ack.py main" for a in operator_alerts)

    def test_site_235_failures_summary_alerts_operator(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(fga, "_gh_token", lambda: "tok")
        monkeypatch.setattr(fga, "discover_targets", lambda _t: ["repo-a", "repo-b"])
        monkeypatch.setattr(fga, "fix_repo", mock.Mock(side_effect=RuntimeError("boom")))
        rc = fga.main(["--fleet", "--apply"])
        assert rc == 1
        assert "ERROR: 2 failure(s)" in capsys.readouterr().err
        assert any("complete fleet GEMINI.md" in a["what"] for a in operator_alerts)


# ---------------------------------------------------------------------------
# #4053 tools/fleet_delete_pr_sentinel.py (8 sites)
# ---------------------------------------------------------------------------


class TestFleetDeletePrSentinelLoudFailure:
    def test_site_147_code_search_failure_logs_alerts_and_exits_one(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(fdps, "classic_pat_session", _fake_pat_session)
        monkeypatch.setattr(fdps, "discover_repos", mock.Mock(side_effect=requests.HTTPError("HTTP 500")))
        monkeypatch.setattr(sys, "argv", ["fleet_delete_pr_sentinel.py"])
        rc = fdps.main()
        assert rc == 1
        assert "ERROR: code-search discovery failed" in capsys.readouterr().err
        assert operator_alerts

    def test_site_362_pr_never_mergeable_counted_as_error_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(fdps, "get_file_info", lambda *_a: {"sha": "12345678abcd"})
        monkeypatch.setattr(fdps, "find_existing_deletion_pr", lambda *_a: None)
        monkeypatch.setattr(fdps, "create_issue", lambda *_a, **_k: 5)
        monkeypatch.setattr(fdps, "get_branch_head", lambda *_a: "headsha")
        monkeypatch.setattr(fdps, "create_branch", lambda *_a: None)
        monkeypatch.setattr(fdps, "delete_file_on_branch", lambda *_a, **_k: None)
        monkeypatch.setattr(fdps, "create_pr", lambda *_a, **_k: 9)
        monkeypatch.setattr(fdps, "wait_for_mergeable", lambda *_a, **_k: "blocked")
        out = fdps.process_repo("demo-repo", "pat", dry_run=False)
        assert "ERROR" in out
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_site_369_merge_failure_counted_as_error_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(fdps, "get_file_info", lambda *_a: {"sha": "12345678abcd"})
        monkeypatch.setattr(fdps, "find_existing_deletion_pr", lambda *_a: None)
        monkeypatch.setattr(fdps, "create_issue", lambda *_a, **_k: 5)
        monkeypatch.setattr(fdps, "get_branch_head", lambda *_a: "headsha")
        monkeypatch.setattr(fdps, "create_branch", lambda *_a: None)
        monkeypatch.setattr(fdps, "delete_file_on_branch", lambda *_a, **_k: None)
        monkeypatch.setattr(fdps, "create_pr", lambda *_a, **_k: 9)
        monkeypatch.setattr(fdps, "wait_for_mergeable", lambda *_a, **_k: "clean")
        monkeypatch.setattr(fdps, "merge_pr", mock.Mock(side_effect=requests.HTTPError("405")))
        out = fdps.process_repo("demo-repo", "pat", dry_run=False)
        assert "ERROR" in out
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_site_395_invalid_external_issue_ref_writes_stderr_error(
        self, monkeypatch, capsys
    ) -> None:
        monkeypatch.setattr(
            sys,
            "argv",
            ["fleet_delete_pr_sentinel.py", "--repos", "demo-repo", "--external-issue-ref", "badref"],
        )
        rc = fdps.main()
        assert rc == 1
        assert "ERROR: Invalid --external-issue-ref" in capsys.readouterr().err

    def test_site_414_over_safety_cap_writes_stderr_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(fdps, "classic_pat_session", _fake_pat_session)
        monkeypatch.setattr(
            fdps,
            "discover_repos",
            lambda _pat: [f"repo-{i}" for i in range(fdps.MAX_REPOS_PER_RUN + 1)],
        )
        monkeypatch.setattr(sys, "argv", ["fleet_delete_pr_sentinel.py"])
        rc = fdps.main()
        assert rc == 1
        assert "ERROR: Refusing:" in capsys.readouterr().err
        assert operator_alerts

    def test_site_428_per_repo_http_error_stderr_alerts_and_exits_one(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(fdps, "classic_pat_session", _fake_pat_session)
        err = requests.HTTPError("HTTP 500")
        err.response = _mock_response(500, text="server error")
        monkeypatch.setattr(fdps, "process_repo", mock.Mock(side_effect=err))
        monkeypatch.setattr(sys, "argv", ["fleet_delete_pr_sentinel.py", "--repos", "demo-repo"])
        rc = fdps.main()
        assert rc == 1
        assert "ERROR: demo-repo: ERROR" in capsys.readouterr().err
        assert operator_alerts

    def test_site_430_unexpected_per_repo_error_stderr_traceback_alerts_exits_one(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(fdps, "classic_pat_session", _fake_pat_session)
        monkeypatch.setattr(fdps, "process_repo", mock.Mock(side_effect=RuntimeError("boom")))
        monkeypatch.setattr(sys, "argv", ["fleet_delete_pr_sentinel.py", "--repos", "demo-repo"])
        rc = fdps.main()
        assert rc == 1
        err_text = capsys.readouterr().err
        assert "ERROR: demo-repo: UNEXPECTED ERROR" in err_text
        assert "Traceback" in err_text
        assert operator_alerts

    def test_site_441_errored_repos_return_exit_one_with_alert(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(fdps, "classic_pat_session", _fake_pat_session)
        monkeypatch.setattr(
            fdps,
            "process_repo",
            lambda *_a, **_k: "demo-repo: ERROR — merge blocked",
        )
        monkeypatch.setattr(sys, "argv", ["fleet_delete_pr_sentinel.py", "--repos", "demo-repo"])
        rc = fdps.main()
        assert rc == 1
        assert "ERROR: fleet_delete_pr_sentinel finished with 1 error(s)" in capsys.readouterr().err
        assert operator_alerts


# ---------------------------------------------------------------------------
# #4054 tools/fleet_remove_claude_key.py (7 sites)
# ---------------------------------------------------------------------------


class TestFleetRemoveClaudeKeyLoudFailure:
    def test_site_196_wait_for_mergeable_timeout_logs_stderr_and_alerts(
        self, capsys, operator_alerts
    ) -> None:
        def runner(cmd, *, timeout=0, input=None):
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"mergeable_state": "blocked"}), "")

        clock = iter([0.0, 1.0, 999.0]).__next__
        state = frck.wait_for_mergeable(
            runner, "demo-repo", 9, timeout_s=5, sleep=lambda _s: None, clock=clock
        )
        assert state == "timeout:blocked"
        assert "ERROR: demo-repo PR #9 timed out" in capsys.readouterr().err
        assert operator_alerts

    def test_site_205_missing_named_repo_is_error_and_exits_one(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        def runner(cmd, *, timeout=0, input=None):
            return subprocess.CompletedProcess(cmd, 1, "", "HTTP 404: Not Found")

        monkeypatch.setattr(frck, "run", runner)
        rc = frck.main(["--key", "effort", "--repos", "missing-repo"])
        assert rc == 1
        assert "ERROR: missing-repo: repo not found on origin" in capsys.readouterr().err
        assert operator_alerts

    def test_site_206_missing_default_branch_raises_and_alerts(
        self, operator_alerts
    ) -> None:
        def runner(cmd, *, timeout=0, input=None):
            return subprocess.CompletedProcess(cmd, 0, json.dumps({"name": "demo-repo"}), "")

        with pytest.raises(KeyError, match="default_branch"):
            frck.process_repo(runner, "demo-repo", apply=False, key="effort")
        assert operator_alerts

    def test_site_285_merge_not_landed_logs_stderr_and_alerts(
        self, capsys, operator_alerts
    ) -> None:
        cfg_json = json.dumps({"claude": {"effort": "max"}}) + "\n"
        call_num = {"pulls_get": 0}

        def runner(cmd, *, timeout=0, input=None):
            path = cmd[2]
            method = cmd[cmd.index("-X") + 1] if "-X" in cmd else "GET"
            if method == "GET" and path.endswith("/demo-repo"):
                return subprocess.CompletedProcess(cmd, 0, json.dumps({"default_branch": "main"}), "")
            if method == "GET" and "/contents/" in path:
                return subprocess.CompletedProcess(cmd, 0, json.dumps({"content": _b64(cfg_json), "sha": "s1"}), "")
            if method == "GET" and "pulls?state=open" in path:
                return subprocess.CompletedProcess(cmd, 0, "[]", "")
            if method == "POST" and path.endswith("/issues"):
                return subprocess.CompletedProcess(cmd, 0, json.dumps({"number": 3}), "")
            if method == "GET" and "/git/ref/heads/main" in path:
                return subprocess.CompletedProcess(cmd, 0, json.dumps({"object": {"sha": "a" * 40}}), "")
            if method == "POST" and path.endswith("/git/refs"):
                return subprocess.CompletedProcess(cmd, 0, "{}", "")
            if method == "PUT" and "/contents/" in path:
                return subprocess.CompletedProcess(cmd, 0, "{}", "")
            if method == "POST" and path.endswith("/pulls"):
                return subprocess.CompletedProcess(cmd, 0, json.dumps({"number": 4}), "")
            if method == "PUT" and path.endswith("/pulls/4/merge"):
                return subprocess.CompletedProcess(cmd, 0, "{}", "")
            if method == "GET" and path.endswith("/pulls/4"):
                call_num["pulls_get"] += 1
                if call_num["pulls_get"] == 1:
                    return subprocess.CompletedProcess(cmd, 0, json.dumps({"mergeable_state": "clean"}), "")
                return subprocess.CompletedProcess(cmd, 0, json.dumps({"merged": False}), "")
            raise AssertionError(f"unexpected call {method} {path}")

        outcome = frck.process_repo(runner, "demo-repo", apply=True, key="effort")
        assert outcome.startswith("STUCK:")
        assert "ERROR: demo-repo: STUCK:" in capsys.readouterr().err
        assert operator_alerts

    def test_site_303_empty_repos_argument_alerts_and_returns_two(
        self, capsys, operator_alerts
    ) -> None:
        rc = frck.main(["--key", "effort", "--repos", " , "])
        assert rc == 2
        assert "ERROR: no repos given" in capsys.readouterr().err
        assert operator_alerts

    def test_site_314_gh_failure_mid_cycle_logs_stderr_alerts_and_exits_one(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            frck,
            "process_repo",
            mock.Mock(side_effect=frck.GhError("gh api POST repos/o/demo/git/refs failed: 500")),
        )
        rc = frck.main(["--key", "effort", "--repos", "demo-repo", "--apply"])
        assert rc == 1
        assert "ERROR: demo-repo failed during sweep" in capsys.readouterr().err
        assert operator_alerts

    def test_site_328_unhandled_timeout_caught_by_cli_entry_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            frck,
            "process_repo",
            mock.Mock(side_effect=subprocess.TimeoutExpired(["gh"], 60)),
        )
        rc = frck._cli_entry(["--key", "effort", "--repos", "demo-repo"])
        assert rc == 1
        assert "ERROR: Unhandled exception in fleet_remove_claude_key" in capsys.readouterr().err
        assert operator_alerts


# ---------------------------------------------------------------------------
# #4055 tools/fleet_set_delete_branch_on_merge.py (7 sites)
# ---------------------------------------------------------------------------


class TestFleetSetDeleteBranchOnMergeLoudFailure:
    def test_site_189_get_setting_http_error_logs_stderr_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(fsdb, "get_setting", mock.Mock(side_effect=requests.HTTPError("500")))
        status, _detail = fsdb.process_repo(
            {"full_name": "o/demo", "archived": False, "delete_branch_on_merge": None},
            "pat",
            dry_run=False,
        )
        assert status == "error"
        assert "ERROR: o/demo: GET failed" in capsys.readouterr().err
        assert operator_alerts

    def test_site_192_not_found_repo_alerts_and_exits_three(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(fsdb, "classic_pat_session", _fake_pat_session)
        monkeypatch.setattr(
            fsdb,
            "_request_with_retry",
            lambda _m, url, _p, **_k: (
                _mock_response(200, {"login": "tester"})
                if url.endswith("/user")
                else _mock_response(404)
            ),
        )
        rc = fsdb.main(["--repos", "missing-repo"])
        assert rc == 3
        assert "ERROR: martymcenroe/missing-repo: GET returned 404" in capsys.readouterr().err
        assert operator_alerts

    def test_site_199_patch_failure_logs_stderr_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        err = requests.HTTPError("403")
        err.response = _mock_response(403)
        monkeypatch.setattr(fsdb, "set_setting", mock.Mock(side_effect=err))
        status, _detail = fsdb.process_repo(
            {"full_name": "o/demo", "archived": False, "delete_branch_on_merge": False},
            "pat",
            dry_run=False,
        )
        assert status == "permission_denied"
        assert "ERROR: o/demo: 403" in capsys.readouterr().err
        assert operator_alerts

    def test_site_222_auth_preflight_failure_logs_stderr_alerts_exits_one(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(fsdb, "classic_pat_session", _fake_pat_session)
        monkeypatch.setattr(fsdb, "_request_with_retry", lambda *_a, **_k: _mock_response(401, text="bad token"))
        rc = fsdb.main([])
        assert rc == 1
        assert "ERROR: pre-flight /user check failed" in capsys.readouterr().err
        assert operator_alerts

    def test_site_236_repo_discovery_failure_logs_stderr_alerts_exits_two(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(fsdb, "classic_pat_session", _fake_pat_session)
        monkeypatch.setattr(fsdb, "_request_with_retry", lambda *_a, **_k: _mock_response(200, {"login": "tester"}))
        monkeypatch.setattr(fsdb, "list_owned_repos", mock.Mock(side_effect=RuntimeError("API down")))
        rc = fsdb.main([])
        assert rc == 2
        assert "ERROR: discovery failed" in capsys.readouterr().err
        assert operator_alerts

    def test_site_247_unexpected_per_repo_error_logs_stderr_alerts_exits_three(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(fsdb, "classic_pat_session", _fake_pat_session)
        monkeypatch.setattr(fsdb, "_request_with_retry", lambda *_a, **_k: _mock_response(200, {"login": "tester"}))
        monkeypatch.setattr(fsdb, "process_repo", mock.Mock(side_effect=ValueError("bad json")))
        rc = fsdb.main(["--repos", "demo-repo"])
        assert rc == 3
        assert "ERROR: martymcenroe/demo-repo: UNEXPECTED ValueError" in capsys.readouterr().err
        assert operator_alerts

    def test_site_268_unhandled_pat_error_alerts_via_cli_entry(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(fsdb, "classic_pat_session", mock.Mock(side_effect=RuntimeError("gpg failed")))
        rc = fsdb._cli_entry([])
        assert rc == 1
        assert "ERROR: Unhandled exception in fleet_set_delete_branch_on_merge" in capsys.readouterr().err
        assert operator_alerts


# ---------------------------------------------------------------------------
# #4056 tools/fleet_set_permission_mode.py (10 sites)
# ---------------------------------------------------------------------------


class TestFleetSetPermissionModeLoudFailure:
    def test_site_130_code_search_failure_alerts_via_cli_entry(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(fspm, "classic_pat_session", _fake_pat_session)
        monkeypatch.setattr(fspm.requests, "get", mock.Mock(return_value=_mock_response(500)))
        rc = fspm._cli_entry([])
        assert rc == 1
        assert "ERROR: Unhandled exception in fleet_set_permission_mode" in capsys.readouterr().err
        assert operator_alerts

    def test_site_131_code_search_paginates_and_raises_on_incomplete_results(
        self, monkeypatch, operator_alerts
    ) -> None:
        page1 = {
            "incomplete_results": False,
            "items": [{"repository": {"full_name": f"martymcenroe/r{i}"}} for i in range(100)],
        }
        page2 = {
            "incomplete_results": False,
            "items": [{"repository": {"full_name": "martymcenroe/r100"}}],
        }
        monkeypatch.setattr(
            fspm.requests,
            "get",
            mock.Mock(side_effect=[_mock_response(200, page1), _mock_response(200, page2)]),
        )
        repos = fspm.discover_repos("pat")
        assert len(repos) == 101

        monkeypatch.setattr(
            fspm.requests,
            "get",
            mock.Mock(return_value=_mock_response(200, {"incomplete_results": True, "items": []})),
        )
        with pytest.raises(RuntimeError, match="incomplete_results"):
            fspm.discover_repos("pat")
        assert operator_alerts

    def test_site_171_already_set_raises_and_alerts_on_malformed_json(
        self, operator_alerts
    ) -> None:
        with pytest.raises(json.JSONDecodeError):
            fspm.already_set(_b64("{broken json"))
        assert operator_alerts

    def test_site_312_malformed_file_at_compute_time_counted_as_error(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(fspm, "get_file_info", lambda *_a: {"content": _b64("{}"), "sha": "12345678"})
        monkeypatch.setattr(fspm, "already_set", lambda _c: False)
        monkeypatch.setattr(fspm, "find_existing_pr", lambda *_a: None)
        monkeypatch.setattr(
            fspm,
            "compute_new_content",
            mock.Mock(side_effect=json.JSONDecodeError("bad", "{", 1)),
        )
        out = fspm.process_repo("demo-repo", "pat", dry_run=False)
        assert "ERROR" in out
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_site_347_pr_never_mergeable_counted_as_error_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(fspm, "get_file_info", lambda *_a: {"content": _b64("{}"), "sha": "12345678"})
        monkeypatch.setattr(fspm, "already_set", lambda _c: False)
        monkeypatch.setattr(fspm, "find_existing_pr", lambda *_a: None)
        monkeypatch.setattr(fspm, "create_issue", lambda *_a, **_k: 2)
        monkeypatch.setattr(fspm, "get_branch_head", lambda *_a: "sha")
        monkeypatch.setattr(fspm, "create_branch", lambda *_a: None)
        monkeypatch.setattr(fspm, "put_file_on_branch", lambda *_a, **_k: None)
        monkeypatch.setattr(fspm, "create_pr", lambda *_a, **_k: 8)
        monkeypatch.setattr(fspm, "wait_for_mergeable", lambda *_a: "dirty")
        out = fspm.process_repo("demo-repo", "pat", dry_run=False)
        assert "ERROR" in out
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_site_355_merge_failure_counted_as_error_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(fspm, "get_file_info", lambda *_a: {"content": _b64("{}"), "sha": "12345678"})
        monkeypatch.setattr(fspm, "already_set", lambda _c: False)
        monkeypatch.setattr(fspm, "find_existing_pr", lambda *_a: None)
        monkeypatch.setattr(fspm, "create_issue", lambda *_a, **_k: 2)
        monkeypatch.setattr(fspm, "get_branch_head", lambda *_a: "sha")
        monkeypatch.setattr(fspm, "create_branch", lambda *_a: None)
        monkeypatch.setattr(fspm, "put_file_on_branch", lambda *_a, **_k: None)
        monkeypatch.setattr(fspm, "create_pr", lambda *_a, **_k: 8)
        monkeypatch.setattr(fspm, "wait_for_mergeable", lambda *_a: "clean")
        monkeypatch.setattr(fspm, "merge_pr", mock.Mock(side_effect=requests.HTTPError("405")))
        out = fspm.process_repo("demo-repo", "pat", dry_run=False)
        assert "ERROR" in out
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_site_384_safety_cap_writes_stderr_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(fspm, "classic_pat_session", _fake_pat_session)
        monkeypatch.setattr(
            fspm,
            "discover_repos",
            lambda _pat: [f"repo-{i}" for i in range(fspm.MAX_REPOS_PER_RUN + 1)],
        )
        rc = fspm.main([])
        assert rc == 1
        assert "ERROR: Refusing:" in capsys.readouterr().err
        assert operator_alerts

    def test_site_391_per_repo_http_error_stderr_alerts_exits_one(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(fspm, "classic_pat_session", _fake_pat_session)
        err = requests.HTTPError("HTTP 500")
        err.response = _mock_response(500, text="boom")
        monkeypatch.setattr(fspm, "process_repo", mock.Mock(side_effect=err))
        rc = fspm.main(["--repos", "demo-repo"])
        assert rc == 1
        assert "ERROR: demo-repo: ERROR" in capsys.readouterr().err
        assert operator_alerts

    def test_site_393_per_repo_unexpected_exception_stderr_alerts_exits_one(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(fspm, "classic_pat_session", _fake_pat_session)
        monkeypatch.setattr(fspm, "process_repo", mock.Mock(side_effect=RuntimeError("crash")))
        rc = fspm.main(["--repos", "demo-repo"])
        assert rc == 1
        assert "ERROR: demo-repo: UNEXPECTED ERROR" in capsys.readouterr().err
        assert operator_alerts

    def test_site_405_summary_errors_exit_one_and_alert(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(fspm, "classic_pat_session", _fake_pat_session)
        monkeypatch.setattr(fspm, "process_repo", lambda *_a: "demo-repo: ERROR -- failed")
        rc = fspm.main(["--repos", "demo-repo"])
        assert rc == 1
        assert "ERROR: fleet_set_permission_mode finished with 1 error(s)" in capsys.readouterr().err
        assert operator_alerts


# ---------------------------------------------------------------------------
# #4057 tools/generate_dependabot_yml.py (8 sites)
# ---------------------------------------------------------------------------


class TestGenerateDependabotYmlLoudFailure:
    def test_site_309_gh_repo_list_failure_alerts_and_exits(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            gdy.subprocess,
            "run",
            mock.Mock(return_value=subprocess.CompletedProcess(["gh"], 1, "", "auth fail")),
        )
        with pytest.raises(SystemExit):
            gdy.list_fleet_repos("tester")
        assert "ERROR: Failed to list fleet repos" in capsys.readouterr().err
        assert operator_alerts

    def test_site_310_empty_gh_output_raises_and_alerts(
        self, monkeypatch, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            gdy.subprocess,
            "run",
            mock.Mock(return_value=subprocess.CompletedProcess(["gh"], 0, "  \n", "")),
        )
        with pytest.raises(RuntimeError, match="empty stdout"):
            gdy.list_fleet_repos("tester")
        assert operator_alerts

    def test_site_384_pr_never_mergeable_stderr_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(gdy, "get_repo_info", lambda *_a: gdy.RepoInfo("main", True))
        monkeypatch.setattr(gdy, "file_exists_on_branch", lambda *_a: False)
        monkeypatch.setattr(gdy, "find_existing_backfill_pr", lambda *_a: None)
        monkeypatch.setattr(gdy, "detect_ecosystems_via_api", lambda *_a: [("github-actions", "ga")])
        monkeypatch.setattr(gdy, "create_issue", lambda *_a: 3)
        monkeypatch.setattr(gdy, "get_branch_head", lambda *_a: "sha")
        monkeypatch.setattr(gdy, "create_branch", lambda *_a: None)
        monkeypatch.setattr(gdy, "put_new_file_on_branch", lambda *_a: None)
        monkeypatch.setattr(gdy, "create_pr", lambda *_a: 10)
        monkeypatch.setattr(gdy, "wait_for_mergeable", lambda *_a, **_k: "blocked")
        res = gdy.process_repo("demo-repo", "pat", apply=True)
        assert res.ok is False
        assert "ERROR: demo-repo:" in capsys.readouterr().err
        assert operator_alerts

    def test_site_395_merge_failure_stderr_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(gdy, "get_repo_info", lambda *_a: gdy.RepoInfo("main", True))
        monkeypatch.setattr(gdy, "file_exists_on_branch", lambda *_a: False)
        monkeypatch.setattr(gdy, "find_existing_backfill_pr", lambda *_a: None)
        monkeypatch.setattr(gdy, "detect_ecosystems_via_api", lambda *_a: [("github-actions", "ga")])
        monkeypatch.setattr(gdy, "create_issue", lambda *_a: 3)
        monkeypatch.setattr(gdy, "get_branch_head", lambda *_a: "sha")
        monkeypatch.setattr(gdy, "create_branch", lambda *_a: None)
        monkeypatch.setattr(gdy, "put_new_file_on_branch", lambda *_a: None)
        monkeypatch.setattr(gdy, "create_pr", lambda *_a: 10)
        monkeypatch.setattr(gdy, "wait_for_mergeable", lambda *_a, **_k: "clean")
        monkeypatch.setattr(gdy, "merge_pr", mock.Mock(side_effect=requests.HTTPError("405")))
        res = gdy.process_repo("demo-repo", "pat", apply=True)
        assert res.ok is False
        assert "ERROR: demo-repo:" in capsys.readouterr().err
        assert operator_alerts

    def test_site_450_more_targets_than_cap_exits_two_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(gdy, "classic_pat_session", _fake_pat_session)
        monkeypatch.setattr(
            gdy,
            "list_fleet_repos",
            lambda _u: [f"repo-{i}" for i in range(gdy.MAX_REPOS_PER_RUN + 2)],
        )
        monkeypatch.setattr(
            gdy,
            "process_repo",
            lambda name, *_a: gdy.BackfillResult(repo=name, status="ok", ok=True),
        )
        rc = gdy.main(["--fleet"])
        assert rc == 2
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_site_469_per_repo_request_exception_stderr_alerts_exits_two(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(gdy, "classic_pat_session", _fake_pat_session)
        monkeypatch.setattr(gdy, "process_repo", mock.Mock(side_effect=requests.ConnectionError("net")))
        rc = gdy.main(["--repo", "martymcenroe/demo-repo"])
        assert rc == 2
        assert "ERROR: demo-repo: ConnectionError" in capsys.readouterr().err
        assert operator_alerts

    def test_site_485_errors_summary_alerts_operator(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(gdy, "classic_pat_session", _fake_pat_session)
        monkeypatch.setattr(
            gdy,
            "process_repo",
            lambda name, *_a: gdy.BackfillResult(repo=name, status="failed", ok=False),
        )
        rc = gdy.main(["--repo", "martymcenroe/demo-repo"])
        assert rc == 2
        assert "ERROR: generate_dependabot_yml finished with 1 errored repo(s)" in capsys.readouterr().err
        assert operator_alerts

    def test_site_490_non_request_exception_alerts_via_cli_entry(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(gdy, "classic_pat_session", _fake_pat_session)
        monkeypatch.setattr(gdy, "process_repo", mock.Mock(side_effect=KeyError("default_branch")))
        rc = gdy._cli_entry(["--repo", "martymcenroe/demo-repo"])
        assert rc == 1
        assert "ERROR: Unhandled exception in generate_dependabot_yml" in capsys.readouterr().err
        assert operator_alerts


# ---------------------------------------------------------------------------
# #4073 tools/land_staged_workflow.py (7 sites)
# ---------------------------------------------------------------------------


class TestLandStagedWorkflowLoudFailure:
    @staticmethod
    def _cfg():
        return lsw.parse_args(
            [
                "--repo",
                "demo-repo",
                "--issue",
                "42",
                "--staged",
                "docs/ci/tests.yml",
                "--workflow",
                ".github/workflows/tests.yml",
            ]
        )

    def test_site_137_missing_staged_file_alerts_before_exiting(
        self, monkeypatch, operator_alerts
    ) -> None:
        monkeypatch.setattr(lsw, "get_file", lambda *_a: None)
        with pytest.raises(SystemExit, match="not found"):
            lsw.read_staged("pat", self._cfg())
        assert operator_alerts

    def test_site_181_existing_branch_verified_rejects_diverged_reuses_ahead(
        self, monkeypatch, operator_alerts
    ) -> None:
        cfg = self._cfg()
        monkeypatch.setattr(
            lsw.requests,
            "post",
            mock.Mock(return_value=_mock_response(422, text="Reference already exists")),
        )
        monkeypatch.setattr(
            lsw.requests,
            "get",
            mock.Mock(return_value=_mock_response(200, {"status": "diverged"})),
        )
        with pytest.raises(RuntimeError, match="diverged"):
            lsw.ensure_branch("pat", cfg, "a" * 40)
        assert operator_alerts

        monkeypatch.setattr(
            lsw.requests,
            "get",
            mock.Mock(return_value=_mock_response(200, {"status": "ahead"})),
        )
        lsw.ensure_branch("pat", cfg, "a" * 40)

    def test_site_294_missing_workflow_name_aborts_before_writes_and_alerts(
        self, monkeypatch, operator_alerts
    ) -> None:
        ensure_spy = mock.Mock()
        monkeypatch.setattr(lsw, "get_file", lambda *_a: None)
        monkeypatch.setattr(lsw, "read_staged", lambda *_a: "on:\n  pull_request:\n")
        monkeypatch.setattr(lsw, "ensure_branch", ensure_spy)
        with pytest.raises(SystemExit, match="name:"):
            lsw.main(
                [
                    "--repo",
                    "demo-repo",
                    "--issue",
                    "42",
                    "--staged",
                    "docs/ci/tests.yml",
                    "--workflow",
                    ".github/workflows/tests.yml",
                ],
                session=_fake_pat_session,
            )
        ensure_spy.assert_not_called()
        assert operator_alerts

    def test_site_330_no_run_report_wait_alerts_and_returns_false(
        self, capsys, operator_alerts
    ) -> None:
        ok = lsw.report_wait(lsw.WaitResult("no_run"), self._cfg(), "tests", 9, "o/demo-repo")
        assert ok is False
        assert "did not START" in capsys.readouterr().err
        assert operator_alerts

    def test_site_351_pr_never_mergeable_alerts_and_exits_one(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(lsw, "get_file", lambda *_a: None)
        monkeypatch.setattr(lsw, "read_staged", lambda *_a: "name: tests\non:\n  pull_request:\n")
        monkeypatch.setattr(lsw, "main_sha", lambda *_a: "a" * 40)
        monkeypatch.setattr(lsw, "ensure_branch", lambda *_a: None)
        monkeypatch.setattr(lsw, "put_workflow", lambda *_a: True)
        monkeypatch.setattr(lsw, "delete_staged", lambda *_a: None)
        monkeypatch.setattr(lsw, "open_pr", lambda *_a: 12)
        monkeypatch.setattr(lsw, "head_sha", lambda *_a: "b" * 40)
        monkeypatch.setattr(lsw, "wait_for_workflow", lambda *_a: lsw.WaitResult("success", "https://x"))
        monkeypatch.setattr(lsw, "wait_mergeable", lambda *_a: False)
        rc = lsw.main(
            [
                "--repo",
                "demo-repo",
                "--issue",
                "42",
                "--staged",
                "docs/ci/tests.yml",
                "--workflow",
                ".github/workflows/tests.yml",
            ],
            session=_fake_pat_session,
        )
        assert rc == 1
        assert "ERROR: PR #12 did not reach a mergeable state" in capsys.readouterr().err
        assert operator_alerts

    def test_site_371_delete_branch_422_raises_and_alerts_while_204_and_404_succeed(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        cfg = self._cfg()
        monkeypatch.setattr(lsw.requests, "delete", mock.Mock(return_value=_mock_response(204)))
        lsw.delete_branch("pat", cfg)
        monkeypatch.setattr(lsw.requests, "delete", mock.Mock(return_value=_mock_response(404)))
        lsw.delete_branch("pat", cfg)

        monkeypatch.setattr(
            lsw.requests,
            "delete",
            mock.Mock(return_value=_mock_response(422, text="Reference cannot be deleted")),
        )
        with pytest.raises(requests.HTTPError):
            lsw.delete_branch("pat", cfg)
        assert "ERROR: failed deleting remote branch" in capsys.readouterr().err
        assert operator_alerts

    def test_site_466_red_workflow_alerts_and_returns_false(
        self, capsys, operator_alerts
    ) -> None:
        ok = lsw.report_wait(lsw.WaitResult("failure", "https://x"), self._cfg(), "tests", 9, "o/demo-repo")
        assert ok is False
        assert "concluded `failure`" in capsys.readouterr().err
        assert operator_alerts


# ---------------------------------------------------------------------------
# #4077 tools/merge_sentinel_permissions_prs.py (7 sites)
# ---------------------------------------------------------------------------


class TestMergeSentinelPermissionsPrsLoudFailure:
    def test_site_73_search_at_limit_raises_alerts_and_exits_one(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        fake_prs = [
            {"repository": {"nameWithOwner": f"o/r{i}"}, "number": i + 1, "title": "t"}
            for i in range(mspp.SEARCH_LIMIT)
        ]
        monkeypatch.setattr(
            mspp.subprocess,
            "run",
            mock.Mock(return_value=subprocess.CompletedProcess(["gh"], 0, json.dumps(fake_prs), "")),
        )
        rc = mspp.main([])
        assert rc == 1
        assert "ERROR: gh search prs returned 100 PRs" in capsys.readouterr().err
        assert operator_alerts

    def test_site_81_gh_search_failure_raises_alerts_and_exits_one(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            mspp.subprocess,
            "run",
            mock.Mock(return_value=subprocess.CompletedProcess(["gh"], 1, "", "rate limit")),
        )
        rc = mspp.main([])
        assert rc == 1
        assert "ERROR: gh search prs failed" in capsys.readouterr().err
        assert operator_alerts

    def test_site_86_invalid_search_json_raises_alerts_and_exits_one(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            mspp.subprocess,
            "run",
            mock.Mock(return_value=subprocess.CompletedProcess(["gh"], 0, "not-json", "")),
        )
        rc = mspp.main([])
        assert rc == 1
        assert "ERROR: gh search prs returned invalid JSON" in capsys.readouterr().err
        assert operator_alerts

    def test_site_150_disable_enforce_admins_failure_stderr_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(mspp, "_disable_enforce_admins", lambda *_a: (False, "HTTP 403"))
        res = mspp.merge_pr("o/demo", 7, "pat")
        assert res.success is False
        assert res.protection_restored is True
        assert "ERROR: o/demo #7: Failed to disable enforce_admins" in capsys.readouterr().err
        assert operator_alerts

    def test_site_160_merge_failure_stderr_alerts_and_restores_protection(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(mspp, "_disable_enforce_admins", lambda *_a: (True, "disabled"))
        monkeypatch.setattr(mspp, "_merge_pr_rest", lambda *_a: (False, "HTTP 405"))
        enable_spy = mock.Mock(return_value=(True, "restored"))
        monkeypatch.setattr(mspp, "_enable_enforce_admins", enable_spy)
        res = mspp.merge_pr("o/demo", 7, "pat")
        assert res.success is False
        assert res.protection_restored is True
        enable_spy.assert_called_once()
        assert "ERROR: o/demo #7: Merge failed" in capsys.readouterr().err
        assert operator_alerts

    def test_site_165_unrestored_enforce_admins_alerts_and_stops_batch(
        self, monkeypatch, capsys, operator_alerts, tmp_path
    ) -> None:
        prs = [
            {"repository": {"nameWithOwner": "o/first"}, "number": 1, "title": "t1"},
            {"repository": {"nameWithOwner": "o/second"}, "number": 2, "title": "t2"},
        ]
        monkeypatch.setattr(mspp, "find_open_prs", lambda: prs)
        monkeypatch.setattr(mspp, "classic_pat_session", _fake_pat_session)
        monkeypatch.setattr(mspp, "write_report", lambda _r: tmp_path / "report.md")

        calls: list[str] = []

        def fake_disable(repo, pat):
            calls.append(repo)
            return (True, "disabled")

        monkeypatch.setattr(mspp, "_disable_enforce_admins", fake_disable)
        monkeypatch.setattr(mspp, "_merge_pr_rest", lambda *_a: (True, "merged"))
        monkeypatch.setattr(mspp, "_enable_enforce_admins", lambda *_a: (False, "HTTP 500"))
        rc = mspp.main(["--apply"])
        assert rc == 2
        assert calls == ["o/first"]
        err_text = capsys.readouterr().err
        assert "CRITICAL: enforce_admins NOT restored" in err_text
        assert "ERROR: Stopping batch immediately" in err_text
        assert operator_alerts

    def test_site_297_malformed_search_record_raises_and_alerts(
        self, operator_alerts
    ) -> None:
        with pytest.raises(ValueError, match="malformed PR search record"):
            mspp._extract_pr_target({"repository": {}, "number": 0})
        assert operator_alerts
