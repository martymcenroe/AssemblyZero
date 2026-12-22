"""Loud-failure regression tests for tools/new_repo.py (Standard 0034, #4083).

Each test injects the audited failure mode and asserts:
- loud diagnostic on stderr (and/or raised exception / exit code 1),
- dependent processing stops rather than continuing silently,
- `operator_alerts` records the alert.
"""

from __future__ import annotations

import builtins
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import requests

TOOLS = Path(__file__).resolve().parents[2] / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import new_repo


@pytest.fixture(autouse=True)
def _projects_roots_are_temporary(temporary_projects_roots):
    return temporary_projects_roots


def _completed(returncode: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(
        args=["cmd"], returncode=returncode, stdout=stdout, stderr=stderr,
    )


def _setup_stubs(
    monkeypatch,
    tmp_path: Path,
    *,
    post_status: int = 201,
    get_status: int = 404,
    star_status: int = 204,
    remote_add_fails: bool = False,
    push_fails: bool = False,
    workflows_result: tuple[bool, int] = (True, 0),
    fetch_rc: int = 0,
    pull_rc: int = 0,
    repo_settings_ok: bool = True,
    protection_ok: bool = True,
    labels_result: tuple[int, int] = (2, 2),
    dependabot_ok: bool = True,
    python_ok: bool = True,
    check_ignore_rc: int | None = None,
    validate_result: tuple[list[str], list[str]] | None = None,
):
    hook_list = tmp_path / "hooks.txt"
    hook_list.write_text("", encoding="utf-8")
    monkeypatch.setattr(new_repo, "DEFAULT_POST_CREATE_HOOKS", hook_list)
    monkeypatch.setattr(new_repo, "DEFAULT_PR_SENTINEL_APP_GPG", tmp_path / "sentinel.gpg")
    monkeypatch.setattr(new_repo, "check_remote_repo_exists", lambda u, n: None)
    monkeypatch.setattr(new_repo, "create_python_project", lambda *a, **k: python_ok)
    if validate_result is not None:
        monkeypatch.setattr(new_repo, "validate_scaffold", lambda p: validate_result)
    monkeypatch.setattr(new_repo, "configure_repo_settings", lambda *a, **k: repo_settings_ok)
    monkeypatch.setattr(new_repo, "configure_branch_protection", lambda *a, **k: protection_ok)
    monkeypatch.setattr(new_repo, "create_canonical_labels", lambda *a, **k: labels_result)
    monkeypatch.setattr(
        new_repo,
        "enable_dependabot_for_repo",
        lambda *a, **k: SimpleNamespace(
            ok=dependabot_ok,
            actions={"alerts": "ok" if dependabot_ok else "error: HTTP 403"},
        ),
    )
    monkeypatch.setattr(new_repo, "verify_branch_protection_on_origin", lambda *a, **k: (True, "ok"))
    monkeypatch.setattr(new_repo, "verify_repo_settings_on_origin", lambda *a, **k: (True, "ok"))
    monkeypatch.setattr(new_repo, "run_pr_sentinel_check", lambda *a, **k: ("pass", "installed"))
    monkeypatch.setattr(new_repo, "_deploy_workflows_via_contents_api", lambda *a, **k: workflows_result)

    real_run = subprocess.run

    def fake_run_command(cmd, cwd=None, check=True, **kwargs):
        if cmd[:2] in (["git", "init"], ["git", "config"], ["git", "add"], ["git", "commit"]):
            return real_run(
                ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *cmd[1:]],
                cwd=cwd, check=check, capture_output=True, text=True,
            )
        if cmd[:3] == ["git", "remote", "add"] and remote_add_fails:
            raise subprocess.CalledProcessError(128, cmd, stderr="remote origin already exists")
        if cmd[:2] == ["git", "push"] and push_fails:
            raise subprocess.CalledProcessError(1, cmd, stderr="push rejected")
        return _completed(0)

    monkeypatch.setattr(new_repo, "run_command", fake_run_command)

    def fake_subproc_run(cmd, *a, **k):
        if cmd[:2] == ["git", "check-ignore"]:
            if check_ignore_rc is not None:
                return _completed(check_ignore_rc, stderr="fatal: corrupt index")
            return real_run(cmd, *a, **k)
        if cmd[:3] == ["git", "remote", "get-url"]:
            return _completed(1)
        if cmd[:2] == ["git", "fetch"]:
            return _completed(fetch_rc, stderr="fetch failed" if fetch_rc else "")
        if cmd[:2] == ["git", "pull"]:
            return _completed(pull_rc, stderr="pull conflict" if pull_rc else "")
        return _completed(0)

    monkeypatch.setattr(new_repo.subprocess, "run", fake_subproc_run)

    class _PatSession:
        def __init__(self, *_a, **_k):
            pass

        def __enter__(self):
            return "fake-pat"

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(new_repo, "classic_pat_session", _PatSession)
    monkeypatch.setattr(
        new_repo,
        "requests",
        SimpleNamespace(
            post=lambda *a, **k: SimpleNamespace(status_code=post_status, text="post err"),
            get=lambda *a, **k: SimpleNamespace(status_code=get_status, text="get err"),
            put=lambda *a, **k: SimpleNamespace(status_code=star_status, text="star err"),
            RequestException=requests.RequestException,
        ),
    )
    monkeypatch.setattr(
        new_repo,
        "_request_with_retry",
        lambda method, url, pat, **k: SimpleNamespace(status_code=star_status, text="star err"),
    )


