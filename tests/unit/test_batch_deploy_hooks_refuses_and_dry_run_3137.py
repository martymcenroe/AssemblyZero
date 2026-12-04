"""#3137: the deprecated deploy tool refuses at its entry, and its dry run never clones."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parents[2] / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import batch_deploy_hooks as deploy_hooks

TOOL = TOOLS_DIR / "batch_deploy_hooks.py"


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=str(repo), check=True, capture_output=True, text=True
    )
    return result.stdout


def _fake_bin(directory: Path, name: str, marker: Path) -> None:
    script = directory / name
    script.write_text(f"#!/bin/sh\n: > '{marker}'\nexit 0\n", encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


# (a) the script entry refuses before main runs, and runs neither git nor gh
def test_script_entry_refuses_and_runs_no_git_or_gh(tmp_path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    marker = tmp_path / "called.marker"
    _fake_bin(bin_dir, "git", marker)
    _fake_bin(bin_dir, "gh", marker)
    home = tmp_path / "home"
    home.mkdir()
    env = {"PATH": str(bin_dir), "HOME": str(home)}
    if "SYSTEMROOT" in os.environ:
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]

    result = subprocess.run(
        [sys.executable, str(TOOL), "--owner", "x"],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "DEPRECATED" in result.stderr
    assert "Batch Hook Deployment" not in result.stdout
    assert not marker.exists()


def _recorder(monkeypatch) -> list[list[str]]:
    calls: list[list[str]] = []

    def record(cmd, cwd=None, check=True):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(deploy_hooks, "run", record)
    return calls


# (b) a dry run for a repository not cloned locally does not clone it
def test_dry_run_of_uncloned_repo_does_not_clone(tmp_path, monkeypatch) -> None:
    projects = tmp_path / "projects"
    projects.mkdir()
    monkeypatch.setattr(deploy_hooks, "PROJECTS_ROOT", projects)
    calls = _recorder(monkeypatch)

    status = deploy_hooks.deploy_to_repo("owner", "NotLocal", dry_run=True)

    assert status.startswith("WOULD DEPLOY"), status
    assert not any(cmd[:2] == ["git", "clone"] for cmd in calls), calls
    assert list(projects.iterdir()) == []


# (c) a cloned repository's dry run still says WOULD DEPLOY and changes nothing
def test_dry_run_of_cloned_repo_changes_nothing(tmp_path, monkeypatch) -> None:
    projects = tmp_path / "projects"
    repo = projects / "RepoA"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "commit.gpgsign", "false")
    (repo / "README.md").write_text("seed\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "seed")
    head = _git(repo, "rev-parse", "HEAD").strip()
    monkeypatch.setattr(deploy_hooks, "PROJECTS_ROOT", projects)
    calls = _recorder(monkeypatch)

    status = deploy_hooks.deploy_to_repo("owner", "RepoA", dry_run=True)

    assert status == "WOULD DEPLOY"
    assert calls == []
    assert not (repo / ".claude").exists()
    assert _git(repo, "rev-parse", "HEAD").strip() == head
    assert _git(repo, "status", "--porcelain") == ""


# (d) the hardcoded-path item of #3137 stays met
def test_source_holds_no_machine_specific_hook_path() -> None:
    assert "/c/Users" not in TOOL.read_text(encoding="utf-8")
