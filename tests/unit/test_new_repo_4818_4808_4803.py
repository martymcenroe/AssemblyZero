"""Tests for tools/new_repo.py fixes #4818, #4808, and #4803.

- #4818: rewrite Poetry's deprecated [project.license] table to SPDX string + license-files.
- #4808: _diagnose_existing_path prints side-appropriate advice with no banned commands and
  one standalone absolute-path command per line.
- #4803: unread --force flag removed, and every flag defined by build_parser() is read in
  tools/new_repo.py.
"""

from __future__ import annotations

import ast
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
sys.path.insert(0, str(TOOLS_DIR))

import new_repo


class TestNormalizeLicense4818:
    """#4818 R1–R3: no deprecated [project.license] table, SPDX string + license-files."""

    @pytest.mark.parametrize(
        "license_id, expected_spdx",
        [
            ("polyform", "PolyForm-Noncommercial-1.0.0"),
            ("mit", "MIT"),
        ],
    )
    def test_r1_r2_rewrites_poetry_table_output_for_both_licenses(
        self, tmp_path: Path, monkeypatch, license_id: str, expected_spdx: str
    ) -> None:
        project = tmp_path / f"demo-{license_id}"
        project.mkdir()
        (project / "LICENSE").write_text("License text\n", encoding="utf-8")

        def fake_run(cmd, cwd=None, check=False, **kwargs):
            if cmd[:2] == ["poetry", "init"]:
                spdx = cmd[cmd.index("--license") + 1]
                # Simulate Poetry 2.x table output that triggers the deprecation warning.
                (Path(cwd) / "pyproject.toml").write_text(
                    '[project]\n'
                    'name = "demo"\n'
                    'version = "0.1.0"\n'
                    'description = ""\n'
                    f'license = {{text = "{spdx}"}}\n'
                    'requires-python = "^3.12"\n'
                    'dependencies = []\n',
                    encoding="utf-8",
                )
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

        monkeypatch.setattr(new_repo, "run_command", fake_run)
        ok = new_repo.create_python_project(
            project, f"demo-{license_id}", license_id, enable_pypi=False
        )
        assert ok is True

        raw = (project / "pyproject.toml").read_text(encoding="utf-8")
        assert "{text =" not in raw
        parsed = tomllib.loads(raw)
        assert parsed["project"]["license"] == expected_spdx
        assert parsed["project"]["license-files"] == ["LICENSE"]

    @pytest.mark.skipif(shutil.which("poetry") is None, reason="poetry not installed")
    @pytest.mark.parametrize(
        "license_id, expected_spdx",
        [
            ("polyform", "PolyForm-Noncommercial-1.0.0"),
            ("mit", "MIT"),
        ],
    )
    def test_r3_poetry_check_lock_emits_no_deprecated_license_warning(
        self, tmp_path: Path, license_id: str, expected_spdx: str
    ) -> None:
        project = tmp_path / f"real-{license_id}"
        project.mkdir()
        (project / "LICENSE").write_text("License text\n", encoding="utf-8")

        env = dict(os.environ)
        env.pop("VIRTUAL_ENV", None)
        init = subprocess.run(
            [
                "poetry", "-C", str(project), "init", "--no-interaction",
                "--name", f"real-{license_id}",
                "--description", "",
                "--python", f"^{new_repo.FLEET_PYTHON_FLOOR}",
                "--license", expected_spdx,
            ],
            check=False,
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )
        assert init.returncode == 0, init.stderr + init.stdout

        pyproject = project / "pyproject.toml"
        normalized = new_repo._normalize_license(
            new_repo._normalize_requires_python(pyproject.read_text(encoding="utf-8"))
        )
        pyproject.write_text(normalized, encoding="utf-8")
        parsed = tomllib.loads(normalized)
        assert parsed["project"]["license"] == expected_spdx
        assert parsed["project"]["license-files"] == ["LICENSE"]

        lock = subprocess.run(
            ["poetry", "-C", str(project), "lock"],
            check=False,
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )
        assert lock.returncode == 0, lock.stderr + lock.stdout

        chk = subprocess.run(
            ["poetry", "-C", str(project), "check", "--lock"],
            check=False,
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )
        combined = chk.stdout + "\n" + chk.stderr
        assert chk.returncode == 0, combined
        assert "Defining [project.license] as a table is deprecated" not in combined