class TestDetachStdinLoudFailure:
    """Sites :409 and :2790."""

    def test_site_409_dup2_oserror_raises_and_alerts(self, monkeypatch, capsys, operator_alerts):
        fake_stdin = SimpleNamespace(fileno=lambda: 99)
        monkeypatch.setattr(new_repo.sys, "stdin", fake_stdin)
        monkeypatch.setattr(new_repo.os, "isatty", lambda fd: False)

        orig_dup2 = new_repo.os.dup2

        def fail_dup2(_src, _dst):
            if _dst == 99:
                raise OSError("bad file descriptor")
            return orig_dup2(_src, _dst)

        monkeypatch.setattr(new_repo.os, "dup2", fail_dup2)

        with pytest.raises(RuntimeError, match="failed to detach stdin"):
            new_repo.detach_stdin()

        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_site_2790_main_stops_on_detach_stdin_failure(self, monkeypatch, capsys):
        monkeypatch.setattr(
            new_repo,
            "detach_stdin",
            lambda: (_ for _ in ()).throw(RuntimeError("failed to detach stdin")),
        )
        with pytest.raises(SystemExit) as exc:
            new_repo.main()
        assert exc.value.code == 1
        assert "ERROR:" in capsys.readouterr().err


class TestPythonBootstrapLoudFailure:
    """Sites :1531, :1534, :1542, :1546, :1560, :1574, :1584, :1612, :1641, :1661."""

    def test_sites_1531_1534_poetry_init_failures_log_stderr_and_alert(
        self, tmp_path: Path, monkeypatch, capsys, operator_alerts,
    ):
        proj = tmp_path / "Proj"
        proj.mkdir()

        monkeypatch.setattr(new_repo, "run_command", lambda *a, **k: _completed(1, stderr="init boom"))
        assert new_repo.create_python_project(proj, "Proj", "mit", enable_pypi=False) is False
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

        operator_alerts.clear()
        monkeypatch.setattr(
            new_repo, "run_command", lambda *a, **k: (_ for _ in ()).throw(OSError("no poetry")),
        )
        assert new_repo.create_python_project(proj, "Proj", "mit", enable_pypi=False) is False
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_sites_1542_1546_poetry_add_failures_log_stderr_and_alert(
        self, tmp_path: Path, monkeypatch, capsys, operator_alerts,
    ):
        proj = tmp_path / "ProjAdd"
        proj.mkdir()

        def fail_rc(cmd, **k):
            if cmd[:2] == ["poetry", "add"]:
                return _completed(1, stderr="resolver fail")
            return _completed(0)

        monkeypatch.setattr(new_repo, "run_command", fail_rc)
        assert new_repo.create_python_project(proj, "ProjAdd", "mit", enable_pypi=False) is False
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

        operator_alerts.clear()

        def fail_oserror(cmd, **k):
            if cmd[:2] == ["poetry", "add"]:
                raise OSError("exec error")
            return _completed(0)

        monkeypatch.setattr(new_repo, "run_command", fail_oserror)
        assert new_repo.create_python_project(proj, "ProjAdd", "mit", enable_pypi=False) is False
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_sites_1560_1574_1584_1612_1641_1661_file_and_anchor_failures_alert(
        self, tmp_path: Path, monkeypatch, capsys, operator_alerts,
    ):
        monkeypatch.setattr(new_repo, "run_command", lambda *a, **k: _completed(0))

        # :1641 missing [project]/[tool.poetry] section for packages directive (#5151)
        proj_anchor = tmp_path / "AnchorFail"
        proj_anchor.mkdir()
        (proj_anchor / "pyproject.toml").write_text('name = "x"\n', encoding="utf-8")
        assert new_repo.create_python_project(proj_anchor, "AnchorFail", "mit", enable_pypi=True) is False
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

        # :1560 / :1574 / :1584 / :1612 / :1661 OSError during write_text
        for target_name in ("pyproject.toml", "conftest.py", "__init__.py"):
            operator_alerts.clear()
            proj = tmp_path / f"WriteFail_{target_name.replace('.', '_')}"
            proj.mkdir()
            (proj / "pyproject.toml").write_text(
                '[tool.poetry]\nname = "x"\ndescription = ""\n', encoding="utf-8",
            )
            orig_write = Path.write_text

            def flaky_write(self, data, *a, _tn=target_name, _orig=orig_write, **k):
                if self.name == _tn:
                    raise OSError("disk full")
                return _orig(self, data, *a, **k)

            monkeypatch.setattr(Path, "write_text", flaky_write)
            assert new_repo.create_python_project(proj, "WriteFail", "mit", enable_pypi=True) is False
            monkeypatch.setattr(Path, "write_text", orig_write)
            assert "ERROR:" in capsys.readouterr().err
            assert len(operator_alerts) == 1


