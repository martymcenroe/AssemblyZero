"""Regression tests for Standard 0034 loud-failure fixes on remaining audit tools.

Covers all 49 sweep-ledger sites across six issues:
- #4650: tools/audit_deferred_scope.py (5 sites)
- #4652: tools/audit_fleet_auto_merge_readiness.py (8 sites)
- #4653: tools/audit_fleet_branch_protection.py (11 sites)
- #4654: tools/audit_fleet_rulesets.py (6 sites)
- #4655: tools/audit_fully_landed.py (10 sites)
- #4659: tools/audit_schedule_check.py (9 sites)
"""

from __future__ import annotations

import contextlib
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import requests

import tools.audit_deferred_scope as deferred_mod
import tools.audit_fleet_auto_merge_readiness as readiness_mod
import tools.audit_fleet_branch_protection as bp_mod
import tools.audit_fleet_rulesets as rulesets_mod
import tools.audit_fully_landed as landed_mod
import tools.audit_schedule_check as sched_mod


def _cp(returncode: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=["cmd"], returncode=returncode, stdout=stdout, stderr=stderr)


class _FakeResp:
    def __init__(self, status_code: int, text: str = "", json_payload: object = None, json_err: bool = False):
        self.status_code = status_code
        self.text = text
        self._json_payload = json_payload
        self._json_err = json_err

    def json(self) -> object:
        if self._json_err:
            raise ValueError("not json")
        return self._json_payload


# ---------------------------------------------------------------------------
# #4650: tools/audit_deferred_scope.py (5 sites)
# ---------------------------------------------------------------------------


class TestAuditDeferredScopeLoudFailure:
    """Loud-failure regression tests for tools/audit_deferred_scope.py (#4650)."""

    def test_208_fetch_corpus_raises_when_hitting_limit(self, monkeypatch, tmp_path):
        monkeypatch.setattr(deferred_mod, "CORPUS_CACHE", tmp_path / "corpus.json")
        monkeypatch.setattr(deferred_mod, "CORPUS_FETCH_LIMIT", 2)
        payload = json.dumps([
            {"number": 1, "title": "a", "state": "CLOSED", "body": "", "labels": []},
            {"number": 2, "title": "b", "state": "CLOSED", "body": "", "labels": []},
        ])
        monkeypatch.setattr(deferred_mod, "gh_with_backoff", lambda *_a, **_kw: _cp(0, payload))
        with pytest.raises(deferred_mod.AuditFailed, match="silently truncated"):
            deferred_mod.fetch_corpus(refresh=True)

    def test_288_fetch_state_index_raises_when_hitting_limit(self, monkeypatch, tmp_path):
        monkeypatch.setattr(deferred_mod, "STATE_INDEX_CACHE", tmp_path / "state.json")
        monkeypatch.setattr(deferred_mod, "STATE_INDEX_FETCH_LIMIT", 2)
        payload = json.dumps([
            {"number": 1, "state": "OPEN", "title": "a"},
            {"number": 2, "state": "CLOSED", "title": "b"},
        ])
        monkeypatch.setattr(deferred_mod, "gh_with_backoff", lambda *_a, **_kw: _cp(0, payload))
        with pytest.raises(deferred_mod.AuditFailed, match="silently truncated"):
            deferred_mod.fetch_state_index(refresh=True)

    def test_303_fetch_state_index_raises_on_malformed_item(self, monkeypatch, tmp_path):
        monkeypatch.setattr(deferred_mod, "STATE_INDEX_CACHE", tmp_path / "state.json")
        monkeypatch.setattr(deferred_mod, "STATE_INDEX_FETCH_LIMIT", 10)
        payload = json.dumps([{"number": "bad-id", "state": "OPEN", "title": "broken"}])
        monkeypatch.setattr(deferred_mod, "gh_with_backoff", lambda *_a, **_kw: _cp(0, payload))
        with pytest.raises(deferred_mod.AuditFailed, match="malformed state-index item"):
            deferred_mod.fetch_state_index(refresh=True)

    @pytest.mark.parametrize(
        "bad_json",
        [
            '{"summary": "missing is_deferral"}',
            '{"is_deferral": "yes", "summary": "wrong type"}',
            '{"is_deferral": true}',
            '{"is_deferral": true, "summary": 123}',
            '{"is_deferral": true, "summary": "ok", "new_repo_related": "nope"}',
            '{"is_deferral": true, "summary": "ok", "still_relevant": "maybe"}',
            '{"is_deferral": true, "summary": "ok", "rationale": 42}',
        ],
    )
    def test_656_classify_candidate_raises_on_missing_or_mistyped_keys(self, monkeypatch, bad_json):
        cand = deferred_mod.Candidate(
            issue_number=99,
            issue_title="sample",
            closed_at="2026-01-01",
            labels=[],
            keyword="deferred",
            location="body",
            context="deferred for later",
        )
        seat = SimpleNamespace(spec="test-seat")
        cache: dict = {}
        monkeypatch.setattr(deferred_mod, "_invoke_classifier", lambda *_a, **_kw: bad_json)
        with pytest.raises(deferred_mod.AuditFailed, match="key"):
            deferred_mod.classify_candidate(cand, [], cache, seat)
        assert cache == {}

    def test_770_main_utf8_console_failure_alerts_and_exits_1(self, monkeypatch, operator_alerts):
        source = Path(deferred_mod.__file__).read_text(encoding="utf-8")
        assert "except Exception:\n        pass" not in source

        def boom() -> None:
            raise OSError("console reconfigure failed")

        monkeypatch.setattr(sys, "argv", ["audit_deferred_scope.py", "--no-llm"])
        with patch("assemblyzero.core.utf8_console.install", side_effect=boom):
            rc = deferred_mod.main()
        assert rc == 1
        assert len(operator_alerts) == 1
        assert "console reconfigure failed" in operator_alerts[0]["cause"]


