"""Regression tests for Standard 0034 loud-failure fixes on backfill tools.

Covers all 48 sweep-ledger sites across four issues:
- #4662: tools/backfill_assemblyzero_flag.py (22 sites)
- #4663: tools/backfill_canonical_labels.py (7 sites)
- #4664: tools/backfill_issue_audit.py (7 sites)
- #4665: tools/backfill_telemetry.py (12 sites)
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

import tools.backfill_assemblyzero_flag as flag_mod
import tools.backfill_canonical_labels as labels_mod
import tools.backfill_issue_audit as audit_mod
import tools.backfill_telemetry as telem_mod


def _cp(rc: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=["cmd"], returncode=rc, stdout=stdout, stderr=stderr)


def _mk_flag_repo(tmp_path: Path, name: str = "repo-a") -> Path:
    repo = tmp_path / name
    repo.mkdir(parents=True, exist_ok=True)
    (repo / ".unleashed.json").write_text('{"profile": "default"}\n', encoding="utf-8")
    return repo


# ---------------------------------------------------------------------------
# #4662: tools/backfill_assemblyzero_flag.py (22 sites)
# ---------------------------------------------------------------------------


class TestBackfillAssemblyZeroFlagLoudFailure:
    """Loud-failure regression tests for tools/backfill_assemblyzero_flag.py (#4662)."""

    def test_104_needs_flip_raises_on_corrupt_json(self, tmp_path):
        cfg = tmp_path / ".unleashed.json"
        cfg.write_text("{corrupt", encoding="utf-8")
        with pytest.raises(ValueError, match="cannot read or parse"):
            flag_mod.needs_flip(cfg)

    def test_129_discover_repos_raises_when_projects_root_missing(self, tmp_path):
        with pytest.raises(FileNotFoundError, match="Projects root does not exist"):
            flag_mod.discover_repos(tmp_path / "missing-root")

    def test_156_is_working_tree_clean_raises_on_git_error(self, monkeypatch, tmp_path):
        monkeypatch.setattr(flag_mod, "run", lambda *_a, **_kw: _cp(128, "", "fatal: corrupt repo"))
        with pytest.raises(RuntimeError, match="corrupt repo"):
            flag_mod.is_working_tree_clean(tmp_path)

    def test_171_is_config_json_clean_raises_on_git_error(self, monkeypatch, tmp_path):
        monkeypatch.setattr(flag_mod, "run", lambda *_a, **_kw: _cp(128, "", "bad index"))
        with pytest.raises(RuntimeError, match="bad index"):
            flag_mod.is_unleashed_json_clean(tmp_path)

    def test_179_current_branch_raises_on_rev_parse_error(self, monkeypatch, tmp_path):
        monkeypatch.setattr(flag_mod, "run", lambda *_a, **_kw: _cp(128, "", "not a git repo"))
        with pytest.raises(RuntimeError, match="not a git repo"):
            flag_mod.current_branch(tmp_path)

    def test_205_gh_owner_of_raises_on_remote_error(self, monkeypatch, tmp_path):
        monkeypatch.setattr(flag_mod, "run", lambda *_a, **_kw: _cp(2, "", "no such remote origin"))
        with pytest.raises(RuntimeError, match="no such remote origin"):
            flag_mod.gh_owner_of(tmp_path)

    def test_224_poll_mergeable_raises_on_gh_api_failure(self, monkeypatch):
        monkeypatch.setattr(flag_mod, "run", lambda *_a, **_kw: _cp(1, "", "502 bad gateway"))
        with pytest.raises(RuntimeError, match="502 bad gateway"):
            flag_mod.poll_mergeable("owner/repo-a", 12)

    def test_244_safety_precondition_failure_counts_as_error_and_exits_2(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ):
        _mk_flag_repo(tmp_path, "repo-a")
        monkeypatch.setattr(flag_mod, "PROJECTS_ROOT", tmp_path)
        monkeypatch.setattr(flag_mod, "is_safe_to_backfill", lambda _p: (False, "on feature branch"))
        rc = flag_mod.main(["--apply"])
        assert rc == 2
        assert "ERROR_UNSAFE" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    @pytest.mark.parametrize(
        "fail_cmd",
        [
            (["git", "checkout", "main"], "251"),
            (["git", "fetch", "origin"], "252"),
            (["git", "merge", "--ff-only", "origin/main"], "253"),
        ],
        ids=["251-checkout-main", "252-fetch-origin", "253-ff-only-merge"],
    )
    def test_251_252_253_sync_steps_stop_on_nonzero(self, monkeypatch, tmp_path, fail_cmd):
        target_cmd, _site = fail_cmd
        repo = _mk_flag_repo(tmp_path)
        monkeypatch.setattr(flag_mod, "is_safe_to_backfill", lambda _p: (True, ""))
        monkeypatch.setattr(flag_mod, "gh_owner_of", lambda _p: "owner/repo-a")

        def fake_run(cmd, **_kw):
            if cmd == target_cmd:
                return _cp(1, "", "sync failed")
            return _cp(0, "", "")

        monkeypatch.setattr(flag_mod, "run", fake_run)
        res = flag_mod.process_repo(repo, dry_run=False)
        assert res.status == "ERROR_SYNC"
        assert "sync failed" in res.detail

    def test_269_git_add_failure_stops_and_restores_file(self, monkeypatch, tmp_path):
        repo = _mk_flag_repo(tmp_path)
        original = (repo / ".unleashed.json").read_text(encoding="utf-8")
        monkeypatch.setattr(flag_mod, "is_safe_to_backfill", lambda _p: (True, ""))
        monkeypatch.setattr(flag_mod, "gh_owner_of", lambda _p: "owner/repo-a")

        def fake_run(cmd, **_kw):
            if cmd[:2] == ["git", "add"]:
                return _cp(128, "", "unable to create index.lock")
            return _cp(0, "", "")

        monkeypatch.setattr(flag_mod, "run", fake_run)
        res = flag_mod.process_repo(repo, dry_run=False)
        assert res.status == "ERROR_ADD"
        assert "index.lock" in res.detail
        assert (repo / ".unleashed.json").read_text(encoding="utf-8") == original

    def test_279_281_rollback_unstage_and_branch_delete_failures_reported(self, monkeypatch, tmp_path, capsys):
        repo = _mk_flag_repo(tmp_path)
        monkeypatch.setattr(flag_mod, "is_safe_to_backfill", lambda _p: (True, ""))
        monkeypatch.setattr(flag_mod, "gh_owner_of", lambda _p: "owner/repo-a")

        def fake_run(cmd, **_kw):
            if cmd[:2] == ["git", "commit"]:
                return _cp(1, "", "hook rejected")
            if cmd[:3] == ["git", "restore", "--staged"]:
                return _cp(1, "", "unstage failed")
            if cmd[:3] == ["git", "branch", "-d"]:
                return _cp(1, "", "branch delete failed")
            return _cp(0, "", "")

        monkeypatch.setattr(flag_mod, "run", fake_run)
        res = flag_mod.process_repo(repo, dry_run=False)
        err = capsys.readouterr().err
        assert res.status == "ERROR_COMMIT"
        assert "unstage failed" in res.detail
        assert "branch delete failed" in res.detail
        assert "ERROR:" in err

    def test_290_checkout_after_push_failure_reported(self, monkeypatch, tmp_path, capsys):
        repo = _mk_flag_repo(tmp_path)
        monkeypatch.setattr(flag_mod, "is_safe_to_backfill", lambda _p: (True, ""))
        monkeypatch.setattr(flag_mod, "gh_owner_of", lambda _p: "owner/repo-a")
        checkout_calls = {"n": 0}

        def fake_run(cmd, **_kw):
            if cmd[:2] == ["git", "push"]:
                return _cp(1, "", "rejected non-fast-forward")
            if cmd == ["git", "checkout", "main"]:
                checkout_calls["n"] += 1
                if checkout_calls["n"] == 2:
                    return _cp(1, "", "checkout main failed")
            return _cp(0, "", "")

        monkeypatch.setattr(flag_mod, "run", fake_run)
        res = flag_mod.process_repo(repo, dry_run=False)
        assert res.status == "ERROR_PUSH"
        assert "checkout main failed" in res.detail
        assert "ERROR:" in capsys.readouterr().err

    def test_306_empty_pr_create_stdout_raises(self, monkeypatch, tmp_path):
        repo = _mk_flag_repo(tmp_path)
        monkeypatch.setattr(flag_mod, "is_safe_to_backfill", lambda _p: (True, ""))
        monkeypatch.setattr(flag_mod, "gh_owner_of", lambda _p: "owner/repo-a")

        def fake_run(cmd, **_kw):
            if cmd[:3] == ["gh", "pr", "create"]:
                return _cp(0, "   \n", "")
            return _cp(0, "", "")

        monkeypatch.setattr(flag_mod, "run", fake_run)
        with pytest.raises(RuntimeError, match="empty stdout"):
            flag_mod.process_repo(repo, dry_run=False)

    def test_310_unparseable_pr_number_logs_stderr_and_alerts(self, monkeypatch, tmp_path, capsys, operator_alerts):
        repo = _mk_flag_repo(tmp_path)
        monkeypatch.setattr(flag_mod, "is_safe_to_backfill", lambda _p: (True, ""))
        monkeypatch.setattr(flag_mod, "gh_owner_of", lambda _p: "owner/repo-a")

        def fake_run(cmd, **_kw):
            if cmd[:3] == ["gh", "pr", "create"]:
                return _cp(0, "https://github.com/owner/repo-a/pull/not-a-num\n", "")
            return _cp(0, "", "")

        monkeypatch.setattr(flag_mod, "run", fake_run)
        res = flag_mod.process_repo(repo, dry_run=False)
        assert res.status == "ERROR_PR_PARSE"
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    @pytest.mark.parametrize(
        "fail_step",
        [
            (["git", "checkout", "main"], "327-post-merge-checkout"),
            (["git", "branch", "-d", flag_mod.BRANCH_NAME], "330-post-merge-branch-d"),
        ],
        ids=["327-checkout", "330-branch-delete"],
    )
    def test_327_330_post_merge_cleanup_failures_reported(self, monkeypatch, tmp_path, fail_step):
        target_cmd, _label = fail_step
        repo = _mk_flag_repo(tmp_path)
        monkeypatch.setattr(flag_mod, "is_safe_to_backfill", lambda _p: (True, ""))
        monkeypatch.setattr(flag_mod, "gh_owner_of", lambda _p: "owner/repo-a")
        monkeypatch.setattr(flag_mod, "poll_mergeable", lambda *_a: True)
        seen_merge = {"done": False}

        def fake_run(cmd, **_kw):
            if cmd[:3] == ["gh", "pr", "create"]:
                return _cp(0, "https://github.com/owner/repo-a/pull/42\n", "")
            if cmd[:3] == ["gh", "pr", "merge"]:
                seen_merge["done"] = True
                return _cp(0, "", "")
            if seen_merge["done"] and cmd == target_cmd:
                return _cp(1, "", "cleanup failed")
            return _cp(0, "", "")

        monkeypatch.setattr(flag_mod, "run", fake_run)
        res = flag_mod.process_repo(repo, dry_run=False)
        assert res.status == "ERROR_CLEANUP"
        assert "cleanup failed" in res.detail

    def test_352_missing_requested_repos_exits_1_and_alerts(self, monkeypatch, tmp_path, capsys, operator_alerts):
        _mk_flag_repo(tmp_path, "repo-a")
        monkeypatch.setattr(flag_mod, "PROJECTS_ROOT", tmp_path)
        rc = flag_mod.main(["--repos", "does-not-exist"])
        assert rc == 1
        assert "ERROR: requested repos not found" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_364_391_per_repo_errors_written_to_stderr_alert_and_exit_2(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ):
        _mk_flag_repo(tmp_path, "repo-a")
        monkeypatch.setattr(flag_mod, "PROJECTS_ROOT", tmp_path)
        monkeypatch.setattr(
            flag_mod,
            "process_repo",
            lambda *_a, **_kw: flag_mod.RepoResult("repo-a", "ERROR_PUSH", "push denied"),
        )
        rc = flag_mod.main(["--apply"])
        err = capsys.readouterr().err
        assert rc == 2
        assert "ERROR: repo-a: ERROR_PUSH: push denied" in err
        assert len(operator_alerts) == 1


# ---------------------------------------------------------------------------
# #4663: tools/backfill_canonical_labels.py (7 sites)
# ---------------------------------------------------------------------------


class TestBackfillCanonicalLabelsLoudFailure:
    """Loud-failure regression tests for tools/backfill_canonical_labels.py (#4663)."""

    def test_69_list_fleet_repos_fails_when_hitting_limit(self, monkeypatch):
        monkeypatch.setattr(labels_mod, "FLEET_REPO_LIMIT", 2)
        monkeypatch.setattr(
            labels_mod,
            "run",
            lambda *_a, **_kw: _cp(0, json.dumps([{"name": "a"}, {"name": "b"}]), ""),
        )
        with pytest.raises(RuntimeError, match="silently truncated"):
            labels_mod.list_fleet_repos()

    def test_76_list_fleet_repos_gh_error_alerts_and_exits_1_from_main(
        self, monkeypatch, capsys, operator_alerts
    ):
        monkeypatch.setattr(labels_mod, "run", lambda *_a, **_kw: _cp(1, "", "gh auth failed"))
        rc = labels_mod.main([])
        assert rc == 1
        assert "gh auth failed" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_81_list_fleet_repos_bad_json_alerts_and_exits_1_from_main(
        self, monkeypatch, capsys, operator_alerts
    ):
        monkeypatch.setattr(labels_mod, "run", lambda *_a, **_kw: _cp(0, "{bad json", ""))
        rc = labels_mod.main([])
        assert rc == 1
        assert "not valid JSON" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_94_get_existing_labels_raises_with_rc_and_stderr(self, monkeypatch):
        monkeypatch.setattr(labels_mod, "run", lambda *_a, **_kw: _cp(1, "", "404 not found"))
        with pytest.raises(RuntimeError, match="404 not found"):
            labels_mod.get_existing_labels("repo-a")

    def test_98_get_existing_labels_raises_on_invalid_json(self, monkeypatch):
        monkeypatch.setattr(labels_mod, "run", lambda *_a, **_kw: _cp(0, "{broken", ""))
        with pytest.raises(ValueError, match="not valid JSON"):
            labels_mod.get_existing_labels("repo-a")

    def test_137_label_create_failure_stderr_alerts_and_exits_2(
        self, monkeypatch, capsys, operator_alerts
    ):
        monkeypatch.setattr(labels_mod, "get_existing_labels", lambda _r: {})
        monkeypatch.setattr(labels_mod, "apply_label", lambda *_a: (False, "insufficient scope"))
        rc = labels_mod.main(["--repos", "repo-a", "--apply"])
        err = capsys.readouterr().err
        assert rc == 2
        assert "ERROR: repo-a:" in err
        assert "insufficient scope" in err
        assert len(operator_alerts) == 1

    def test_145_unreadable_labels_carries_cause_stderr_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ):
        monkeypatch.setattr(labels_mod, "run", lambda *_a, **_kw: _cp(1, "", "HTTP 503 service unavailable"))
        rc = labels_mod.main(["--repos", "repo-a"])
        err = capsys.readouterr().err
        assert rc == 2
        assert "HTTP 503 service unavailable" in err
        assert len(operator_alerts) == 1
        assert "HTTP 503" in operator_alerts[0]["cause"]