class TestDiagnoseExistingPath4808:
    """#4808 T1–T3 / AC1–AC3: side-appropriate advice, no banned commands, standalone abs paths."""

    def _cases(self, tmp_path: Path) -> list[tuple[str, Path]]:
        regular = tmp_path / "regular-file"
        regular.write_text("x\n", encoding="utf-8")

        stale = tmp_path / "stale-wt"
        stale.mkdir()
        (stale / ".git").write_text("gitdir: /nowhere/worktrees/stale-wt\n", encoding="utf-8")

        live = tmp_path / "live-repo"
        (live / ".git").mkdir(parents=True)

        unknown = tmp_path / "unknown-dir"
        unknown.mkdir()
        (unknown / "note.txt").write_text("hi\n", encoding="utf-8")

        return [
            ("file", regular),
            ("stale_worktree", stale),
            ("live_repo", live),
            ("unknown_dir", unknown),
        ]

    @pytest.mark.parametrize("side", ["posix", "nt"])
    def test_t1_t2_t3_advice_has_no_banned_commands_and_uses_absolute_paths(
        self, tmp_path: Path, monkeypatch, side: str
    ) -> None:
        monkeypatch.setattr(new_repo.os, "name", side)
        for expected_kind, path in self._cases(tmp_path):
            kind, lines = new_repo._diagnose_existing_path(path)
            assert kind == expected_kind
            joined = "\n".join(lines)
            lowered = joined.lower()

            # T1: On POSIX, no powershell and no Windows file-lock advice.
            if side == "posix":
                assert "powershell" not in lowered, joined
                assert "windows" not in lowered, joined
                assert "file lock" not in lowered, joined

            # T2: On either side, no banned commands or chained &&.
            assert "rm -rf" not in lowered, joined
            assert "stop-process" not in lowered, joined
            assert "&&" not in joined, joined

            # T3: Every command line stands alone and names the target by its absolute path.
            abs_target = str(path.resolve())
            for line in lines:
                stripped = line.strip()
                if stripped.startswith(("rm ", "poetry ")):
                    assert abs_target in stripped, f"command lacks absolute path: {stripped!r}"
                    assert "&&" not in stripped and ";" not in stripped


class TestParserFlagCoverage4803:
    """#4803 T1 / AC1–AC2: --force is gone, and every parser flag is read in tools/new_repo.py."""

    def test_ac1_force_flag_removed_and_exits_with_usage_error(self) -> None:
        parser = new_repo.build_parser()
        option_strings = {opt for action in parser._actions for opt in action.option_strings}
        assert "--force" not in option_strings
        with pytest.raises(SystemExit) as exc:
            parser.parse_args(["DemoRepo", "--force"])
        assert exc.value.code == 2

    def test_t1_ac2_every_defined_parser_flag_is_read_in_module(self) -> None:
        parser = new_repo.build_parser()
        dests = [
            action.dest
            for action in parser._actions
            if action.dest != "help"
        ]
        assert dests, "parser defined no arguments"

        source = (TOOLS_DIR / "new_repo.py").read_text(encoding="utf-8-sig")
        tree = ast.parse(source)
        read_attrs = {
            node.attr
            for node in ast.walk(tree)
            if isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "args"
        }

        unread = [dest for dest in dests if dest not in read_attrs]
        assert unread == [], f"parser flags defined in new_repo.py but never read: {unread}"


def _install_create_repo_stubs(monkeypatch, tmp_path: Path, *,
                               python_ok: bool = True,
                               workflows_ok: bool = True,
                               labels_result: tuple[int, int] = (5, 5),
                               dependabot_ok: bool = True,
                               post_create_exc: Exception | None = None,
                               pat_open_exc: Exception | None = None):
    """Stub all external/git calls in new_repo._create_repo for #4804 and #4805 tests."""
    from types import SimpleNamespace

    import requests as _requests

    alerts: list[dict] = []
    hook_list = tmp_path / "post-create-hooks.txt"
    hook_list.write_text("", encoding="utf-8")
    monkeypatch.setattr(new_repo, "DEFAULT_POST_CREATE_HOOKS", hook_list)
    monkeypatch.setattr(new_repo, "DEFAULT_PR_SENTINEL_APP_GPG", tmp_path / "missing-sentinel.gpg")
    monkeypatch.setattr(new_repo, "check_remote_repo_exists", lambda u, n: None)
    monkeypatch.setattr(new_repo, "create_python_project", lambda *a, **k: python_ok)
    monkeypatch.setattr(new_repo, "validate_scaffold", lambda p: ([], []))
    monkeypatch.setattr(new_repo, "configure_repo_settings", lambda *a, **k: True)
    monkeypatch.setattr(new_repo, "configure_branch_protection", lambda *a, **k: True)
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
    monkeypatch.setattr(
        new_repo,
        "_deploy_workflows_via_contents_api",
        lambda *a, **k: (workflows_ok, 1 if workflows_ok else 0),
    )

    real_run = subprocess.run

    def fake_run_command(cmd, cwd=None, check=True, **kwargs):
        if cmd[:2] == ["git", "init"] or cmd[:2] == ["git", "config"] or cmd[:2] == ["git", "add"] or cmd[:2] == ["git", "commit"]:
            return real_run(
                ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *cmd[1:]],
                cwd=cwd,
                check=check,
                capture_output=True,
                text=True,
            )
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(new_repo, "run_command", fake_run_command)

    def fake_subproc_run(cmd, *a, **k):
        if cmd[:2] == ["git", "check-ignore"]:
            return real_run(cmd, *a, **k)
        if cmd[:3] == ["git", "remote", "get-url"]:
            return subprocess.CompletedProcess(args=cmd, returncode=1, stdout="", stderr="")
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

    monkeypatch.setattr(new_repo.subprocess, "run", fake_subproc_run)

    class _PatSession:
        def __init__(self, *_a, **_k):
            pass

        def __enter__(self):
            if pat_open_exc is not None:
                raise pat_open_exc
            return "fake-pat"

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(new_repo, "classic_pat_session", _PatSession)

    def fake_post(url, *a, **k):
        return SimpleNamespace(status_code=201, text="{}")

    def fake_put(url, *a, **k):
        if post_create_exc is not None:
            raise post_create_exc
        return SimpleNamespace(status_code=204, text="")

    monkeypatch.setattr(
        new_repo,
        "requests",
        SimpleNamespace(
            post=fake_post,
            put=fake_put,
            get=lambda *a, **k: SimpleNamespace(status_code=200, text="{}"),
            ConnectionError=_requests.ConnectionError,
        ),
    )
    monkeypatch.setattr(
        new_repo,
        "_request_with_retry",
        lambda method, url, pat, **k: fake_put(url),
    )

    from assemblyzero.core import alert as alert_mod
    monkeypatch.setattr(alert_mod, "alert_operator", lambda **kw: alerts.append(kw))
    return alerts


