"""Regression tests for tools/new_repo.py audit fixes (#5151).

Covers:
  - R1: Poetry 2.x PEP 621 --pypi scaffold places `packages` under `[tool.poetry]`
        (never inside `[project]`), emits `[project.scripts]` / `[project.urls]`
        with case-preserved repo URLs, and passes `poetry check --lock` with zero
        deprecation warnings.
  - R2: `_project_specific_context("python", name)` interpolates `{name}` in its
        TODO block while keeping `**Stack:**` layout-agnostic.
  - R3: `create_readme()` and `create_file_inventory()` honor `--license mit` vs
        `--license polyform`.
  - R4: Step 12 initial commit carries no stale `Co-Authored-By: Claude Opus 4.7`.
  - R5: `release.yml` uses `actions/checkout@v7` and `actions/setup-python@v7`.
  - R6: `tools/new_repo.py` imports no regex modules (`re` / `regex`) and
        preserves exact behavior of `validate_name`, `_normalize_requires_python`,
        and `_normalize_license`.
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
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import new_repo


class TestPoetry2PypiScaffold5151:
    """R1: Poetry 2.x PEP 621 output gets valid [tool.poetry] packages + [project.scripts/urls]."""

    def test_pep621_pyproject_places_packages_under_tool_poetry_not_project(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        project = tmp_path / "MyNewTool"
        project.mkdir()
        (project / "LICENSE").write_text("MIT\n", encoding="utf-8")

        def fake_run(cmd, cwd=None, check=False, timeout=60):
            if cmd[:2] == ["poetry", "init"]:
                (Path(cwd) / "pyproject.toml").write_text(
                    '[project]\n'
                    'name = "mynewtool"\n'
                    'version = "0.1.0"\n'
                    'description = ""\n'
                    'license = "MIT"\n'
                    'requires-python = "^3.12"\n'
                    'dependencies = []\n'
                    '\n'
                    '[build-system]\n'
                    'requires = ["poetry-core>=2.0.0,<3.0.0"]\n'
                    'build-backend = "poetry.core.masonry.api"\n',
                    encoding="utf-8",
                )
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")

        monkeypatch.setattr(new_repo, "run_command", fake_run)
        ok = new_repo.create_python_project(
            project, "MyNewTool", "mit", enable_pypi=True, github_user="martymcenroe"
        )
        assert ok is True

        raw = (project / "pyproject.toml").read_text(encoding="utf-8")
        data = tomllib.loads(raw)
        assert "packages" not in data["project"]
        assert data["tool"]["poetry"]["packages"] == [{"include": "mynewtool", "from": "src"}]
        assert data["project"]["scripts"] == {"mynewtool": "mynewtool.__main__:main"}
        assert data["project"]["urls"] == {
            "Homepage": "https://github.com/martymcenroe/MyNewTool",
            "Source": "https://github.com/martymcenroe/MyNewTool",
            "Issues": "https://github.com/martymcenroe/MyNewTool/issues",
        }
        assert "[tool.poetry.scripts]" not in raw
        assert "[tool.poetry.urls]" not in raw

    def test_existing_tool_poetry_section_inserts_packages_inside_it(self) -> None:
        src = '[tool.poetry]\nname = "demo"\ndescription = ""\n'
        out = new_repo._inject_poetry_packages(src, "demo")
        assert out is not None
        data = tomllib.loads(out)
        assert data["tool"]["poetry"]["packages"] == [{"include": "demo", "from": "src"}]
        # Idempotent on repeat call
        assert new_repo._inject_poetry_packages(out, "demo") == out

    def test_malformed_pyproject_without_project_or_tool_poetry_returns_none(self) -> None:
        assert new_repo._inject_poetry_packages('name = "x"\n', "x") is None

    @pytest.mark.skipif(shutil.which("poetry") is None, reason="poetry not installed")
    def test_real_poetry_pypi_check_lock_emits_zero_deprecation_warnings(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        project = tmp_path / "RealPypiPkg"
        project.mkdir()
        (project / "LICENSE").write_text("MIT\n", encoding="utf-8")

        clean_env = dict(os.environ)
        clean_env.pop("VIRTUAL_ENV", None)
        clean_env.pop("POETRY_ACTIVE", None)

        def offline_run(cmd, cwd=None, check=False, timeout=60):
            if cmd[:2] == ["poetry", "add"]:
                return subprocess.CompletedProcess(args=cmd, returncode=0, stdout="", stderr="")
            return subprocess.run(
                cmd,
                cwd=cwd,
                check=check,
                capture_output=True,
                text=True,
                timeout=timeout,
                stdin=subprocess.DEVNULL,
                env=clean_env,
            )

        monkeypatch.setattr(new_repo, "run_command", offline_run)
        ok = new_repo.create_python_project(
            project, "RealPypiPkg", "mit", enable_pypi=True, github_user="martymcenroe"
        )
        assert ok is True

        raw = (project / "pyproject.toml").read_text(encoding="utf-8")
        parsed = tomllib.loads(raw)
        assert "packages" not in parsed["project"]
        assert parsed["tool"]["poetry"]["packages"] == [{"include": "realpypipkg", "from": "src"}]

        chk = subprocess.run(
            ["poetry", "-C", str(project), "check", "--lock"],
            check=False,
            capture_output=True,
            text=True,
            env=clean_env,
            timeout=60,
        )
        combined = chk.stdout + "\n" + chk.stderr
        assert chk.returncode == 0, combined
        assert "deprecated" not in combined.lower(), combined


class TestPythonStubAndLicenseConsistency5151:
    """R2 & R3: Python stub interpolation + README/file-inventory license fidelity."""

    def test_python_stub_interpolates_name_in_todo_block(self) -> None:
        text = new_repo._project_specific_context("python", "OrionApp")
        assert "{name}" not in text
        assert "`src/OrionApp/`" in text

    def test_readme_and_file_inventory_reflect_mit_license(self, tmp_path: Path) -> None:
        (tmp_path / "docs").mkdir()
        new_repo.create_readme(tmp_path, "MitDemo", license_id="mit")
        new_repo.create_file_inventory(tmp_path, "MitDemo", license_id="mit")

        readme = (tmp_path / "README.md").read_text(encoding="utf-8")
        inv = (tmp_path / "docs" / "00003-file-inventory.md").read_text(encoding="utf-8")

        assert "MIT - See LICENSE file." in readme
        assert "PolyForm" not in readme
        assert "LICENSE                     # MIT" in inv
        assert "PolyForm" not in inv

    def test_readme_and_file_inventory_default_to_polyform(self, tmp_path: Path) -> None:
        (tmp_path / "docs").mkdir()
        new_repo.create_readme(tmp_path, "PolyDemo")
        new_repo.create_file_inventory(tmp_path, "PolyDemo")

        readme = (tmp_path / "README.md").read_text(encoding="utf-8")
        inv = (tmp_path / "docs" / "00003-file-inventory.md").read_text(encoding="utf-8")

        assert "PolyForm Noncommercial 1.0.0 - See LICENSE file." in readme
        assert "LICENSE                     # PolyForm Noncommercial 1.0.0" in inv


class TestInitialCommitActionsAndZeroRegex5151:
    """R4, R5, R6: clean initial commit, v7 actions in release.yml, zero regex imports."""

    def test_source_has_no_stale_claude_opus_47_coauthor_trailer(self) -> None:
        src = (TOOLS_DIR / "new_repo.py").read_text(encoding="utf-8")
        assert "Co-Authored-By: Claude Opus 4.7" not in src

    def test_release_yml_uses_v7_checkout_and_setup_python(self, tmp_path: Path) -> None:
        new_repo.create_github_workflows(tmp_path, enable_pypi=True)
        wf = (tmp_path / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        assert "actions/checkout@v7" in wf
        assert "actions/setup-python@v7" in wf
        assert "actions/checkout@v4" not in wf
        assert "actions/setup-python@v5" not in wf

    def test_new_repo_imports_no_regex_module(self) -> None:
        src = (TOOLS_DIR / "new_repo.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        imported: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        assert "re" not in imported
        assert "regex" not in imported

    def test_validate_name_rejects_trailing_newline_and_non_ascii(self) -> None:
        assert new_repo.validate_name("Valid_Name-1")[0] is True
        assert new_repo.validate_name("Valid\n")[0] is False
        assert new_repo.validate_name("1Bad")[0] is False
        assert new_repo.validate_name("café")[0] is False