# ---------------------------------------------------------------------------
# #4652: tools/audit_fleet_auto_merge_readiness.py (8 sites)
# ---------------------------------------------------------------------------


class TestAuditFleetAutoMergeReadinessLoudFailure:
    """Loud-failure regression tests for tools/audit_fleet_auto_merge_readiness.py (#4652)."""

    def test_110_http_error_logs_error_and_fails_run(self, monkeypatch, tmp_path, capsys, operator_alerts):
        def raise_req(*_a, **_kw):
            raise requests.ConnectionError("dns failure")

        monkeypatch.setattr(readiness_mod.requests, "get", raise_req)
        monkeypatch.setattr(
            readiness_mod,
            "list_repos",
            lambda: [{"name": "repo-a", "defaultBranchRef": {"name": "main"}, "isArchived": False, "isFork": False}],
        )
        monkeypatch.setattr(
            readiness_mod,
            "classic_pat_session",
            lambda: contextlib.nullcontext("fake-pat"),
        )
        rc = readiness_mod.main(["--output", str(tmp_path / "out.tsv")])
        err = capsys.readouterr().err
        assert rc == 2
        assert "ERROR:" in err
        assert "dns failure" in err
        assert len(operator_alerts) == 1

    def test_114_undecodable_json_raises(self, monkeypatch):
        monkeypatch.setattr(
            readiness_mod.requests,
            "get",
            lambda *_a, **_kw: _FakeResp(200, text="<html>proxy</html>", json_err=True),
        )
        with pytest.raises(ValueError, match="undecodable JSON"):
            readiness_mod._api_get("https://api.github.com/test", "fake-pat")

    def test_128_list_repos_failure_alerts_and_exits_1(self, monkeypatch, capsys, operator_alerts):
        monkeypatch.setattr(readiness_mod.subprocess, "run", lambda *_a, **_kw: _cp(1, "", "auth expired"))
        with pytest.raises(SystemExit) as exc:
            readiness_mod.list_repos()
        assert exc.value.code == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "auth expired" in operator_alerts[0]["cause"]

    def test_186_no_default_branch_fails_run_with_alert(self, monkeypatch, tmp_path, capsys, operator_alerts):
        monkeypatch.setattr(
            readiness_mod,
            "list_repos",
            lambda: [{"name": "empty-repo", "defaultBranchRef": None, "isArchived": False, "isFork": False}],
        )
        monkeypatch.setattr(
            readiness_mod,
            "classic_pat_session",
            lambda: contextlib.nullcontext("fake-pat"),
        )
        rc = readiness_mod.main(["--output", str(tmp_path / "out.tsv")])
        err = capsys.readouterr().err
        assert rc == 2
        assert "no_default_branch" in err
        assert len(operator_alerts) == 1

    def test_193_check_failure_logs_error_and_fails_run(self, monkeypatch, tmp_path, capsys, operator_alerts):
        monkeypatch.setattr(
            readiness_mod,
            "list_repos",
            lambda: [{"name": "repo-a", "defaultBranchRef": {"name": "main"}, "isArchived": False, "isFork": False}],
        )
        monkeypatch.setattr(
            readiness_mod,
            "classic_pat_session",
            lambda: contextlib.nullcontext("fake-pat"),
        )
        monkeypatch.setattr(readiness_mod, "check_protection", lambda *_a: (None, "protection GET 503"))
        rc = readiness_mod.main(["--output", str(tmp_path / "out.tsv")])
        err = capsys.readouterr().err
        assert rc == 2
        assert "ERROR: repo-a: protection GET 503" in err
        assert len(operator_alerts) == 1

    def test_224_dependabot_secrets_error_recorded_and_reported_loudly(
        self, monkeypatch, capsys, operator_alerts
    ):
        monkeypatch.setattr(readiness_mod, "check_protection", lambda *_a: (True, None))
        monkeypatch.setattr(readiness_mod, "check_workflow", lambda *_a: (True, None))

        def fake_secrets(_repo: str, scope: str, _pat: str):
            if scope == "actions":
                return True, None
            return None, "dependabot/secrets GET 403"

        monkeypatch.setattr(readiness_mod, "check_secrets", fake_secrets)
        r = readiness_mod.audit_one(
            {"name": "repo-a", "defaultBranchRef": {"name": "main"}},
            "fake-pat",
        )
        err = capsys.readouterr().err
        assert r.verdict == "READY"
        assert r.dependabot_secrets_complete is None
        assert "dependabot/secrets GET 403" in r.informational_errors
        assert "ERROR: repo-a: dependabot/secrets GET 403" in err
        assert len(operator_alerts) == 1

    def test_285_unknown_only_verdicts_return_2_and_alert(self, monkeypatch, tmp_path, operator_alerts):
        monkeypatch.setattr(
            readiness_mod,
            "list_repos",
            lambda: [{"name": "repo-a", "defaultBranchRef": {"name": "main"}, "isArchived": False, "isFork": False}],
        )
        monkeypatch.setattr(
            readiness_mod,
            "classic_pat_session",
            lambda: contextlib.nullcontext("fake-pat"),
        )
        monkeypatch.setattr(
            readiness_mod,
            "audit_one",
            lambda *_a: readiness_mod.RepoReadiness(name="repo-a", default_branch="main", error="workflow GET 500"),
        )
        rc = readiness_mod.main(["--output", str(tmp_path / "out.tsv")])
        assert rc == 2
        assert len(operator_alerts) == 1
        assert "UNKNOWN=1" in operator_alerts[0]["cause"]

    def test_290_unhandled_exception_in_main_alerts_and_returns_1(self, monkeypatch, tmp_path, capsys, operator_alerts):
        monkeypatch.setattr(readiness_mod, "list_repos", lambda: (_ for _ in ()).throw(RuntimeError("json boom")))
        rc = readiness_mod.main(["--output", str(tmp_path / "out.tsv")])
        assert rc == 1
        assert "json boom" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "json boom" in operator_alerts[0]["cause"]