def _make_args(name: str = "DemoRepo") -> object:
    return new_repo.build_parser().parse_args([name])


class TestFailedStepsCompleteness4804:
    """#4804 T1–T2 / AC1–AC2: Python bootstrap, workflows, labels, and Dependabot all fail the run."""

    @pytest.mark.parametrize(
        "kw, needle",
        [
            ({"python_ok": False}, "Python bootstrap"),
            ({"workflows_ok": False}, "workflow upload"),
            ({"labels_result": (3, 5)}, "canonical labels (3/5"),
            ({"dependabot_ok": False}, "Dependabot"),
        ],
    )
    def test_t1_each_of_the_four_steps_fails_run_and_exits_nonzero(
        self, tmp_path: Path, monkeypatch, capsys, kw: dict, needle: str
    ) -> None:
        alerts = _install_create_repo_stubs(monkeypatch, tmp_path, **kw)
        target = tmp_path / "DemoRepo"
        with pytest.raises(SystemExit) as exc:
            new_repo._create_repo(target, _make_args("DemoRepo"), "owner")
        assert exc.value.code == 1
        io = capsys.readouterr()
        assert "[FAILED]" in io.err
        assert "[SUCCESS]" not in io.out
        assert needle in io.err
        assert alerts and needle in alerts[0]["consequence"]

    def test_t2_all_steps_passing_prints_success_and_exits_zero(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        alerts = _install_create_repo_stubs(monkeypatch, tmp_path)
        target = tmp_path / "DemoRepo"
        new_repo._create_repo(target, _make_args("DemoRepo"), "owner")
        io = capsys.readouterr()
        assert "[SUCCESS]" in io.out
        assert "[FAILED]" not in io.err
        assert alerts == []


class TestSessionVsPostCreateExceptions4805:
    """#4805 T1–T3 / AC1–AC3: attribute errors accurately and print summary + repo URL."""

    def test_t1_file_not_found_after_create_reports_repo_exists_not_pat_missing(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        _install_create_repo_stubs(
            monkeypatch, tmp_path, post_create_exc=FileNotFoundError("missing workflow file")
        )
        target = tmp_path / "DemoRepo"
        with pytest.raises(SystemExit) as exc:
            new_repo._create_repo(target, _make_args("DemoRepo"), "owner")
        assert exc.value.code == 1
        io = capsys.readouterr()
        combined = io.out + "\n" + io.err
        assert "https://github.com/owner/DemoRepo" in combined
        assert "already exists" in combined
        assert "classic PAT not configured" not in combined
        assert "classic-PAT session never opened" not in combined
        assert "GitHub repo was not created" not in combined
        assert "SUMMARY" in io.out
        assert "[FAILED]" in io.err

    def test_t2_missing_pat_file_keeps_session_never_opened_report(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        _install_create_repo_stubs(
            monkeypatch, tmp_path, pat_open_exc=FileNotFoundError("classic-pat.gpg not found")
        )
        target = tmp_path / "DemoRepo"
        with pytest.raises(SystemExit) as exc:
            new_repo._create_repo(target, _make_args("DemoRepo"), "owner")
        assert exc.value.code == 1
        io = capsys.readouterr()
        assert "classic PAT not configured" in io.err
        assert "the classic-PAT session never opened" in io.out
        assert "GitHub repo was not created" in io.out

    def test_t3_connection_error_after_create_prints_summary_failed_list_and_exits_nonzero(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        import requests as _requests

        _install_create_repo_stubs(
            monkeypatch, tmp_path, post_create_exc=_requests.ConnectionError("dns down")
        )
        target = tmp_path / "DemoRepo"
        with pytest.raises(SystemExit) as exc:
            new_repo._create_repo(target, _make_args("DemoRepo"), "owner")
        assert exc.value.code == 1
        io = capsys.readouterr()
        assert "SUMMARY" in io.out
        assert "[FAILED]" in io.err
        assert "ConnectionError" in io.err
        assert "https://github.com/owner/DemoRepo" in (io.out + "\n" + io.err)


class TestNestedPoetryEnvIsolation4809:
    """#4809 T1–T3 / AC1–AC3: nested Poetry never inherits caller's VIRTUAL_ENV and summary reports env."""

    def test_t1_poetry_init_and_add_strip_virtual_env(self, tmp_path: Path, monkeypatch) -> None:
        project = tmp_path / "isolated-proj"
        project.mkdir()
        monkeypatch.setenv("VIRTUAL_ENV", "/fake/outer/assemblyzero-venv")
        monkeypatch.setenv("POETRY_ACTIVE", "1")

        captured_envs: list[tuple[list[str], dict[str, str] | None]] = []

        def fake_subproc_run(cmd, cwd=None, check=True, env=None, **kwargs):
            captured_envs.append((list(cmd), env))
            if cmd[:2] == ["poetry", "init"] and cwd is not None:
                (Path(cwd) / "pyproject.toml").write_text(
                    '[project]\nname = "isolated-proj"\nversion = "0.1.0"\n'
                    'description = ""\nlicense = "MIT"\nrequires-python = "^3.12"\n',
                    encoding="utf-8",
                )
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

        monkeypatch.setattr(new_repo.subprocess, "run", fake_subproc_run)
        ok = new_repo.create_python_project(project, "isolated-proj", "mit", enable_pypi=False)
        assert ok is True

        poetry_calls = [(cmd, env) for cmd, env in captured_envs if cmd and cmd[0] == "poetry"]
        assert len(poetry_calls) >= 2
        for cmd, env in poetry_calls:
            assert env is not None, f"expected explicit stripped env for {cmd}"
            assert "VIRTUAL_ENV" not in env, f"VIRTUAL_ENV leaked into {cmd}"
            assert "POETRY_ACTIVE" not in env, f"POETRY_ACTIVE leaked into {cmd}"

    @pytest.mark.skipif(shutil.which("poetry") is None, reason="poetry not installed")
    def test_t2_real_poetry_env_info_does_not_report_outer_venv(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """Integration: inside an outer VIRTUAL_ENV, new_repo.run_command does not report it."""
        outer_venv = os.environ.get("VIRTUAL_ENV")
        if not outer_venv:
            outer_venv = str(tmp_path / "fake-outer-venv")
            monkeypatch.setenv("VIRTUAL_ENV", outer_venv)

        project = tmp_path / "no-own-env"
        project.mkdir()
        (project / "pyproject.toml").write_text(
            '[project]\nname = "no-own-env"\nversion = "0.1.0"\n'
            'description = ""\nrequires-python = ">=3.12,<4.0"\n',
            encoding="utf-8",
        )
        res = new_repo.run_command(["poetry", "env", "info", "--path"], cwd=project, check=False)
        assert res.stdout.strip() != outer_venv
        assert res.returncode != 0 or not res.stdout.strip()

    def test_t3_summary_reports_poetry_env_or_install_command(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        _install_create_repo_stubs(monkeypatch, tmp_path)
        monkeypatch.setattr(new_repo, "_detect_poetry_env", lambda p: "/venvs/demo-repo-py3.14")
        target_with = tmp_path / "WithEnv"
        new_repo._create_repo(target_with, _make_args("WithEnv"), "owner")
        out_with = capsys.readouterr().out
        assert "Poetry environment: /venvs/demo-repo-py3.14" in out_with

        monkeypatch.setattr(new_repo, "_detect_poetry_env", lambda p: None)
        target_none = tmp_path / "NoEnv"
        new_repo._create_repo(target_none, _make_args("NoEnv"), "owner")
        out_none = capsys.readouterr().out
        assert "Poetry environment: none created" in out_none
        assert f"poetry --directory '{target_none.resolve()}' install" in out_none
