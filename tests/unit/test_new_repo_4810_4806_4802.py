"""Regression tests for tools/new_repo.py and tools/assemblyzero-generate.py (#4810, #4806, #4802).

- #4810: requires-python is normalized right after poetry init; poetry add failure or
  timeout leaves a scaffold that validate_scaffold passes, lets the run continue and
  count bootstrap failure, and passes poetry add's own timeout (not run_command's 60s default).
- #4806: project_json_content holds no absolute path to AssemblyZero; assemblyzero-generate
  resolves logical "AssemblyZero" from the per-machine setting (and stops naming the setting
  when missing) while still accepting legacy project.json absolute paths.
- #4802: every stopped-run message accurately says a second run refuses existing state
  (never falsely promising resume) and names the operator's concrete next step for all
  three partial states: local scaffold only; GitHub repo created & not pushed; pushed &
  not configured.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tomllib
from pathlib import Path
from unittest.mock import patch

import pytest

TOOLS = Path(__file__).resolve().parent.parent.parent / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import assemblyzero_config
import new_repo

from assemblyzero.core import projects_root as pr
from tests.unit.test_assemblyzero_generate import generate as az_generate

_CARET_PYPROJECT = (
    "[project]\n"
    'name = "sample-pkg"\n'
    'version = "0.1.0"\n'
    'description = ""\n'
    'license = {text = "MIT"}\n'
    'requires-python = "^3.12"\n'
    "\n"
    "[build-system]\n"
    'requires = ["poetry-core>=2.0.0,<3.0.0"]\n'
    'build-backend = "poetry.core.masonry.api"\n'
)


# ===========================================================================
# #4810 — poetry add failure/timeout does not abort at validate_scaffold
# ===========================================================================


class TestPoetryAddFailureAndTimeout4810:
    def test_t1_poetry_add_nonzero_leaves_valid_pep440_scaffold(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """T1 (R1, R2, AC1, AC2): poetry add exits non-zero -> valid PEP 440 & zero blocking errors."""
        project = tmp_path / "SamplePkg"
        project.mkdir()

        def fake_run(cmd, cwd=None, check=True, env=None, timeout=60):
            if cmd[:2] == ["poetry", "init"]:
                (Path(cwd) / "pyproject.toml").write_text(_CARET_PYPROJECT, encoding="utf-8")
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if cmd[:2] == ["poetry", "add"]:
                return subprocess.CompletedProcess(cmd, 1, "", "network unreachable")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        monkeypatch.setattr(new_repo, "run_command", fake_run)

        ok = new_repo.create_python_project(project, "SamplePkg", "mit", enable_pypi=False)
        assert ok is False

        data = tomllib.loads((project / "pyproject.toml").read_text(encoding="utf-8"))
        rp = data["project"]["requires-python"]
        assert not rp.startswith("^"), f"caret left in requires-python: {rp!r}"
        assert rp == ">=3.12,<4.0"

        blocking, _advisory = new_repo.validate_scaffold(project)
        assert blocking == [], f"validate_scaffold blocked after poetry add failure: {blocking}"

    def test_t2_poetry_add_timeout_leaves_valid_scaffold_and_names_limit(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """T2 (R1, R2, R3, AC1–AC3): TimeoutExpired leaves valid scaffold and names timeout limit."""
        project = tmp_path / "SlowPkg"
        project.mkdir()

        def fake_run(cmd, cwd=None, check=True, env=None, timeout=60):
            if cmd[:2] == ["poetry", "init"]:
                (Path(cwd) / "pyproject.toml").write_text(_CARET_PYPROJECT, encoding="utf-8")
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if cmd[:2] == ["poetry", "add"]:
                raise subprocess.TimeoutExpired(cmd=cmd, timeout=timeout)
            return subprocess.CompletedProcess(cmd, 0, "", "")

        monkeypatch.setattr(new_repo, "run_command", fake_run)

        ok = new_repo.create_python_project(project, "SlowPkg", "mit", enable_pypi=False)
        out = capsys.readouterr().out
        assert ok is False
        assert f"{new_repo.POETRY_ADD_TIMEOUT_SECONDS}s" in out

        blocking, _advisory = new_repo.validate_scaffold(project)
        assert blocking == [], f"validate_scaffold blocked after poetry add timeout: {blocking}"

    def test_t3_poetry_add_uses_dedicated_timeout_not_default(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """T3 (R3, AC3): poetry add timeout is strictly larger than run_command's default 60s."""
        assert new_repo.POETRY_ADD_TIMEOUT_SECONDS > new_repo.DEFAULT_COMMAND_TIMEOUT_SECONDS
        project = tmp_path / "TimeoutCheck"
        project.mkdir()
        seen_timeouts: dict[str, int] = {}

        def fake_run(cmd, cwd=None, check=True, env=None, timeout=new_repo.DEFAULT_COMMAND_TIMEOUT_SECONDS):
            seen_timeouts[tuple(cmd[:2])] = timeout
            if cmd[:2] == ["poetry", "init"]:
                (Path(cwd) / "pyproject.toml").write_text(_CARET_PYPROJECT, encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        monkeypatch.setattr(new_repo, "run_command", fake_run)

        assert new_repo.create_python_project(project, "TimeoutCheck", "mit", enable_pypi=False) is True
        assert seen_timeouts[("poetry", "add")] == new_repo.POETRY_ADD_TIMEOUT_SECONDS
        assert seen_timeouts[("poetry", "add")] != new_repo.DEFAULT_COMMAND_TIMEOUT_SECONDS


# ===========================================================================
# #4806 — no absolute AssemblyZero path in tracked project.json
# ===========================================================================


class TestProjectJsonNoAbsoluteAssemblyZero4806:
    @pytest.mark.parametrize(
        "project_path",
        [
            Path("/home/someone/Projects/ExtRepo"),
            Path("/mnt/c/Users/someone/Projects/WinRepo"),
        ],
    )
    def test_t1_project_json_holds_no_absolute_path_to_assemblyzero(
        self, project_path: Path
    ) -> None:
        """T1 (R1, AC1): ext4 and /mnt/c repos both get logical inherit_from with no absolute path."""
        content = new_repo.project_json_content(project_path, project_path.name, "someone")
        inherit = content["inherit_from"]
        assert inherit == "AssemblyZero"
        assert "/" not in inherit
        assert "\\" not in inherit
        assert ":" not in inherit

    def test_t2_reader_resolves_from_per_machine_assemblyzero_root_setting(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """T2 (R2, AC2): reader finds AssemblyZero via per-machine config.json paths.assemblyzero_root."""
        az = tmp_path / "custom-az" / "AssemblyZero"
        tpl = az / ".claude" / "templates" / "commands"
        tpl.mkdir(parents=True)
        (tpl / "ping.md.template").write_text(
            "AZ={{ASSEMBLYZERO_ROOT}} PROJ={{PROJECT_NAME}}\n", encoding="utf-8"
        )

        cfg_file = tmp_path / "config.json"
        cfg_file.write_text(
            json.dumps({
                "version": "1.0",
                "paths": {"assemblyzero_root": {"unix": az.as_posix(), "windows": az.as_posix()}},
            }),
            encoding="utf-8",
        )
        monkeypatch.setattr(assemblyzero_config, "CONFIG_PATH", cfg_file)
        monkeypatch.setattr(pr, "CONFIG_PATH", cfg_file)

        project = tmp_path / "repos" / "Demo4806"
        (project / ".claude").mkdir(parents=True)
        (project / ".claude" / "project.json").write_text(
            json.dumps(new_repo.project_json_content(project, "Demo4806", "someone")),
            encoding="utf-8",
        )

        with patch("sys.argv", ["assemblyzero-generate.py", "--project", str(project)]):
            az_generate.main()

        rendered = (project / ".claude" / "commands" / "ping.md").read_text(encoding="utf-8")
        assert f"AZ={az.as_posix()}" in rendered
        assert "PROJ=Demo4806" in rendered

    def test_t2_reader_resolves_from_projects_roots_and_stops_naming_setting_when_missing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """T2 (R2, AC2): resolves via projects_roots_file; stops loudly naming setting when absent."""
        root_dir = tmp_path / "roots-dir"
        az = root_dir / "AssemblyZero"
        (az / ".claude" / "templates").mkdir(parents=True)

        roots_file = tmp_path / "roots.json"
        roots_file.write_text(json.dumps({"roots": [root_dir.as_posix()]}), encoding="utf-8")
        cfg_file = tmp_path / "config.json"
        cfg_file.write_text(
            json.dumps({
                "version": "1.0",
                "paths": {"projects_roots_file": {"unix": roots_file.as_posix()}},
            }),
            encoding="utf-8",
        )
        monkeypatch.setattr(assemblyzero_config, "CONFIG_PATH", cfg_file)
        monkeypatch.setattr(pr, "CONFIG_PATH", cfg_file)
        monkeypatch.setattr(pr, "_windows", lambda: False)

        assert az_generate.resolve_inherit_from("AssemblyZero", windows=False) == az

        # Point assemblyzero_root to a missing directory -> stops naming config.json.
        missing = tmp_path / "does-not-exist" / "AssemblyZero"
        cfg_file.write_text(
            json.dumps({
                "version": "1.0",
                "paths": {"assemblyzero_root": {"unix": missing.as_posix(), "windows": missing.as_posix()}},
            }),
            encoding="utf-8",
        )
        with pytest.raises(RuntimeError) as exc_info:
            az_generate.resolve_inherit_from("AssemblyZero", windows=False)
        assert str(cfg_file) in str(exc_info.value)
        assert "assemblyzero_root" in str(exc_info.value)

        # Through main(): exits 1 and prints ERROR naming the setting.
        project = tmp_path / "repos" / "Broken4806"
        (project / ".claude").mkdir(parents=True)
        (project / ".claude" / "project.json").write_text(
            json.dumps(new_repo.project_json_content(project, "Broken4806", "someone")),
            encoding="utf-8",
        )
        with (
            patch("sys.argv", ["assemblyzero-generate.py", "--project", str(project)]),
            pytest.raises(SystemExit) as sys_exc,
        ):
            az_generate.main()
        assert sys_exc.value.code == 1
        assert str(cfg_file) in capsys.readouterr().err

    def test_t3_legacy_project_json_with_absolute_inherit_from_still_works(
        self, tmp_path: Path
    ) -> None:
        """T3 (R3, AC2): legacy project.json carrying an absolute path continues to work."""
        az = tmp_path / "legacy-az"
        tpl = az / ".claude" / "templates" / "commands"
        tpl.mkdir(parents=True)
        (tpl / "check.md.template").write_text("ROOT={{ASSEMBLYZERO_ROOT}}\n", encoding="utf-8")

        project = tmp_path / "LegacyRepo"
        (project / ".claude").mkdir(parents=True)
        (project / ".claude" / "project.json").write_text(
            json.dumps({
                "variables": {"PROJECT_NAME": "LegacyRepo"},
                "inherit_from": az.as_posix(),
            }),
            encoding="utf-8",
        )

        with patch("sys.argv", ["assemblyzero-generate.py", "--project", str(project)]):
            az_generate.main()

        rendered = (project / ".claude" / "commands" / "check.md").read_text(encoding="utf-8")
        assert rendered == f"ROOT={az.as_posix()}\n"


# ===========================================================================
# #4802 — stopped-run messages tell the truth and never falsely promise resume
# ===========================================================================


class TestStoppedRunMessages4802:
    @pytest.mark.parametrize(
        ("state_name", "kwargs", "expected_state_phrase"),
        [
            (
                "local_scaffold_only",
                {
                    "github_created": False,
                    "push_succeeded": False,
                    "pat_failure": "gpg decrypt failed: bad passphrase",
                },
                "State: local scaffold only.",
            ),
            (
                "github_created_not_pushed",
                {
                    "github_created": True,
                    "push_succeeded": False,
                },
                "State: GitHub repository created and nothing pushed.",
            ),
            (
                "pushed_not_configured",
                {
                    "github_created": True,
                    "push_succeeded": True,
                },
                "State: pushed and not configured.",
            ),
        ],
    )
    def test_t1_t2_each_stopped_state_matches_second_run_refusal_and_never_promises_resume(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        state_name: str,
        kwargs: dict,
        expected_state_phrase: str,
    ) -> None:
        """T1 & T2 (R1–R3, AC1–AC2): every stopped state names its next step, never promises resume,
        and a real second call to main() stops at pre-flight just as the message says."""
        root = tmp_path / "projects"
        root.mkdir()
        project = root / f"Repo_{state_name}"
        project.mkdir()

        lines = new_repo.stopped_run_guidance(
            project_path=project,
            github_user="someone",
            repo_name=project.name,
            **kwargs,
        )
        joined = "\n".join(lines)
        lowered = joined.lower()

        assert expected_state_phrase in joined
        assert "next step:" in lowered
        assert "does not resume" in lowered
        assert "it will resume" not in lowered
        assert "it resumes" not in lowered
        assert str(project.resolve()) in joined

        # Now actually invoke main() a second time against the existing local folder
        # (and existing GitHub repo when github_created=True) and assert it stops at pre-flight.
        cfg_file = tmp_path / f"cfg_{state_name}.json"
        cfg_file.write_text(
            json.dumps({
                "version": "1.0",
                "paths": {"new_repo_root": {"unix": root.as_posix(), "windows": root.as_posix()}},
            }),
            encoding="utf-8",
        )
        monkeypatch.setattr(assemblyzero_config, "CONFIG_PATH", cfg_file)
        monkeypatch.setattr(new_repo, "config", assemblyzero_config.AssemblyZeroConfig())
        monkeypatch.setattr(pr, "CONFIG_PATH", cfg_file)

        with (
            patch("sys.argv", ["new_repo.py", project.name]),
            pytest.raises(SystemExit) as exc_info,
        ):
            new_repo.main()

        assert exc_info.value.code == 1
        err_out = capsys.readouterr()
        combined = err_out.out + "\n" + err_out.err
        assert "already exists" in combined.lower()

    def test_t2_no_false_resume_claim_in_new_repo_source(self) -> None:
        """T2 (R2): tools/new_repo.py prints no message claiming a second run will resume."""
        source = (TOOLS / "new_repo.py").read_text(encoding="utf-8")
        lowered = source.lower()
        for forbidden in (
            "it will resume",
            "it resumes",
            "then re-run this script",
            "re-enter passphrase carefully and re-run",
        ):
            assert forbidden not in lowered, f"false resume promise still in tools/new_repo.py: {forbidden!r}"