# ---------------------------------------------------------------------------
# #4653: tools/audit_fleet_branch_protection.py (11 sites)
# ---------------------------------------------------------------------------


class TestAuditFleetBranchProtectionLoudFailure:
    """Loud-failure regression tests for tools/audit_fleet_branch_protection.py (#4653)."""

    def test_130_list_repos_failure_alerts_and_exits_1(self, monkeypatch, capsys, operator_alerts):
        monkeypatch.setattr(bp_mod.subprocess, "run", lambda *_a, **_kw: _cp(1, "", "gh token invalid"))
        with pytest.raises(SystemExit) as exc:
            bp_mod.list_repos()
        assert exc.value.code == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "gh token invalid" in operator_alerts[0]["cause"]

    def test_132_list_repos_empty_stdout_raises(self, monkeypatch):
        monkeypatch.setattr(bp_mod.subprocess, "run", lambda *_a, **_kw: _cp(0, "", ""))
        with pytest.raises(RuntimeError, match="empty output"):
            bp_mod.list_repos()

    def test_145_network_error_logs_error_and_counts_as_failure(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ):
        def raise_req(*_a, **_kw):
            raise requests.Timeout("connect timed out")

        monkeypatch.setattr(bp_mod.requests, "get", raise_req)
        monkeypatch.setattr(
            bp_mod,
            "list_repos",
            lambda: [{"name": "repo-a", "defaultBranchRef": {"name": "main"}, "isArchived": False, "isFork": False}],
        )
        monkeypatch.setattr(bp_mod, "classic_pat_session", lambda: contextlib.nullcontext("fake-pat"))
        rc = bp_mod.main(["--output", str(tmp_path / "bp.tsv")])
        err = capsys.readouterr().err
        assert rc == 2
        assert "ERROR:" in err
        assert "connect timed out" in err
        assert len(operator_alerts) == 1

    def test_149_non_json_response_body_raises(self, monkeypatch):
        monkeypatch.setattr(
            bp_mod.requests,
            "get",
            lambda *_a, **_kw: _FakeResp(502, text="bad gateway", json_err=True),
        )
        with pytest.raises(ValueError, match="non-JSON body"):
            bp_mod._get("https://api.github.com/repos/u/r", "fake-pat")

    def test_186_no_default_branch_counted_as_failure(self, monkeypatch, tmp_path, operator_alerts):
        monkeypatch.setattr(
            bp_mod,
            "list_repos",
            lambda: [{"name": "empty-repo", "defaultBranchRef": None, "isArchived": False, "isFork": False}],
        )
        monkeypatch.setattr(bp_mod, "classic_pat_session", lambda: contextlib.nullcontext("fake-pat"))
        rc = bp_mod.main(["--output", str(tmp_path / "bp.tsv")])
        assert rc == 2
        assert len(operator_alerts) == 1
        assert "empty-repo[UNKNOWN]" in operator_alerts[0]["cause"]

    def test_201_fallback_branch_get_failure_sets_error(self, monkeypatch, capsys):
        repo = {"name": "repo-a", "defaultBranchRef": {"name": "main"}}

        def fake_get(url: str, _pat: str):
            if "/protection" in url:
                return 404, None
            return 500, None

        monkeypatch.setattr(bp_mod, "_get", fake_get)
        v = bp_mod.audit_one_repo(repo, "fake-pat")
        assert v.classification == "UNKNOWN"
        assert v.error == "branch fallback GET returned 500"
        assert "branch fallback GET returned 500" in capsys.readouterr().err

    def test_228_rulesets_get_failure_recorded_in_verdict(self, monkeypatch, capsys):
        repo = {"name": "repo-a", "defaultBranchRef": {"name": "main"}}

        def fake_get(url: str, _pat: str):
            if "/protection" in url:
                return 200, {
                    "required_pull_request_reviews": {"required_approving_review_count": 1},
                    "required_status_checks": {"contexts": ["ci"], "checks": []},
                    "enforce_admins": {"enabled": True},
                    "allow_force_pushes": {"enabled": False},
                }
            return 503, None

        monkeypatch.setattr(bp_mod, "_get", fake_get)
        v = bp_mod.audit_one_repo(repo, "fake-pat")
        assert v.classification == "UNKNOWN"
        assert v.error == "rulesets GET returned 503"
        assert "rulesets GET returned 503" in capsys.readouterr().err

    def test_255_requested_repos_not_found_exits_1_and_alerts(self, monkeypatch, tmp_path, capsys, operator_alerts):
        monkeypatch.setattr(
            bp_mod,
            "list_repos",
            lambda: [{"name": "repo-a", "defaultBranchRef": {"name": "main"}, "isArchived": False, "isFork": False}],
        )
        rc = bp_mod.main(["--repos", "repo-a,ghost-repo", "--output", str(tmp_path / "bp.tsv")])
        assert rc == 1
        assert "ERROR: requested repos not found" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "ghost-repo" in operator_alerts[0]["cause"]

    def test_295_unknown_verdicts_included_in_failing_set(self, monkeypatch, tmp_path, operator_alerts):
        monkeypatch.setattr(
            bp_mod,
            "list_repos",
            lambda: [{"name": "repo-a", "defaultBranchRef": {"name": "main"}, "isArchived": False, "isFork": False}],
        )
        monkeypatch.setattr(bp_mod, "classic_pat_session", lambda: contextlib.nullcontext("fake-pat"))
        monkeypatch.setattr(
            bp_mod,
            "audit_one_repo",
            lambda *_a: bp_mod.RepoVerdict(name="repo-a", classification="UNKNOWN", error="protection GET returned 500"),
        )
        rc = bp_mod.main(["--output", str(tmp_path / "bp.tsv")])
        assert rc == 2
        assert len(operator_alerts) == 1

    def test_301_policy_failures_emit_error_stderr_and_alert(self, monkeypatch, tmp_path, capsys, operator_alerts):
        monkeypatch.setattr(
            bp_mod,
            "list_repos",
            lambda: [{"name": "repo-a", "defaultBranchRef": {"name": "main"}, "isArchived": False, "isFork": False}],
        )
        monkeypatch.setattr(bp_mod, "classic_pat_session", lambda: contextlib.nullcontext("fake-pat"))
        monkeypatch.setattr(
            bp_mod,
            "audit_one_repo",
            lambda *_a: bp_mod.RepoVerdict(name="repo-a", classification="WEAK", failures=["enforce_admins=false"]),
        )
        rc = bp_mod.main(["--output", str(tmp_path / "bp.tsv")])
        err = capsys.readouterr().err
        assert rc == 2
        assert "ERROR:" in err
        assert "enforce_admins=false" in err
        assert len(operator_alerts) == 1

    def test_308_unhandled_exception_alerts_and_exits_1(self, monkeypatch, tmp_path, capsys, operator_alerts):
        monkeypatch.setattr(bp_mod, "list_repos", lambda: (_ for _ in ()).throw(RuntimeError("pat decrypt failed")))
        rc = bp_mod.main(["--output", str(tmp_path / "bp.tsv")])
        assert rc == 1
        assert "pat decrypt failed" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "pat decrypt failed" in operator_alerts[0]["cause"]


