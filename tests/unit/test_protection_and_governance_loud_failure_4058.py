"""Standard 0034 loud-failure regression tests for protection audit & governance suite.

Covers all 49 live non-compliant sweep sites across two issues:
- #4058 tools/github_protection_audit.py (19 sites)
- #4115 tools/test_governance_system.py (30 live sites; 2 T09 sites retired by #4719)
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import github_protection_audit as gpa
import test_governance_system as tgs


def _completed(stdout: str = "", stderr: str = "", returncode: int = 0):
    return subprocess.CompletedProcess(
        args=[], returncode=returncode, stdout=stdout, stderr=stderr
    )


# ---------------------------------------------------------------------------
# #4058 tools/github_protection_audit.py (19 sites)
# ---------------------------------------------------------------------------


class TestGithubProtectionAuditLoudFailure:
    def test_site_95_gh_api_timeout_logs_stderr_and_returns_zero(
        self, monkeypatch, capsys
    ) -> None:
        monkeypatch.setattr(
            gpa.subprocess,
            "run",
            mock.Mock(side_effect=subprocess.TimeoutExpired(["gh"], 30)),
        )
        status, body = gpa.gh_api("GET", "/repos/o/r")
        assert status == 0
        assert "timed out" in str(body)
        assert "ERROR:" in capsys.readouterr().err

    def test_site_112_gh_api_unparseable_http_status_raises_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            gpa.subprocess,
            "run",
            lambda *_a, **_k: _completed(stdout="HTTP/2 NOTANINT\n\n{}", returncode=0),
        )
        with pytest.raises(ValueError, match="unparseable HTTP status line"):
            gpa.gh_api("GET", "/repos/o/r")
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_site_142_unclassified_999_classified_as_error(
        self, monkeypatch, capsys
    ) -> None:
        monkeypatch.setattr(
            gpa.subprocess,
            "run",
            lambda *_a, **_k: _completed(stderr="tls handshake failed", returncode=1),
        )
        status, _ = gpa.gh_api("GET", "/repos/o/r")
        assert status == 999
        assert gpa.classify_verdict("P01", "GET", status, "") == "ERROR"
        assert "ERROR:" in capsys.readouterr().err

    def test_site_162_gh_api_silent_timeout_logs_stderr(
        self, monkeypatch, capsys
    ) -> None:
        monkeypatch.setattr(
            gpa.subprocess,
            "run",
            mock.Mock(side_effect=subprocess.TimeoutExpired(["gh"], 30)),
        )
        status, _ = gpa.gh_api_silent("GET", "/repos/o/r")
        assert status == 0
        assert "ERROR:" in capsys.readouterr().err

    def test_site_176_gh_api_silent_unclassified_999_logs_stderr(
        self, monkeypatch, capsys
    ) -> None:
        monkeypatch.setattr(
            gpa.subprocess,
            "run",
            lambda *_a, **_k: _completed(stderr="connection reset", returncode=1),
        )
        status, _ = gpa.gh_api_silent("GET", "/repos/o/r")
        assert status == 999
        assert "ERROR:" in capsys.readouterr().err

    def test_site_204_detect_token_type_failure_logs_error_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            gpa.subprocess,
            "run",
            lambda *_a, **_k: _completed(stderr="not logged in", returncode=1),
        )
        assert gpa.detect_token_type() == "unknown"
        assert "ERROR: gh auth token failed" in capsys.readouterr().err
        assert operator_alerts

    def test_site_236_list_repos_failure_raises_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            gpa.subprocess,
            "run",
            mock.Mock(side_effect=FileNotFoundError("no gh")),
        )
        with pytest.raises(RuntimeError, match="gh repo list"):
            gpa.list_repos("demo")
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_site_515_wiki_probe_ls_remote_error_records_error_probe(
        self, monkeypatch, capsys
    ) -> None:
        monkeypatch.setattr(gpa, "PROBES", [])
        monkeypatch.setattr(
            gpa.subprocess,
            "run",
            mock.Mock(side_effect=subprocess.TimeoutExpired(["git"], 15)),
        )
        results = gpa.run_probes(["o/r"])
        p43 = [r for r in results if r.probe_id == "P43"]
        assert len(p43) == 1
        assert p43[0].verdict == "ERROR"
        assert "ERROR:" in capsys.readouterr().err

    def test_sites_768_776_782_802_808_audit_api_and_wiki_errors_recorded_as_error(
        self, monkeypatch, capsys
    ) -> None:
        # Case A: protection readable (200), but signatures (999), rulesets (500),
        # wiki ls-remote (Timeout), and repo API (500) all fail -> all ERROR.
        def fake_api(_method, endpoint):
            if endpoint.endswith("/protection"):
                return 200, {
                    "required_pull_request_reviews": {
                        "required_approving_review_count": 1,
                        "dismiss_stale_reviews": True,
                    },
                    "required_status_checks": {"contexts": ["ci"]},
                    "allow_force_pushes": {"enabled": False},
                    "allow_deletions": {"enabled": False},
                    "enforce_admins": {"enabled": True},
                }
            if endpoint.endswith("/required_signatures"):
                return 999, "boom"
            if endpoint.endswith("/rulesets"):
                return 500, "err"
            return 500, "repo err"

        monkeypatch.setattr(gpa, "gh_api_silent", fake_api)
        monkeypatch.setattr(
            gpa.subprocess,
            "run",
            mock.Mock(side_effect=subprocess.TimeoutExpired(["git"], 15)),
        )
        res = {c.check_id: c for c in gpa.run_audit(["o/r"])}
        assert res["A09"].status == "ERROR"
        assert res["A08"].status == "ERROR"
        assert res["A10"].status == "ERROR"

        # Case B: protection unreadable (999) + repo API fails (999) -> A01 ERROR & A10 ERROR
        monkeypatch.setattr(gpa, "gh_api_silent", lambda *_a: (999, "down"))
        monkeypatch.setattr(
            gpa.subprocess,
            "run",
            lambda *_a, **_k: _completed(stdout="", returncode=128),
        )
        res2 = {c.check_id: c for c in gpa.run_audit(["o/r"])}
        assert res2["A01"].status == "ERROR"
        assert res2["A10"].status == "ERROR"
        assert "ERROR:" in capsys.readouterr().err

    def test_sites_903_920_945_970_993_unreadable_hook_files_record_error(
        self, tmp_path, monkeypatch, capsys
    ) -> None:
        proj = tmp_path / "AssemblyZero"
        (proj / ".claude" / "hooks").mkdir(parents=True)
        files = [
            proj / ".claude" / "settings.json",
            proj / ".claude" / "hooks" / "secret-guard.sh",
            proj / ".claude" / "hooks" / "bash-gate.sh",
        ]
        home = tmp_path / "home"
        (home / ".claude").mkdir(parents=True)
        files.extend([
            home / ".claude" / "settings.json",
            home / ".claude" / "settings.local.json",
        ])
        for f in files:
            f.write_text("x", encoding="utf-8")

        monkeypatch.setattr(Path, "home", classmethod(lambda _cls: home))
        orig_read_text = Path.read_text

        def fail_targets(self, *a, **k):
            if self in files:
                raise PermissionError("denied")
            return orig_read_text(self, *a, **k)

        monkeypatch.setattr(Path, "read_text", fail_targets)
        checks = gpa.run_hook_verification(tmp_path)
        error_checks = [c for c in checks if c.status == "ERROR"]
        assert len(error_checks) == 5
        assert "ERROR:" in capsys.readouterr().err

    def test_site_1402_main_exits_one_and_alerts_on_errors_or_vulns(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(gpa, "detect_token_type", lambda: "fine-grained")
        monkeypatch.setattr(gpa, "list_repos", lambda _o: ["o/r"])
        monkeypatch.setattr(
            gpa,
            "run_probes",
            lambda _rs: [
                gpa.ProbeResult(
                    "P01", "o/r", "/repos/o/r", "GET", 0, "ERROR", "Recon", "T1", "timeout"
                )
            ],
        )
        monkeypatch.setattr(sys, "argv", ["github_protection_audit.py", "--probe", "--no-save"])
        rc = gpa.main()
        assert rc == 1
        assert "ERROR: GitHub protection audit failed" in capsys.readouterr().err
        assert operator_alerts


# ---------------------------------------------------------------------------
# #4115 tools/test_governance_system.py (30 live sites)
# ---------------------------------------------------------------------------


class TestGovernanceSystemLoudFailure:
    def test_sites_102_104_run_gh_timeout_and_missing_raise_and_alert(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            tgs.subprocess,
            "run",
            mock.Mock(side_effect=subprocess.TimeoutExpired(["gh"], 30)),
        )
        with pytest.raises(RuntimeError, match="timed out"):
            tgs.run_gh("api", "user")
        monkeypatch.setattr(
            tgs.subprocess,
            "run",
            mock.Mock(side_effect=FileNotFoundError("no gh")),
        )
        with pytest.raises(RuntimeError, match="gh CLI not found"):
            tgs.run_gh("api", "user")
        assert len(operator_alerts) == 2
        assert "ERROR:" in capsys.readouterr().err

    def test_sites_117_118_run_curl_errors_raise_and_alert(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            tgs.subprocess,
            "run",
            lambda *_a, **_k: _completed(stderr="could not resolve host", returncode=6),
        )
        with pytest.raises(RuntimeError, match="curl exited 6"):
            tgs.run_curl("https://example.invalid")

        monkeypatch.setattr(
            tgs.subprocess,
            "run",
            lambda *_a, **_k: _completed(stdout="malformed-single-line", returncode=0),
        )
        with pytest.raises(RuntimeError, match="malformed curl output"):
            tgs.run_curl("https://example.invalid")

        monkeypatch.setattr(
            tgs.subprocess,
            "run",
            mock.Mock(side_effect=FileNotFoundError("no curl")),
        )
        with pytest.raises(RuntimeError, match="curl failed"):
            tgs.run_curl("https://example.invalid")
        assert len(operator_alerts) == 3
        assert "ERROR:" in capsys.readouterr().err

    def test_site_132_get_all_repos_failure_raises_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(tgs, "run_gh", lambda *_a, **_k: (1, "auth required"))
        with pytest.raises(RuntimeError, match="gh repo list"):
            tgs.get_all_repos()
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_sites_151_159_165_issue_helpers_stderr_and_alert(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(tgs, "run_gh", lambda *_a, **_k: (1, "boom"))
        assert tgs.create_test_issue("o/r", "t") is None

        monkeypatch.setattr(tgs, "run_gh", lambda *_a, **_k: (0, "not/a/number"))
        assert tgs.create_test_issue("o/r", "t") is None

        monkeypatch.setattr(tgs, "run_gh", lambda *_a, **_k: (1, "close failed"))
        assert tgs.close_test_issue("o/r", 99) is False
        assert len(operator_alerts) == 3
        assert "ERROR:" in capsys.readouterr().err

    def test_sites_176_191_210_create_test_branch_alerts_and_cleans_up_on_put_fail(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        # SHA fail
        monkeypatch.setattr(tgs, "run_gh", lambda *_a, **_k: (1, "no main"))
        assert tgs.create_test_branch("o/r", "b1") is False

        # Branch create fail
        calls = iter([(0, "deadbeef"), (1, "ref exists")])
        monkeypatch.setattr(tgs, "run_gh", lambda *_a, **_k: next(calls))
        assert tgs.create_test_branch("o/r", "b2") is False

        # File PUT fail -> deletes created branch
        deleted: list[str] = []
        calls2 = iter([(0, "deadbeef"), (0, "{}"), (1, "put failed")])
        monkeypatch.setattr(tgs, "run_gh", lambda *_a, **_k: next(calls2))
        monkeypatch.setattr(tgs, "delete_test_branch", lambda _r, b: deleted.append(b) or True)
        assert tgs.create_test_branch("o/r", "b3") is False
        assert deleted == ["b3"]
        assert len(operator_alerts) == 3
        assert "ERROR:" in capsys.readouterr().err

    def test_sites_231_236_create_test_pr_errors_alert(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(tgs, "run_gh", lambda *_a, **_k: (1, "pr denied"))
        assert tgs.create_test_pr("o/r", "b", "t", "body") is None

        monkeypatch.setattr(tgs, "run_gh", lambda *_a, **_k: (0, "NaN"))
        assert tgs.create_test_pr("o/r", "b", "t", "body") is None
        assert len(operator_alerts) == 2
        assert "ERROR:" in capsys.readouterr().err

    def test_sites_248_263_285_294_wait_for_checks_loud_failures(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        # :248 SHA lookup fails -> raises RuntimeError
        monkeypatch.setattr(tgs, "run_gh", lambda *_a, **_k: (1, "not found"))
        with pytest.raises(RuntimeError, match="cannot get PR"):
            tgs.wait_for_checks("o/r", 5, max_wait=1)

        # :263 unparseable check-run JSON -> raises ValueError
        seq1 = iter([(0, "sha123"), (0, "{not-json")])
        monkeypatch.setattr(tgs, "run_gh", lambda *_a, **_k: next(seq1))
        with pytest.raises(ValueError, match="unparseable check-run JSON"):
            tgs.wait_for_checks("o/r", 5, max_wait=5)

        # :285 mergeable_state gh failure -> raises RuntimeError
        seq2 = iter([(0, "sha123"), (1, "no checks scope"), (1, "api 500")])
        monkeypatch.setattr(tgs, "run_gh", lambda *_a, **_k: next(seq2))
        with pytest.raises(RuntimeError, match="polling mergeable_state"):
            tgs.wait_for_checks("o/r", 5, max_wait=5)

        # :294 poll timeout -> stderr ERROR + alert
        monkeypatch.setattr(tgs, "run_gh", lambda *_a, **_k: (0, "sha123"))
        out = tgs.wait_for_checks("o/r", 5, max_wait=0)
        assert out["timeout"] is True
        assert len(operator_alerts) == 4
        assert "ERROR:" in capsys.readouterr().err

    def test_sites_299_302_cleanup_test_pr_reports_close_and_delete_failures(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(tgs, "run_gh", lambda *_a, **_k: (1, "api error"))
        assert tgs.cleanup_test_pr("o/r", 10, "b1") is False
        assert len(operator_alerts) == 2
        assert "ERROR:" in capsys.readouterr().err

    def test_sites_328_376_424_472_514_554_t01_to_t06_delete_branch_on_pr_create_fail(
        self, monkeypatch
    ) -> None:
        deleted: list[str] = []
        monkeypatch.setattr(tgs, "create_test_issue", lambda *_a: 77)
        monkeypatch.setattr(tgs, "close_test_issue", lambda *_a: True)
        monkeypatch.setattr(tgs, "create_test_branch", lambda *_a: True)
        monkeypatch.setattr(tgs, "create_test_pr", lambda *_a: None)
        monkeypatch.setattr(tgs, "delete_test_branch", lambda _r, b: deleted.append(b) or True)
        monkeypatch.setattr(tgs.time, "sleep", lambda _s: None)

        for fn in (
            tgs.test_happy_path,
            tgs.test_no_issue_ref,
            tgs.test_closed_issue_ref,
            tgs.test_naked_hash,
            tgs.test_empty_body,
            tgs.test_no_issue_exemption,
        ):
            res = fn("o/r")
            assert res.passed is False
        assert len(deleted) == 6

    def test_sites_735_745_audit_repo_protection_http_and_json_errors_alert(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        bad_http = mock.Mock(status_code=500, text="server error")
        monkeypatch.setattr(tgs.requests, "get", lambda *_a, **_k: bad_http)
        res1 = tgs.audit_repo_protection("o/r", "pat")
        assert res1[0].passed is False

        bad_json = mock.Mock(status_code=200, text="<html>")
        bad_json.json.side_effect = json.JSONDecodeError("bad", "<html>", 0)
        monkeypatch.setattr(tgs.requests, "get", lambda *_a, **_k: bad_json)
        res2 = tgs.audit_repo_protection("o/r", "pat")
        assert res2[0].passed is False

        assert len(operator_alerts) == 2
        assert "ERROR:" in capsys.readouterr().err

    def test_sites_983_992_996_main_and_cli_entry_alert_and_exit_nonzero(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        # :983 repo listing error
        monkeypatch.setattr(tgs, "get_all_repos", mock.Mock(side_effect=RuntimeError("list failed")))
        monkeypatch.setattr(sys, "argv", ["test_governance_system.py", "--mode", "audit"])
        with pytest.raises(SystemExit) as exc1:
            tgs.main()
        assert exc1.value.code == 1

        # :992 test failure summary alerts and exits 2
        monkeypatch.setattr(
            tgs,
            "run_local_tests",
            lambda *_a, **_k: [tgs.TestResult("T07", "health", "200", "500", False)],
        )
        monkeypatch.setattr(tgs, "write_report", lambda *_a: tmp_path / "r.md")
        monkeypatch.setattr(sys, "argv", ["test_governance_system.py", "--mode", "local", "--dry-run"])
        with pytest.raises(SystemExit) as exc2:
            tgs.main()
        assert exc2.value.code == 2

        # :996 unhandled exception via _cli_entry
        monkeypatch.setattr(tgs, "main", mock.Mock(side_effect=RuntimeError("unexpected boom")))
        with pytest.raises(SystemExit) as exc3:
            tgs._cli_entry()
        assert exc3.value.code == 1

        assert len(operator_alerts) == 2
        assert "ERROR:" in capsys.readouterr().err