class TestNpmSettingsAndGitHubHelpers:
    """Sites :1930, :2045, :2139, :2142, :2167, :2168, :2201, :2202, :2260, :2312, :2314, :2781."""

    def test_site_1930_npm_missing_test_script_alerts_and_logs_stderr(
        self, tmp_path: Path, capsys, operator_alerts,
    ):
        web = tmp_path / "web"
        web.mkdir()
        (web / "package.json").write_text(json.dumps({"name": "web"}), encoding="utf-8")
        (web / "package-lock.json").write_text("{}", encoding="utf-8")

        missing = new_repo.warn_npm_dirs_without_test_script(tmp_path)
        assert missing == ["/web"]
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_site_2045_unparseable_settings_json_alerts_and_logs_stderr(
        self, tmp_path: Path, capsys, operator_alerts,
    ):
        (tmp_path / ".claude").mkdir()
        (tmp_path / ".claude" / "settings.json").write_text("{bad json", encoding="utf-8")

        outcome = new_repo.create_settings_json(tmp_path)
        assert outcome == "replaced-unparseable"
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_sites_2139_2142_2167_2168_branch_protection_raises_and_alerts(
        self, monkeypatch, capsys, operator_alerts,
    ):
        # :2139 main absent (GET /branches/main returns 404)
        monkeypatch.setattr(
            new_repo,
            "_request_with_retry",
            lambda *a, **k: SimpleNamespace(status_code=404, text="Not Found"),
        )
        with pytest.raises(RuntimeError) as exc_info:
            new_repo.configure_branch_protection("u", "r", "pat")
        assert "Not Found" in str(exc_info.value)
        assert len(operator_alerts) == 1

        # :2142 pre-check network error
        operator_alerts.clear()
        monkeypatch.setattr(
            new_repo,
            "_request_with_retry",
            lambda *a, **k: (_ for _ in ()).throw(requests.Timeout("branch check timed out")),
        )
        with pytest.raises(RuntimeError) as exc_info:
            new_repo.configure_branch_protection("u", "r", "pat")
        assert "Timeout" in str(exc_info.value)
        assert len(operator_alerts) == 1

        # :2167 PUT rejected (GET returns 200, PUT returns 403)
        operator_alerts.clear()
        monkeypatch.setattr(
            new_repo,
            "_request_with_retry",
            lambda method, *a, **k: (
                SimpleNamespace(status_code=200, text="{}")
                if method == "GET"
                else SimpleNamespace(status_code=403, text="Forbidden")
            ),
        )
        with pytest.raises(RuntimeError) as exc_info:
            new_repo.configure_branch_protection("u", "r", "pat")
        assert "HTTP 403" in str(exc_info.value)
        assert len(operator_alerts) == 1

        # :2168 PUT network error (GET returns 200, PUT raises ConnectionError)
        operator_alerts.clear()

        def _get_ok_put_down(method, *a, **k):
            if method == "GET":
                return SimpleNamespace(status_code=200, text="{}")
            raise requests.ConnectionError("net down")

        monkeypatch.setattr(new_repo, "_request_with_retry", _get_ok_put_down)
        with pytest.raises(RuntimeError) as exc_info:
            new_repo.configure_branch_protection("u", "r", "pat")
        assert "ConnectionError" in str(exc_info.value)
        assert len(operator_alerts) == 1
        assert "ERROR:" in capsys.readouterr().err

    def test_sites_2201_2202_repo_settings_raises_and_alerts(
        self, monkeypatch, capsys, operator_alerts,
    ):
        monkeypatch.setattr(
            new_repo,
            "_request_with_retry",
            lambda *a, **k: SimpleNamespace(status_code=422, text="Unprocessable"),
        )
        with pytest.raises(RuntimeError, match="HTTP 422"):
            new_repo.configure_repo_settings("u", "r", "pat")
        assert len(operator_alerts) == 1

        operator_alerts.clear()
        monkeypatch.setattr(
            new_repo,
            "_request_with_retry",
            lambda *a, **k: (_ for _ in ()).throw(requests.Timeout("timed out")),
        )
        with pytest.raises(RuntimeError, match="Timeout"):
            new_repo.configure_repo_settings("u", "r", "pat")
        assert len(operator_alerts) == 1
        assert "ERROR:" in capsys.readouterr().err

    def test_site_2260_workflow_upload_raises_and_alerts(
        self, tmp_path: Path, monkeypatch, capsys, operator_alerts,
    ):
        wf_dir = tmp_path / ".github" / "workflows"
        wf_dir.mkdir(parents=True)
        (wf_dir / "release.yml").write_text("name: rel\n", encoding="utf-8")

        monkeypatch.setattr(
            new_repo,
            "_request_with_retry",
            lambda *a, **k: SimpleNamespace(status_code=500, text="Server Error"),
        )
        with pytest.raises(RuntimeError, match="HTTP 500"):
            new_repo._deploy_workflows_via_contents_api(tmp_path, "u", "r", "pat")
        assert len(operator_alerts) == 1
        assert "ERROR:" in capsys.readouterr().err

    def test_sites_2312_2314_canonical_labels_loud_failure(
        self, monkeypatch, capsys, operator_alerts,
    ):
        monkeypatch.setattr(
            new_repo,
            "_request_with_retry",
            lambda *a, **k: SimpleNamespace(status_code=403, text="scope error"),
        )
        created, total = new_repo.create_canonical_labels("u", "r", "pat")
        assert created == 0 and total == 2
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 2

        operator_alerts.clear()
        monkeypatch.setattr(
            new_repo,
            "_request_with_retry",
            lambda *a, **k: (_ for _ in ()).throw(requests.Timeout("timed out")),
        )
        with pytest.raises(RuntimeError) as exc_info:
            new_repo.create_canonical_labels("u", "r", "pat")
        assert "Timeout" in str(exc_info.value)
        assert len(operator_alerts) == 1

    def test_site_2781_post_create_hook_exception_logs_stderr_and_alerts(
        self, tmp_path: Path, capsys, operator_alerts,
    ):
        hook = tmp_path / "broken_hook.py"
        hook.write_text(
            "def post_create(*, owner, repo, pat):\n    raise RuntimeError('hook boom')\n",
            encoding="utf-8",
        )
        results = new_repo.run_post_create_hooks([hook], "u", "r", "secret-pat")
        assert results == [(hook, "FAILED: RuntimeError: hook boom")]
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "secret-pat" not in str(operator_alerts[0])