# ---------------------------------------------------------------------------
# #4654: tools/audit_fleet_rulesets.py (6 sites)
# ---------------------------------------------------------------------------


class TestAuditFleetRulesetsLoudFailure:
    """Loud-failure regression tests for tools/audit_fleet_rulesets.py (#4654)."""

    def test_187_list_user_repos_failure_emits_error_and_alerts(self, monkeypatch, capsys, operator_alerts):
        monkeypatch.setattr(rulesets_mod, "run_gh", lambda _args: (1, "", "rate limit hit"))
        with pytest.raises(SystemExit) as exc:
            rulesets_mod.list_user_repos()
        assert exc.value.code == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "rate limit hit" in operator_alerts[0]["cause"]

    def test_203_404_confirms_repo_exists_else_errors(self, monkeypatch):
        calls: list[list[str]] = []

        def fake_run_gh_missing(args: list[str]):
            calls.append(args)
            if args[1].endswith("/rulesets"):
                return 1, "", "HTTP 404: Not Found"
            return 1, "", "HTTP 404: Not Found"

        monkeypatch.setattr(rulesets_mod, "run_gh", fake_run_gh_missing)
        summaries, err = rulesets_mod.list_ruleset_summaries("missing-repo")
        assert summaries == []
        assert err is not None
        assert "repo check failed" in err
        assert len(calls) == 2

        def fake_run_gh_exists(args: list[str]):
            if args[1].endswith("/rulesets"):
                return 1, "", "HTTP 404: Not Found"
            return 0, '{"id": 1}', ""

        monkeypatch.setattr(rulesets_mod, "run_gh", fake_run_gh_exists)
        summaries_ok, err_ok = rulesets_mod.list_ruleset_summaries("existing-repo")
        assert summaries_ok == []
        assert err_ok is None

    def test_210_unexpected_payload_shape_returns_error(self, monkeypatch):
        monkeypatch.setattr(rulesets_mod, "run_gh", lambda _args: (0, '{"unexpected": true}', ""))
        summaries, err = rulesets_mod.list_ruleset_summaries("repo-a")
        assert summaries == []
        assert err is not None
        assert "dict" in err

    def test_272_listing_rulesets_error_logs_stderr_alerts_and_exits_1(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ):
        monkeypatch.setattr(
            rulesets_mod,
            "list_user_repos",
            lambda: [{"name": "repo-a", "defaultBranchRef": {"name": "main"}, "isArchived": False, "isFork": False}],
        )
        monkeypatch.setattr(
            rulesets_mod,
            "list_ruleset_summaries",
            lambda _name: ([], "gh rulesets list: 503"),
        )
        rc = rulesets_mod.main(["--output", str(tmp_path / "rs.tsv")])
        err = capsys.readouterr().err
        assert rc == 1
        assert "ERROR: repo-a: gh rulesets list: 503" in err
        assert len(operator_alerts) == 1

    def test_278_summary_missing_id_records_error(self, monkeypatch, capsys):
        monkeypatch.setattr(
            rulesets_mod,
            "list_ruleset_summaries",
            lambda _name: ([{"name": "broken"}], None),
        )
        v = rulesets_mod.audit_one({"name": "repo-a", "defaultBranchRef": {"name": "main"}})
        assert v.error is not None
        assert "missing id" in v.error
        assert "ERROR: repo-a:" in capsys.readouterr().err

    def test_356_any_repo_error_returns_1_and_alerts(self, monkeypatch, tmp_path, operator_alerts):
        monkeypatch.setattr(
            rulesets_mod,
            "list_user_repos",
            lambda: [{"name": "repo-a", "defaultBranchRef": {"name": "main"}, "isArchived": False, "isFork": False}],
        )
        monkeypatch.setattr(
            rulesets_mod,
            "audit_one",
            lambda _obj: rulesets_mod.RepoVerdict(name="repo-a", error="detail 500"),
        )
        rc = rulesets_mod.main(["--output", str(tmp_path / "rs.tsv")])
        assert rc == 1
        assert len(operator_alerts) == 1
        assert "detail 500" in operator_alerts[0]["cause"]


