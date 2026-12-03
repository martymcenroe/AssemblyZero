"""The derived Projects root (#3609, #4773, #4826)."""

import json
from pathlib import Path

import pytest

from assemblyzero.core import projects_root as pr
from assemblyzero.core.projects_root import REPO_ROOT, spellings


def test_repo_root_is_this_checkout():
    assert (REPO_ROOT / "pyproject.toml").is_file()
    assert (REPO_ROOT / "assemblyzero" / "core" / "projects_root.py").is_file()


def test_projects_is_the_checkouts_parent_when_unconfigured(tmp_path, monkeypatch):
    monkeypatch.setattr(pr, "CONFIG_PATH", tmp_path / "no-config.json")
    assert pr.PROJECTS == REPO_ROOT.parent


def test_projects_is_first_configured_root(tmp_path, monkeypatch):
    first = tmp_path / "first-projects"
    second = tmp_path / "second-projects"
    roots_file = tmp_path / "projects-roots.json"
    roots_file.write_text(json.dumps({"roots": [str(first), str(second)]}), encoding="utf-8")
    cfg = tmp_path / "config.json"
    cfg.write_text(
        json.dumps({"version": "1.0", "paths": {"projects_roots_file": {"unix": str(roots_file)}}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(pr, "CONFIG_PATH", cfg)
    monkeypatch.setattr(pr, "_windows", lambda: False)
    assert pr.PROJECTS == first
    assert pr.PROJECTS_ROOTS == [first, second]


@pytest.mark.parametrize(
    "path",
    [
        "C:\\Users\\dev\\Projects",
        "C:/Users/dev/Projects",
        "c:\\Users\\dev\\Projects\\",
        "/c/Users/dev/Projects",
        "/mnt/c/Users/dev/Projects",
        "/mnt/c/Users/dev/Projects/",
    ],
)
def test_every_drive_spelling_gives_the_same_three(path):
    assert spellings(path) == {
        "windows": "C:\\Users\\dev\\Projects",
        "git_bash": "/c/Users/dev/Projects",
        "wsl": "/mnt/c/Users/dev/Projects",
    }


def test_a_path_on_no_drive_has_one_spelling():
    assert spellings("/home/runner/work/AssemblyZero") == {
        "windows": "/home/runner/work/AssemblyZero",
        "git_bash": "/home/runner/work/AssemblyZero",
        "wsl": "/home/runner/work/AssemblyZero",
    }


def test_a_longer_top_directory_is_not_a_drive():
    assert spellings("/home/dev")["git_bash"] == "/home/dev"
    assert spellings("/mnt/data/x")["wsl"] == "/mnt/data/x"


def test_the_default_is_the_checkouts_parent(tmp_path, monkeypatch):
    monkeypatch.setattr(pr, "CONFIG_PATH", tmp_path / "no-config.json")
    assert spellings() == spellings(REPO_ROOT.parent)
    assert spellings() == spellings(pr.PROJECTS)
    assert Path(spellings()["wsl"]).name == REPO_ROOT.parent.name or spellings()["wsl"].endswith(
        REPO_ROOT.parent.name
    )
