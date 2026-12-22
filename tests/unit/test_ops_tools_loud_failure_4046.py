"""Standard 0034 loud-failure regression tests for ops tools batch.

Covers all 33 sweep sites across four tools:
- #4046 tools/enable_dependabot.py (12 sites)
- #4082 tools/modernize_dependencies.py (7 sites)
- #4103 tools/sentinel_migrate.py (8 sites)
- #4104 tools/speedrun_archive.py (6 sites)
"""

from __future__ import annotations

import csv
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
import requests

TOOLS_DIR = Path(__file__).resolve().parents[2] / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import enable_dependabot
import modernize_dependencies
import sentinel_migrate
import speedrun_archive

from assemblyzero.speedrun.archive import RestoreRefused, VerifyResult


def _resp(status_code: int = 200, *, text: str = "", json_data: object = None) -> mock.MagicMock:
    r = mock.MagicMock()
    r.status_code = status_code
    r.text = text
    r.json.return_value = {} if json_data is None else json_data
    return r


@contextmanager
def _fake_pat_session(*_args: object, **_kwargs: object):
    yield "fake-pat-token"


def _write_outlier_csv(path: Path, repos: list[str]) -> Path:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["repo", "review_count", "strict", "contexts", "app_ids", "enforce_admins"])
        for repo in repos:
            writer.writerow([repo, "1", "false", "issue-reference", "15368", "true"])
    return path


OUTLIER_PROTECTION = {
    "required_status_checks": {
        "strict": False,
        "contexts": ["issue-reference"],
        "checks": [{"context": "issue-reference", "app_id": 15368}],
    },
    "enforce_admins": {"enabled": True},
    "required_pull_request_reviews": {
        "dismiss_stale_reviews": False,
        "require_code_owner_reviews": False,
        "required_approving_review_count": 1,
    },
    "restrictions": None,
}


# ---------------------------------------------------------------------------
# #4046 tools/enable_dependabot.py (12 sites)
# ---------------------------------------------------------------------------