# ---------------------------------------------------------------------------
# #4664: tools/backfill_issue_audit.py (7 sites)
# ---------------------------------------------------------------------------


def _sample_issue() -> audit_mod.Issue:
    return audit_mod.Issue(
        number=7,
        title="Sample Issue",
        body="Body text",
        state="open",
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-01T00:00:00Z",
        closed_at=None,
        author="dev",
        labels=[],
        assignees=[],
        url="https://github.com/owner/repo/issues/7",
        comments_url="https://github.com/owner/repo/issues/7/comments",
    )


class TestBackfillIssueAuditLoudFailure:
    """Loud-failure regression tests for tools/backfill_issue_audit.py (#4664)."""

    def test_144_gh_auth_timeout_reports_real_cause_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ):
        def timeout(*_a, **_kw):
            raise subprocess.TimeoutExpired(cmd=["gh", "auth", "status"], timeout=30)

        monkeypatch.setattr(audit_mod, "run_gh_command", timeout)
        monkeypatch.setattr(sys, "argv", ["backfill_issue_audit.py", "--repo", "owner/repo"])
        rc = audit_mod.main()
        err = capsys.readouterr().err
        assert rc == 1
        assert "TimeoutExpired" in err
        assert len(operator_alerts) == 1

    def test_224_fetch_comments_nonzero_raises_runtime_error(self, monkeypatch):
        monkeypatch.setattr(audit_mod, "run_gh_command", lambda *_a, **_kw: _cp(1, "", "403 forbidden"))
        with pytest.raises(RuntimeError, match="403 forbidden"):
            audit_mod.fetch_comments("owner/repo", 7)

    def test_228_fetch_comments_invalid_json_raises_value_error(self, monkeypatch):
        monkeypatch.setattr(audit_mod, "run_gh_command", lambda *_a, **_kw: _cp(0, "{bad json", ""))
        with pytest.raises(ValueError, match="owner/repo#7"):
            audit_mod.fetch_comments("owner/repo", 7)

    def test_560_comment_fetch_failure_logs_stderr_and_alerts(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ):
        monkeypatch.setattr(
            audit_mod,
            "fetch_with_backoff",
            lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("api down")),
        )
        res = audit_mod.backfill_issue(_sample_issue(), "owner/repo", tmp_path, delay=0.0)
        assert res.status == "error"
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_581_write_audit_files_oserror_stops_run_and_alerts(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ):
        monkeypatch.setattr(audit_mod, "fetch_with_backoff", lambda *_a, **_kw: [])
        monkeypatch.setattr(
            audit_mod,
            "write_audit_files",
            lambda *_a, **_kw: (_ for _ in ()).throw(OSError("disk full")),
        )
        with pytest.raises(RuntimeError, match="disk full"):
            audit_mod.backfill_issue(_sample_issue(), "owner/repo", tmp_path, delay=0.0)
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_643_fetch_issues_failure_alerts_and_exits_1(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ):
        monkeypatch.setattr(audit_mod, "check_gh_auth", lambda: True)
        monkeypatch.setattr(
            audit_mod,
            "fetch_with_backoff",
            lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("repo not found")),
        )
        monkeypatch.setattr(
            sys,
            "argv",
            ["backfill_issue_audit.py", "--repo", "owner/repo", "--root", str(tmp_path)],
        )
        rc = audit_mod.main()
        assert rc == 1
        assert "repo not found" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_809_gh_unauthenticated_alerts_and_exits_1(self, monkeypatch, capsys, operator_alerts):
        monkeypatch.setattr(audit_mod, "check_gh_auth", lambda: False)
        monkeypatch.setattr(sys, "argv", ["backfill_issue_audit.py", "--repo", "owner/repo"])
        rc = audit_mod.main()
        assert rc == 1
        assert "not authenticated" in capsys.readouterr().err
        assert len(operator_alerts) == 1