# ---------------------------------------------------------------------------
# #4655: tools/audit_fully_landed.py (10 sites)
# ---------------------------------------------------------------------------


def _mk_fake_root(tmp_path: Path) -> Path:
    repo = tmp_path / "repo-a"
    (repo / ".git").mkdir(parents=True)
    return tmp_path


class TestAuditFullyLandedLoudFailure:
    """Loud-failure regression tests for tools/audit_fully_landed.py (#4655)."""

    def test_42_command_timeout_raises_alerts_and_exits_1(self, monkeypatch, tmp_path, capsys, operator_alerts):
        root = _mk_fake_root(tmp_path)

        def timeout_run(*_a, **_kw):
            raise subprocess.TimeoutExpired(cmd=["git", "status"], timeout=15)

        monkeypatch.setattr(landed_mod.subprocess, "run", timeout_run)
        rc = landed_mod.main(["--root", str(root), "--no-throttle"])
        assert rc == 1
        assert "timed out" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_53_git_status_failure_fails_audit(self, monkeypatch, tmp_path, operator_alerts):
        root = _mk_fake_root(tmp_path)
        monkeypatch.setattr(
            landed_mod.subprocess,
            "run",
            lambda cmd, **_kw: _cp(128, "", "corrupt index") if cmd[:2] == ["git", "status"] else _cp(0, ""),
        )
        rc = landed_mod.main(["--root", str(root), "--no-throttle"])
        assert rc == 1
        assert len(operator_alerts) == 1
        assert "corrupt index" in operator_alerts[0]["cause"]

    def test_57_git_worktree_list_failure_fails_audit(self, monkeypatch, tmp_path, operator_alerts):
        root = _mk_fake_root(tmp_path)
        monkeypatch.setattr(
            landed_mod.subprocess,
            "run",
            lambda cmd, **_kw: _cp(1, "", "worktree boom") if cmd[:2] == ["git", "worktree"] else _cp(0, ""),
        )
        rc = landed_mod.main(["--root", str(root), "--no-throttle"])
        assert rc == 1
        assert len(operator_alerts) == 1
        assert "worktree boom" in operator_alerts[0]["cause"]

    def test_62_git_stash_list_failure_fails_audit(self, monkeypatch, tmp_path, operator_alerts):
        root = _mk_fake_root(tmp_path)
        monkeypatch.setattr(
            landed_mod.subprocess,
            "run",
            lambda cmd, **_kw: _cp(1, "", "stash boom") if cmd[:2] == ["git", "stash"] else _cp(0, ""),
        )
        rc = landed_mod.main(["--root", str(root), "--no-throttle"])
        assert rc == 1
        assert len(operator_alerts) == 1
        assert "stash boom" in operator_alerts[0]["cause"]

    def test_76_gh_pr_list_invalid_json_alerts_and_exits_1(self, monkeypatch, tmp_path, operator_alerts):
        root = _mk_fake_root(tmp_path)
        monkeypatch.setattr(
            landed_mod.subprocess,
            "run",
            lambda cmd, **_kw: _cp(0, "{not-json", "") if cmd[:2] == ["gh", "pr"] else _cp(0, ""),
        )
        rc = landed_mod.main(["--root", str(root), "--no-throttle"])
        assert rc == 1
        assert len(operator_alerts) == 1
        assert "not valid JSON" in operator_alerts[0]["cause"]

    def test_79_gh_pr_list_nonzero_alerts_and_exits_1(self, monkeypatch, tmp_path, operator_alerts):
        root = _mk_fake_root(tmp_path)
        monkeypatch.setattr(
            landed_mod.subprocess,
            "run",
            lambda cmd, **_kw: _cp(1, "", "gh auth required") if cmd[:2] == ["gh", "pr"] else _cp(0, ""),
        )
        rc = landed_mod.main(["--root", str(root), "--no-throttle"])
        assert rc == 1
        assert len(operator_alerts) == 1
        assert "gh auth required" in operator_alerts[0]["cause"]

    def test_85_git_fetch_failure_fails_audit(self, monkeypatch, tmp_path, operator_alerts):
        root = _mk_fake_root(tmp_path)

        def fake_run(cmd, **_kw):
            if cmd[:2] == ["gh", "pr"]:
                return _cp(0, "[]", "")
            if cmd[:2] == ["git", "fetch"]:
                return _cp(128, "", "could not read from remote")
            return _cp(0, "", "")

        monkeypatch.setattr(landed_mod.subprocess, "run", fake_run)
        rc = landed_mod.main(["--root", str(root), "--no-throttle"])
        assert rc == 1
        assert len(operator_alerts) == 1
        assert "could not read from remote" in operator_alerts[0]["cause"]

    def test_86_git_branch_failure_fails_audit(self, monkeypatch, tmp_path, operator_alerts):
        root = _mk_fake_root(tmp_path)

        def fake_run(cmd, **_kw):
            if cmd[:2] == ["gh", "pr"]:
                return _cp(0, "[]", "")
            if cmd[:2] == ["git", "branch"]:
                return _cp(128, "", "not a git repo")
            return _cp(0, "", "")

        monkeypatch.setattr(landed_mod.subprocess, "run", fake_run)
        rc = landed_mod.main(["--root", str(root), "--no-throttle"])
        assert rc == 1
        assert len(operator_alerts) == 1
        assert "not a git repo" in operator_alerts[0]["cause"]

    def test_88_git_status_sb_failure_fails_audit(self, monkeypatch, tmp_path, operator_alerts):
        root = _mk_fake_root(tmp_path)

        def fake_run(cmd, **_kw):
            if cmd[:2] == ["gh", "pr"]:
                return _cp(0, "[]", "")
            if cmd[:2] == ["git", "branch"]:
                return _cp(0, "main\n", "")
            if cmd == ["git", "status", "-sb"]:
                return _cp(128, "", "status -sb failed")
            return _cp(0, "", "")

        monkeypatch.setattr(landed_mod.subprocess, "run", fake_run)
        rc = landed_mod.main(["--root", str(root), "--no-throttle"])
        assert rc == 1
        assert len(operator_alerts) == 1
        assert "status -sb failed" in operator_alerts[0]["cause"]

    def test_96_git_rev_list_failure_fails_audit(self, monkeypatch, tmp_path, operator_alerts):
        root = _mk_fake_root(tmp_path)

        def fake_run(cmd, **_kw):
            if cmd[:2] == ["gh", "pr"]:
                return _cp(0, "[]", "")
            if cmd[:2] == ["git", "branch"]:
                return _cp(0, "feature-branch\n", "")
            if cmd[:2] == ["git", "rev-list"]:
                return _cp(128, "", "ambiguous argument origin/main")
            return _cp(0, "", "")

        monkeypatch.setattr(landed_mod.subprocess, "run", fake_run)
        rc = landed_mod.main(["--root", str(root), "--no-throttle"])
        assert rc == 1
        assert len(operator_alerts) == 1
        assert "ambiguous argument origin/main" in operator_alerts[0]["cause"]