class TestMainAndValidateScaffoldLoudFailure:
    """Sites :2918, :2976, :2993, :3003, :3125, :3147, :3192, :3510, :3518."""

    def test_sites_2918_2976_2993_3003_main_preflight_exits_and_alerts(
        self, tmp_path: Path, monkeypatch, capsys, operator_alerts,
    ):
        # :2918 mutually exclusive flags
        with (
            patch("sys.argv", ["new_repo.py", "Demo", "--pypi", "--no-pypi"]),
            pytest.raises(SystemExit) as exc,
        ):
            new_repo.main()
        assert exc.value.code == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

        # :2976 invalid name
        operator_alerts.clear()
        with (
            patch("sys.argv", ["new_repo.py", "123bad"]),
            pytest.raises(SystemExit) as exc,
        ):
            new_repo.main()
        assert exc.value.code == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

        # :2993 directory exists
        operator_alerts.clear()
        existing = tmp_path / "AlreadyThere"
        existing.mkdir()
        monkeypatch.setattr(new_repo, "resolve_project_path", lambda _n: existing)
        with (
            patch("sys.argv", ["new_repo.py", "AlreadyThere", "--no-github"]),
            pytest.raises(SystemExit) as exc,
        ):
            new_repo.main()
        assert exc.value.code == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

        # :3003 gh api user fails
        operator_alerts.clear()
        fresh = tmp_path / "GhFailRepo"
        monkeypatch.setattr(new_repo, "resolve_project_path", lambda _n: fresh)
        monkeypatch.setattr(
            new_repo,
            "get_github_username",
            lambda: (_ for _ in ()).throw(
                subprocess.CalledProcessError(1, ["gh"], stderr="not logged in")
            ),
        )
        with (
            patch("sys.argv", ["new_repo.py", "GhFailRepo"]),
            pytest.raises(SystemExit) as exc,
        ):
            new_repo.main()
        assert exc.value.code == 1
        err = capsys.readouterr().err
        assert "not logged in" in err
        assert len(operator_alerts) == 1

    def test_sites_3125_3147_missing_validators_block_gate(
        self, tmp_path: Path, monkeypatch, capsys,
    ):
        (tmp_path / "pyproject.toml").write_text(
            '[project]\nname = "x"\nrequires-python = ">=3.12,<4.0"\n', encoding="utf-8",
        )
        (tmp_path / ".github").mkdir()
        (tmp_path / ".github" / "dependabot.yml").write_text("version: 2\n", encoding="utf-8")

        real_import = builtins.__import__

        def block_validators(name, *args, **kwargs):
            if name.startswith("packaging") or name == "yaml":
                raise ImportError(f"blocked {name}")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", block_validators)
        blocking, advisory = new_repo.validate_scaffold(tmp_path)
        assert advisory == []
        assert any("packaging unavailable" in m for m in blocking)
        assert any("PyYAML unavailable" in m for m in blocking)
        assert "ERROR:" in capsys.readouterr().err

    def test_site_3192_remote_check_unknown_logs_stderr_and_alerts(
        self, tmp_path: Path, monkeypatch, capsys, operator_alerts,
    ):
        monkeypatch.setattr(
            new_repo,
            "check_remote_repo_exists",
            lambda u, n: (_ for _ in ()).throw(RuntimeError("HTTP 500")),
        )
        args = new_repo.build_parser().parse_args(["RemoteUnknown"])
        with pytest.raises(SystemExit) as exc:
            new_repo._create_repo(tmp_path / "RemoteUnknown", args, "u")
        assert exc.value.code == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1