# ---------------------------------------------------------------------------
# #4665: tools/backfill_telemetry.py (12 sites)
# ---------------------------------------------------------------------------


class TestBackfillTelemetryLoudFailure:
    """Loud-failure regression tests for tools/backfill_telemetry.py (#4665)."""

    def test_31_missing_usage_log_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError, match="usage log not found"):
            telem_mod.parse_usage_log(tmp_path / "missing.log")

    def test_40_malformed_usage_log_line_raises(self, tmp_path):
        log = tmp_path / "usage.log"
        log.write_text("only-two\tfields\n", encoding="utf-8")
        with pytest.raises(ValueError, match="malformed usage log line"):
            telem_mod.parse_usage_log(log)

    def test_61_invalid_usage_timestamp_raises(self, tmp_path):
        log = tmp_path / "usage.log"
        log.write_text("not-a-timestamp\tmode\t/work/repo-a\t1.0\n", encoding="utf-8")
        with pytest.raises(ValueError, match="invalid timestamp"):
            telem_mod.parse_usage_log(log)

    def test_74_missing_friction_logs_dir_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError, match="friction logs directory not found"):
            telem_mod.parse_friction_logs(tmp_path / "missing-friction")

    def test_85_corrupt_friction_log_line_raises(self, tmp_path):
        fdir = tmp_path / "friction"
        fdir.mkdir()
        (fdir / "friction-1.jsonl").write_text("{bad json\n", encoding="utf-8")
        with pytest.raises(ValueError, match="corrupt JSON in friction log"):
            telem_mod.parse_friction_logs(fdir)

    def test_108_invalid_friction_timestamp_raises(self, tmp_path):
        fdir = tmp_path / "friction"
        fdir.mkdir()
        (fdir / "friction-1.jsonl").write_text(json.dumps({"ts": "bad-ts"}) + "\n", encoding="utf-8")
        with pytest.raises(ValueError, match="invalid timestamp"):
            telem_mod.parse_friction_logs(fdir)

    def test_124_missing_workflow_logs_dir_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError, match="workflow logs directory not found"):
            telem_mod.parse_workflow_logs(tmp_path / "missing-wf")

    def test_135_corrupt_workflow_log_line_raises(self, tmp_path):
        wdir = tmp_path / "workflow"
        wdir.mkdir()
        (wdir / "run-1.jsonl").write_text("{corrupt\n", encoding="utf-8")
        with pytest.raises(ValueError, match="corrupt JSON in workflow log"):
            telem_mod.parse_workflow_logs(wdir)

    def test_167_invalid_workflow_timestamp_raises(self, tmp_path):
        wdir = tmp_path / "workflow"
        wdir.mkdir()
        (wdir / "run-1.jsonl").write_text(
            json.dumps({"timestamp": "not-iso", "verdict": "APPROVED"}) + "\n",
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="invalid timestamp"):
            telem_mod.parse_workflow_logs(wdir)

    def test_210_dynamo_client_unavailable_stderr_alerts_and_exits_1(
        self, monkeypatch, capsys, operator_alerts, temporary_projects_roots
    ):
        monkeypatch.setattr(telem_mod, "parse_usage_log", lambda _p: [])
        monkeypatch.setattr(telem_mod, "parse_friction_logs", lambda _p: [])
        monkeypatch.setattr(telem_mod, "parse_workflow_logs", lambda _p: [])
        monkeypatch.setattr(telem_mod, "_get_dynamo_client", lambda: None)
        rc = telem_mod.main(["--apply"])
        assert rc == 1
        assert "ERROR: Could not initialize DynamoDB client" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_219_put_item_failure_stderr_alerts_and_exits_1(
        self, monkeypatch, capsys, operator_alerts, temporary_projects_roots
    ):
        class _BadClient:
            def put_item(self, **_kw):
                raise RuntimeError("throttled")

        monkeypatch.setattr(
            telem_mod,
            "parse_usage_log",
            lambda _p: [{"event_type": "session.start", "timestamp": "2026-01-01T00:00:00Z", "repo": "repo-a"}],
        )
        monkeypatch.setattr(telem_mod, "parse_friction_logs", lambda _p: [])
        monkeypatch.setattr(telem_mod, "parse_workflow_logs", lambda _p: [])
        monkeypatch.setattr(telem_mod, "_get_dynamo_client", _BadClient)
        rc = telem_mod.main(["--apply"])
        assert rc == 1
        assert "throttled" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_228_unhandled_exception_in_main_alerts_and_exits_1(
        self, monkeypatch, capsys, operator_alerts
    ):
        monkeypatch.setattr(
            telem_mod,
            "parse_usage_log",
            lambda _p: (_ for _ in ()).throw(FileNotFoundError("no usage log")),
        )
        rc = telem_mod.main([])
        assert rc == 1
        assert "no usage log" in capsys.readouterr().err
        assert len(operator_alerts) == 1