# ---------------------------------------------------------------------------
# #4659: tools/audit_schedule_check.py (9 sites)
# ---------------------------------------------------------------------------


_SAMPLE_INDEX = """\
# Audit Index

## 5. Frequency Matrix

### 5.1 By Frequency

| Frequency | Audits |
|-----------|--------|
| **Weekly** | 0816 |
- [0816 - Sample](0816-audit-sample.md)

### 5.2 Calendar View
"""


class TestAuditScheduleCheckLoudFailure:
    """Loud-failure regression tests for tools/audit_schedule_check.py (#4659)."""

    def test_179_unparseable_audit_date_raises_with_file_and_row(self):
        doc = "## 5. Audit Record\n\n| Date | Auditor |\n|------|--------|\n| not-a-date | bot |\n"
        with pytest.raises(ValueError, match="0816-audit.md"):
            sched_mod.get_latest_audit_date(doc, source_name="0816-audit.md")

    def test_202_unreadable_audit_file_includes_exc_stderr_and_alerts(self, tmp_path, capsys, operator_alerts):
        missing = tmp_path / "does-not-exist.md"
        result = sched_mod.check_audit_schedule("0816", "weekly", missing, datetime(2026, 5, 1))
        assert result["status"] == "block"
        assert "FileNotFoundError" in result["reason"]
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_206_no_parseable_audit_date_blocks_and_alerts(self, tmp_path, capsys, operator_alerts):
        doc = tmp_path / "0816-audit-test.md"
        doc.write_text("# Audit\nNo audit record section here.\n", encoding="utf-8")
        result = sched_mod.check_audit_schedule("0816", "weekly", doc, datetime(2026, 5, 1))
        assert result["status"] == "block"
        assert "no parseable audit date" in result["reason"]
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_248_missing_docs_dir_exits_1_and_alerts(self, monkeypatch, tmp_path, capsys, operator_alerts):
        monkeypatch.chdir(tmp_path)
        rc = sched_mod.main()
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "docs/" in operator_alerts[0]["cause"]

    def test_254_missing_audit_index_exits_1_and_alerts(self, monkeypatch, tmp_path, capsys, operator_alerts):
        (tmp_path / "docs" / "audits").mkdir(parents=True)
        monkeypatch.chdir(tmp_path)
        rc = sched_mod.main()
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "audit index" in operator_alerts[0]["cause"]

    def test_260_unreadable_index_caught_by_main_alerts_and_exits_1(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ):
        audits = tmp_path / "docs" / "audits"
        audits.mkdir(parents=True)
        idx = audits / "0800-audit-index.md"
        idx.write_text(_SAMPLE_INDEX, encoding="utf-8")
        monkeypatch.chdir(tmp_path)

        orig_read_text = Path.read_text

        def bad_read_text(self: Path, *args, **kwargs):
            if self.name == "0800-audit-index.md":
                raise PermissionError("index locked")
            return orig_read_text(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", bad_read_text)
        rc = sched_mod.main()
        assert rc == 1
        assert "index locked" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "index locked" in operator_alerts[0]["cause"]

    def test_264_missing_frequency_table_exits_1_and_alerts(self, monkeypatch, tmp_path, capsys, operator_alerts):
        audits = tmp_path / "docs" / "audits"
        audits.mkdir(parents=True)
        (audits / "0800-audit-index.md").write_text("# Audit Index\nNo matrix.\n", encoding="utf-8")
        monkeypatch.chdir(tmp_path)
        rc = sched_mod.main()
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "frequency matrix" in operator_alerts[0]["cause"]

    def test_289_missing_scheduled_audit_file_emits_error_and_alerts(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ):
        audits = tmp_path / "docs" / "audits"
        audits.mkdir(parents=True)
        (audits / "0800-audit-index.md").write_text(_SAMPLE_INDEX, encoding="utf-8")
        monkeypatch.chdir(tmp_path)
        rc = sched_mod.main()
        err = capsys.readouterr().err
        assert rc == 1
        assert "ERROR: 0816: audit file not found" in err
        assert len(operator_alerts) == 1

    def test_348_overdue_audit_emits_error_stderr_and_alerts(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ):
        audits = tmp_path / "docs" / "audits"
        audits.mkdir(parents=True)
        (audits / "0800-audit-index.md").write_text(_SAMPLE_INDEX, encoding="utf-8")
        (audits / "0816-audit-sample.md").write_text(
            "## 5. Audit Record\n\n| Date | Auditor |\n|------|--------|\n| 2020-01-01 | bot |\n",
            encoding="utf-8",
        )
        monkeypatch.chdir(tmp_path)
        rc = sched_mod.main()
        err = capsys.readouterr().err
        assert rc == 1
        assert "OVERDUE" in err
        assert "ERROR: FAILED:" in err
        assert len(operator_alerts) == 1