class TestCreateRepoStepLoudFailures:
    """Sites :3328, :3466, :3500, :3510, :3518, :3579, :3582, :3604, :3613, :3628, :3643, :3660, :3672, :3686, :3690, :3709."""

    def test_sites_3466_3500_check_ignore_error_stops_before_github(
        self, tmp_path: Path, monkeypatch, capsys, operator_alerts,
    ):
        _setup_stubs(monkeypatch, tmp_path, check_ignore_rc=128)
        pat_called = []
        monkeypatch.setattr(
            new_repo,
            "classic_pat_session",
            lambda *a, **k: pat_called.append(True),
        )
        args = new_repo.build_parser().parse_args(["LocalFail"])
        with pytest.raises(SystemExit) as exc:
            new_repo._create_repo(tmp_path / "LocalFail", args, "owner")
        assert exc.value.code == 1
        assert pat_called == []
        err = capsys.readouterr().err
        assert "git check-ignore failed" in err
        assert len(operator_alerts) == 1

    def test_sites_3510_3518_advisory_or_blocking_scaffold_gate_exits_and_alerts(
        self, tmp_path: Path, monkeypatch, capsys, operator_alerts,
    ):
        _setup_stubs(monkeypatch, tmp_path, validate_result=([], ["validator skipped"]))
        args = new_repo.build_parser().parse_args(["GateFail", "--no-github"])
        with pytest.raises(SystemExit) as exc:
            new_repo._create_repo(tmp_path / "GateFail", args, "owner")
        assert exc.value.code == 1
        err = capsys.readouterr().err
        assert "validator skipped" in err
        assert len(operator_alerts) == 1

    @pytest.mark.parametrize(
        "name, stub_kwargs, expected_fragment",
        [
            ("Create422", {"post_status": 422, "get_status": 404}, "422 from POST /user/repos"),
            ("Create500", {"post_status": 500}, "POST /user/repos returned HTTP 500"),
            ("RemoteAddFail", {"remote_add_fails": True}, "git remote add origin failed"),
            ("PushFail", {"push_fails": True}, "git push -u origin main failed"),
            ("StarFail", {"star_status": 500}, "starring repository failed"),
            ("WorkflowStubFail", {"workflows_result": (False, 0)}, "workflow upload"),
            ("RepoSettingsFail", {"repo_settings_ok": False}, "repo settings"),
            ("ProtectionFail", {"protection_ok": False}, "branch protection"),
            ("LabelsPartial", {"labels_result": (1, 2)}, "canonical labels"),
            ("DependabotFail", {"dependabot_ok": False}, "Dependabot"),
        ],
    )
    def test_github_step_failures_exit_1_log_stderr_and_alert(
        self, tmp_path: Path, monkeypatch, capsys, operator_alerts,
        name: str, stub_kwargs: dict, expected_fragment: str,
    ):
        _setup_stubs(monkeypatch, tmp_path, **stub_kwargs)
        args = new_repo.build_parser().parse_args([name])
        with pytest.raises(SystemExit) as exc:
            new_repo._create_repo(tmp_path / name, args, "owner")
        assert exc.value.code == 1
        err = capsys.readouterr().err
        assert expected_fragment in err
        assert len(operator_alerts) >= 1

    def test_site_3660_pull_failure_restores_local_workflows_and_alerts(
        self, tmp_path: Path, monkeypatch, capsys, operator_alerts,
    ):
        _setup_stubs(
            monkeypatch,
            tmp_path,
            workflows_result=(True, 1),
            pull_rc=1,
        )
        args = new_repo.build_parser().parse_args(["PullFail", "--pypi"])
        target = tmp_path / "PullFail"
        with pytest.raises(SystemExit) as exc:
            new_repo._create_repo(target, args, "owner")
        assert exc.value.code == 1
        assert (target / ".github" / "workflows" / "release.yml").is_file()
        assert "git pull --rebase origin main failed" in capsys.readouterr().err
        assert len(operator_alerts) >= 1