class TestEnableDependabotLoudFailure:
    @pytest.fixture(autouse=True)
    def _no_retry_sleep(self, monkeypatch) -> None:
        monkeypatch.setattr(enable_dependabot.time, "sleep", lambda _s: None)

    def test_enable_dependabot_112_get_non_200_alerts_and_logs_stderr(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            enable_dependabot.requests, "get", mock.Mock(return_value=_resp(404, text="not found"))
        )
        res = enable_dependabot.enable_dependabot_for_repo("owner", "repo", "pat", apply=True)
        assert res.ok is False
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_enable_dependabot_120_get_request_exception_alerts_and_logs_stderr(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            enable_dependabot.requests,
            "get",
            mock.Mock(side_effect=requests.ConnectionError("dns failed")),
        )
        res = enable_dependabot.enable_dependabot_for_repo("owner", "repo", "pat", apply=True)
        assert res.ok is False
        err = capsys.readouterr().err
        assert "ERROR:" in err
        assert "ConnectionError" in err
        assert operator_alerts

    def test_enable_dependabot_146_patch_non_2xx_stops_before_puts_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            enable_dependabot.requests,
            "get",
            mock.Mock(return_value=_resp(
                200, json_data={"security_and_analysis": {}, "private": False},
            )),
        )
        monkeypatch.setattr(
            enable_dependabot.requests,
            "patch",
            mock.Mock(return_value=_resp(403, text="forbidden")),
        )
        put_mock = mock.Mock()
        monkeypatch.setattr(enable_dependabot.requests, "put", put_mock)

        res = enable_dependabot.enable_dependabot_for_repo("owner", "repo", "pat", apply=True)
        assert res.ok is False
        put_mock.assert_not_called()
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_enable_dependabot_151_patch_request_exception_stops_before_puts_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            enable_dependabot.requests,
            "get",
            mock.Mock(return_value=_resp(
                200, json_data={"security_and_analysis": {}, "private": False},
            )),
        )
        monkeypatch.setattr(
            enable_dependabot.requests,
            "patch",
            mock.Mock(side_effect=requests.Timeout("patch timed out")),
        )
        put_mock = mock.Mock()
        monkeypatch.setattr(enable_dependabot.requests, "put", put_mock)

        res = enable_dependabot.enable_dependabot_for_repo("owner", "repo", "pat", apply=True)
        assert res.ok is False
        put_mock.assert_not_called()
        err = capsys.readouterr().err
        assert "ERROR:" in err
        assert "Timeout" in err
        assert operator_alerts

    def test_enable_dependabot_169_put_alerts_non_204_stops_before_fixes_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            enable_dependabot.requests,
            "get",
            mock.Mock(return_value=_resp(
                200, json_data={"security_and_analysis": {}, "private": False},
            )),
        )
        monkeypatch.setattr(
            enable_dependabot.requests, "patch", mock.Mock(return_value=_resp(200))
        )
        put_mock = mock.Mock(return_value=_resp(500, text="server boom"))
        monkeypatch.setattr(enable_dependabot.requests, "put", put_mock)

        res = enable_dependabot.enable_dependabot_for_repo("owner", "repo", "pat", apply=True)
        assert res.ok is False
        assert put_mock.call_count == 1 + len(enable_dependabot._TRANSIENT_RETRY_DELAYS_S)
        assert all(
            c.args[0].endswith("/vulnerability-alerts") for c in put_mock.call_args_list
        )
        assert "PUT automated-security-fixes" not in res.actions
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_enable_dependabot_172_put_alerts_request_exception_stops_before_fixes_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            enable_dependabot.requests,
            "get",
            mock.Mock(return_value=_resp(
                200, json_data={"security_and_analysis": {}, "private": False},
            )),
        )
        monkeypatch.setattr(
            enable_dependabot.requests, "patch", mock.Mock(return_value=_resp(200))
        )
        put_mock = mock.Mock(side_effect=requests.ConnectionError("reset"))
        monkeypatch.setattr(enable_dependabot.requests, "put", put_mock)

        res = enable_dependabot.enable_dependabot_for_repo("owner", "repo", "pat", apply=True)
        assert res.ok is False
        assert put_mock.call_count == 1 + len(enable_dependabot._TRANSIENT_RETRY_DELAYS_S)
        assert all(
            c.args[0].endswith("/vulnerability-alerts") for c in put_mock.call_args_list
        )
        assert "PUT automated-security-fixes" not in res.actions
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_enable_dependabot_186_put_fixes_non_204_logs_stderr_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            enable_dependabot.requests,
            "get",
            mock.Mock(return_value=_resp(
                200, json_data={"security_and_analysis": {}, "private": False},
            )),
        )
        monkeypatch.setattr(
            enable_dependabot.requests, "patch", mock.Mock(return_value=_resp(200))
        )
        put_mock = mock.Mock(side_effect=[_resp(204), _resp(422, text="unprocessable")])
        monkeypatch.setattr(enable_dependabot.requests, "put", put_mock)

        res = enable_dependabot.enable_dependabot_for_repo("owner", "repo", "pat", apply=True)
        assert res.ok is False
        assert put_mock.call_count == 2
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_enable_dependabot_189_put_fixes_request_exception_logs_stderr_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            enable_dependabot.requests,
            "get",
            mock.Mock(return_value=_resp(
                200, json_data={"security_and_analysis": {}, "private": False},
            )),
        )
        monkeypatch.setattr(
            enable_dependabot.requests, "patch", mock.Mock(return_value=_resp(200))
        )
        def _put_fixes_timeout(url: str, **_kwargs: object) -> mock.MagicMock:
            if url.endswith("/vulnerability-alerts"):
                return _resp(204)
            raise requests.Timeout("fixes timeout")

        put_mock = mock.Mock(side_effect=_put_fixes_timeout)
        monkeypatch.setattr(enable_dependabot.requests, "put", put_mock)

        res = enable_dependabot.enable_dependabot_for_repo("owner", "repo", "pat", apply=True)
        assert res.ok is False
        assert put_mock.call_count == 1 + (1 + len(enable_dependabot._TRANSIENT_RETRY_DELAYS_S))
        err = capsys.readouterr().err
        assert "ERROR:" in err
        assert "Timeout" in err
        assert operator_alerts

    def test_enable_dependabot_219_list_fleet_gh_failure_exits_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            enable_dependabot.subprocess,
            "run",
            mock.Mock(return_value=subprocess.CompletedProcess([], 1, "", "gh auth expired")),
        )
        with pytest.raises(SystemExit) as excinfo:
            enable_dependabot.list_fleet_repos("owner")
        assert excinfo.value.code == 1
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_enable_dependabot_278_bad_repo_arg_returns_1_and_alerts(
        self, capsys, operator_alerts
    ) -> None:
        rc = enable_dependabot.main(["--repo", "missing-slash"])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_enable_dependabot_300_per_repo_errors_log_stderr_error_alert_and_return_2(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(enable_dependabot, "classic_pat_session", _fake_pat_session)
        monkeypatch.setattr(
            enable_dependabot,
            "enable_dependabot_for_repo",
            mock.Mock(
                return_value=enable_dependabot.EnableResult(
                    repo="owner/repo",
                    before={},
                    actions={"GET /repos": "HTTP 500"},
                    ok=False,
                )
            ),
        )
        rc = enable_dependabot.main(["--repo", "owner/repo"])
        assert rc == 2
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_enable_dependabot_310_unhandled_exception_alerts_and_returns_1(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            enable_dependabot,
            "classic_pat_session",
            mock.Mock(side_effect=RuntimeError("gpg pinentry failed")),
        )
        rc = enable_dependabot.main(["--repo", "owner/repo"])
        assert rc == 1
        err = capsys.readouterr().err
        assert "ERROR:" in err
        assert "RuntimeError" in err
        assert operator_alerts


# ---------------------------------------------------------------------------
# #4082 tools/modernize_dependencies.py (7 sites)
# ---------------------------------------------------------------------------


_MODERNIZE_BRANCH = "deps-run"


def _modernize_apply(tmp_path: Path) -> dict:
    """``modernize(apply=True)`` in a real, clean repository on a feature branch.

    ``--apply`` refuses a default branch, a dirty tree or a branch other than
    the one named (#3202), so the loop is reached only from such a checkout.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (
        ("init", "-q", "-b", "main"),
        ("config", "user.name", "Modernize Test"),
        ("config", "user.email", "modernize-test@example.invalid"),
        ("config", "commit.gpgsign", "false"),
        ("config", "core.hooksPath", ".git/hooks"),
        ("commit", "-q", "--allow-empty", "-m", "initial"),
        ("switch", "-q", "-c", _MODERNIZE_BRANCH),
    ):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    return modernize_dependencies.modernize(
        repo,
        apply=True,
        issue=1,
        branch=_MODERNIZE_BRANCH,
        report_file=tmp_path / "report.json",
    )


class TestModernizeDependenciesLoudFailure:
    def test_modernize_dependencies_45_poetry_show_failure_raises_and_alerts(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            modernize_dependencies.subprocess,
            "run",
            mock.Mock(return_value=subprocess.CompletedProcess([], 1, "", "poetry broken")),
        )
        with pytest.raises(RuntimeError, match="poetry show --outdated failed"):
            modernize_dependencies.discover_outdated(tmp_path)
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_modernize_dependencies_101_rollback_reinstall_failure_raises_and_alerts(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            modernize_dependencies.subprocess,
            "run",
            mock.Mock(return_value=subprocess.CompletedProcess([], 1, "", "install conflict")),
        )
        with pytest.raises(RuntimeError, match="rollback poetry install failed"):
            modernize_dependencies.restore_lockfiles(tmp_path, "[tool.poetry]\n", "lock\n")
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_modernize_dependencies_150_git_add_failure_raises_and_alerts(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            modernize_dependencies.subprocess,
            "run",
            mock.Mock(return_value=subprocess.CompletedProcess([], 128, "", "index.lock exists")),
        )
        with pytest.raises(RuntimeError, match="git add failed"):
            modernize_dependencies.commit_update(tmp_path, "ruff", "0.9.0", "0.11.0", issue=1)
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_modernize_dependencies_230_poetry_add_failure_logs_stderr_and_alerts(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            modernize_dependencies,
            "discover_outdated",
            mock.Mock(return_value=[{"name": "bad", "current": "1.0", "latest": "2.0"}]),
        )
        monkeypatch.setattr(
            modernize_dependencies, "save_lockfiles", mock.Mock(return_value=("p", "l"))
        )
        monkeypatch.setattr(
            modernize_dependencies,
            "update_package",
            mock.Mock(return_value=(False, "solver conflict")),
        )
        monkeypatch.setattr(modernize_dependencies, "restore_lockfiles", mock.Mock())

        report = _modernize_apply(tmp_path)
        assert report["summary"]["failed"] == 1
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_modernize_dependencies_245_tests_failure_logs_stderr_and_alerts(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            modernize_dependencies,
            "discover_outdated",
            mock.Mock(return_value=[{"name": "ruff", "current": "1.0", "latest": "2.0"}]),
        )
        monkeypatch.setattr(
            modernize_dependencies, "save_lockfiles", mock.Mock(return_value=("p", "l"))
        )
        monkeypatch.setattr(
            modernize_dependencies, "update_package", mock.Mock(return_value=(True, "ok"))
        )
        monkeypatch.setattr(
            modernize_dependencies, "run_tests", mock.Mock(return_value=(False, "1 failed"))
        )
        monkeypatch.setattr(modernize_dependencies, "restore_lockfiles", mock.Mock())

        report = _modernize_apply(tmp_path)
        assert report["summary"]["failed"] == 1
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_modernize_dependencies_259_git_commit_failure_records_uncommitted_stops_and_alerts(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            modernize_dependencies,
            "discover_outdated",
            mock.Mock(
                return_value=[
                    {"name": "pkg-a", "current": "1.0", "latest": "2.0"},
                    {"name": "pkg-b", "current": "1.0", "latest": "2.0"},
                ]
            ),
        )
        monkeypatch.setattr(
            modernize_dependencies, "save_lockfiles", mock.Mock(return_value=("p", "l"))
        )
        update_mock = mock.Mock(return_value=(True, "ok"))
        monkeypatch.setattr(modernize_dependencies, "update_package", update_mock)
        monkeypatch.setattr(
            modernize_dependencies, "run_tests", mock.Mock(return_value=(True, "passed"))
        )
        monkeypatch.setattr(
            modernize_dependencies,
            "commit_update",
            mock.Mock(return_value=(False, "rc=1: hook refused")),
        )

        report = _modernize_apply(tmp_path)
        assert report["summary"]["updated"] == 0
        assert report["summary"]["uncommitted"] == 1
        assert report["summary"]["failed"] == 0
        assert report["packages"][0]["status"] == "commit_failed"
        assert report["packages"][0]["error"] == "rc=1: hook refused"
        assert update_mock.call_count == 1
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_modernize_dependencies_304_missing_pyproject_exits_1_and_alerts(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ) -> None:
        monkeypatch.chdir(tmp_path)
        with pytest.raises(SystemExit) as excinfo:
            modernize_dependencies.main([])
        assert excinfo.value.code == 1
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts


# ---------------------------------------------------------------------------
# #4103 tools/sentinel_migrate.py (8 sites)
# ---------------------------------------------------------------------------


class TestSentinelMigrateLoudFailure:
    def test_sentinel_migrate_71_missing_audit_csv_exits_1_and_alerts(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(sentinel_migrate, "AUDIT_CSV", tmp_path / "does-not-exist.csv")
        rc = sentinel_migrate.main([])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_sentinel_migrate_166_missing_get_field_raises_and_alerts(
        self, capsys, operator_alerts
    ) -> None:
        incomplete = {
            "required_status_checks": {"strict": False},
            "required_pull_request_reviews": None,
            "restrictions": None,
        }
        with pytest.raises(ValueError, match="enforce_admins"):
            sentinel_migrate.build_put_payload(incomplete)
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_sentinel_migrate_209_get_protection_failure_exits_1_and_alerts(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ) -> None:
        csv_path = _write_outlier_csv(tmp_path / "audit.csv", ["RepoA"])
        monkeypatch.setattr(sentinel_migrate, "AUDIT_CSV", csv_path)
        monkeypatch.setattr(sentinel_migrate, "classic_pat_session", _fake_pat_session)
        monkeypatch.setattr(
            sentinel_migrate,
            "get_branch_protection",
            mock.Mock(side_effect=requests.HTTPError("404 Not Found")),
        )
        rc = sentinel_migrate.main([])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_sentinel_migrate_215_unexpected_protection_shape_exits_1_and_alerts(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ) -> None:
        csv_path = _write_outlier_csv(tmp_path / "audit.csv", ["RepoA"])
        monkeypatch.setattr(sentinel_migrate, "AUDIT_CSV", csv_path)
        monkeypatch.setattr(sentinel_migrate, "classic_pat_session", _fake_pat_session)
        weird = {
            **OUTLIER_PROTECTION,
            "required_status_checks": {"strict": False, "checks": [{"context": "other"}]},
        }
        monkeypatch.setattr(
            sentinel_migrate, "get_branch_protection", mock.Mock(return_value=weird)
        )
        rc = sentinel_migrate.main([])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_sentinel_migrate_222_worker_check_not_green_exits_1_and_alerts(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ) -> None:
        csv_path = _write_outlier_csv(tmp_path / "audit.csv", ["RepoA"])
        monkeypatch.setattr(sentinel_migrate, "AUDIT_CSV", csv_path)
        monkeypatch.setattr(sentinel_migrate, "classic_pat_session", _fake_pat_session)
        monkeypatch.setattr(
            sentinel_migrate, "get_branch_protection", mock.Mock(return_value=OUTLIER_PROTECTION)
        )
        monkeypatch.setattr(
            sentinel_migrate, "get_worker_check_status", mock.Mock(return_value="failure")
        )
        rc = sentinel_migrate.main([])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_sentinel_migrate_239_put_failure_exits_1_and_alerts(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ) -> None:
        csv_path = _write_outlier_csv(tmp_path / "audit.csv", ["RepoA"])
        monkeypatch.setattr(sentinel_migrate, "AUDIT_CSV", csv_path)
        monkeypatch.setattr(sentinel_migrate, "classic_pat_session", _fake_pat_session)
        monkeypatch.setattr(
            sentinel_migrate, "get_branch_protection", mock.Mock(return_value=OUTLIER_PROTECTION)
        )
        monkeypatch.setattr(
            sentinel_migrate, "get_worker_check_status", mock.Mock(return_value="success")
        )
        monkeypatch.setattr(
            sentinel_migrate,
            "put_branch_protection",
            mock.Mock(side_effect=requests.HTTPError("422 Unprocessable")),
        )
        rc = sentinel_migrate.main(["--apply"])  # a bare run is a dry run (#3243)
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_sentinel_migrate_246_post_put_verification_failure_exits_1_and_alerts(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ) -> None:
        csv_path = _write_outlier_csv(tmp_path / "audit.csv", ["RepoA"])
        monkeypatch.setattr(sentinel_migrate, "AUDIT_CSV", csv_path)
        monkeypatch.setattr(sentinel_migrate, "classic_pat_session", _fake_pat_session)
        monkeypatch.setattr(
            sentinel_migrate,
            "get_branch_protection",
            mock.Mock(side_effect=[OUTLIER_PROTECTION, OUTLIER_PROTECTION]),
        )
        monkeypatch.setattr(
            sentinel_migrate, "get_worker_check_status", mock.Mock(return_value="success")
        )
        monkeypatch.setattr(sentinel_migrate, "put_branch_protection", mock.Mock())
        rc = sentinel_migrate.main(["--apply"])  # a bare run is a dry run (#3243)
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_sentinel_migrate_271_main_tracks_mixed_failures_and_exits_1(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ) -> None:
        csv_path = _write_outlier_csv(tmp_path / "audit.csv", ["RepoOK", "RepoBad"])
        monkeypatch.setattr(sentinel_migrate, "AUDIT_CSV", csv_path)
        monkeypatch.setattr(sentinel_migrate, "classic_pat_session", _fake_pat_session)
        monkeypatch.setattr(
            sentinel_migrate,
            "migrate_repo",
            mock.Mock(
                side_effect=[
                    "RepoOK: already on fleet-standard, skipping",
                    "RepoBad: REFUSING — worker check not green",
                ]
            ),
        )
        rc = sentinel_migrate.main([])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts


# ---------------------------------------------------------------------------
# #4104 tools/speedrun_archive.py (6 sites)
# ---------------------------------------------------------------------------


class TestSpeedrunArchiveLoudFailure:
    def test_speedrun_archive_97_incomplete_archive_logs_stderr_alerts_and_returns_1(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ) -> None:
        fake_result = SimpleNamespace(
            path=tmp_path / "arch",
            complete=False,
            missing=["bundle"],
            components=[SimpleNamespace(name="bundle", ok=False, detail="branch missing")],
            index={
                "rolls": [],
                "branches": {"integration": {"sha": None}, "graveyard": []},
                "orphans": [],
                "manifest": {},
            },
        )
        monkeypatch.setattr(speedrun_archive, "archive_run", mock.Mock(return_value=fake_result))
        rc = speedrun_archive.main(["--repo", str(tmp_path), "--run", "arc-1"])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_speedrun_archive_111_restore_refused_logs_stderr_alerts_and_returns_2(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            speedrun_archive,
            "restore_archive",
            mock.Mock(side_effect=RestoreRefused("archive incomplete")),
        )
        rc = speedrun_archive.main(["--restore", str(tmp_path / "a"), str(tmp_path / "dst")])
        assert rc == 2
        err = capsys.readouterr().err
        assert "ERROR:" in err
        assert "REFUSED:" in err
        assert operator_alerts

    def test_speedrun_archive_113_restore_error_logs_type_on_stderr_alerts_and_returns_2(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            speedrun_archive,
            "restore_archive",
            mock.Mock(side_effect=OSError("disk full")),
        )
        rc = speedrun_archive.main(["--restore", str(tmp_path / "a"), str(tmp_path / "dst")])
        assert rc == 2
        err = capsys.readouterr().err
        assert "ERROR:" in err
        assert "OSError" in err
        assert operator_alerts

    def test_speedrun_archive_120_restore_from_incomplete_archive_exits_1_and_alerts(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            speedrun_archive,
            "restore_archive",
            mock.Mock(return_value={"run": "arc-1", "complete": False}),
        )
        rc = speedrun_archive.main(
            ["--restore", str(tmp_path / "a"), str(tmp_path / "dst"), "--force"]
        )
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_speedrun_archive_136_verify_cannot_run_logs_stderr_alerts_and_returns_1(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            speedrun_archive,
            "verify_archive",
            mock.Mock(
                return_value=VerifyResult(
                    complete=False,
                    missing=[],
                    mismatched=[],
                    file_count=0,
                    error="index.json missing",
                )
            ),
        )
        rc = speedrun_archive.main(["--verify", str(tmp_path / "arch")])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_speedrun_archive_159_verify_fails_logs_stderr_alerts_and_returns_1(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            speedrun_archive,
            "verify_archive",
            mock.Mock(
                return_value=VerifyResult(
                    complete=False,
                    missing=["bundle"],
                    mismatched=["logs/a.log"],
                    file_count=1,
                    error=None,
                )
            ),
        )
        rc = speedrun_archive.main(["--verify", str(tmp_path / "arch")])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts
