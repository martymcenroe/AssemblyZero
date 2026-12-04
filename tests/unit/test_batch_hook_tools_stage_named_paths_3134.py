"""#3134: the three batch hook tools stage only the paths they changed.

Each test builds a real git repository under ``tmp_path`` with unrelated work
under ``.claude/`` (a modified tracked file, an untracked file, a deleted
tracked file) and runs the tool's real ``cleanup_repo`` / ``deploy_to_repo``
with real ``git``. The only seam is the module's ``run``: ``gh`` calls return
a made-up URL and ``git pull`` / ``git push`` return success without touching
any remote; every other ``git`` call runs for real.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

TOOLS_DIR = Path(__file__).resolve().parents[2] / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import batch_cleanup_quality_hooks as quality_cleanup
import batch_cleanup_security_hooks as security_cleanup
import batch_deploy_hooks as deploy_hooks

ISSUE_NUMBER = "7"


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=str(repo), check=True, capture_output=True, text=True
    )
    return result.stdout


def _mk_git_repo(root: Path, name: str, files: dict[str, str]) -> Path:
    """A real repository on ``main`` with ``files`` committed."""
    repo = root / name
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "commit.gpgsign", "false")
    empty_hooks = root / f"{name}-no-git-hooks"
    empty_hooks.mkdir()
    _git(repo, "config", "core.hooksPath", str(empty_hooks))
    for rel, text in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "seed")
    return repo


def _add_unrelated_work(repo: Path) -> None:
    """Unrelated .claude/ work no hook tool may sweep into its commit."""
    (repo / ".claude" / "settings.local.json").write_text('{"local": "edited"}\n', encoding="utf-8")
    (repo / ".claude" / "commands").mkdir(parents=True, exist_ok=True)
    (repo / ".claude" / "commands" / "wip.md").write_text("half written\n", encoding="utf-8")
    (repo / ".claude" / "notes.txt").unlink()


UNRELATED_SEED = {
    ".claude/settings.local.json": '{"local": "seed"}\n',
    ".claude/notes.txt": "a note\n",
}
UNRELATED_PATHS = {
    ".claude/settings.local.json",
    ".claude/commands/wip.md",
    ".claude/notes.txt",
}


def _seam(module, monkeypatch) -> list[list[str]]:
    calls: list[list[str]] = []
    real_run = module.run

    def fake_run(cmd, cwd=None, check=True):
        calls.append(list(cmd))
        if cmd[0] == "gh":
            if cmd[1:3] == ["issue", "create"]:
                return subprocess.CompletedProcess(
                    cmd, 0, f"https://github.com/owner/RepoA/issues/{ISSUE_NUMBER}\n", ""
                )
            if cmd[1:3] == ["pr", "create"]:
                return subprocess.CompletedProcess(cmd, 0, "https://github.com/owner/RepoA/pull/8\n", "")
            raise AssertionError(f"unexpected gh call: {cmd}")
        if cmd[:2] in (["git", "pull"], ["git", "push"]):
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return real_run(cmd, cwd=cwd, check=check)

    monkeypatch.setattr(module, "run", fake_run)
    return calls


def _committed(repo: Path, branch: str) -> set[str]:
    return set(_git(repo, "show", "--name-only", "--format=", branch).split())


def _dirty(repo: Path) -> set[str]:
    out = _git(repo, "status", "--porcelain", "--untracked-files=all")
    return {line[3:] for line in out.splitlines() if line}


def _deleted_in(repo: Path, branch: str) -> set[str]:
    out = _git(repo, "show", "--name-status", "--format=", branch)
    return {line.split("\t")[1] for line in out.splitlines() if line.startswith("D\t")}


QUALITY_HOOKS = quality_cleanup.HOOK_FILES_TO_REMOVE
SECURITY_HOOKS = security_cleanup.HOOK_FILES_TO_REMOVE
# The settings.json content kept beside the hook entries, so the tool rewrites
# the file rather than deleting it; read only, never mutated.
PERMISSIONS_EXTRA = {"permissions": {"allow": []}}


def _settings_naming(hook_names: list[str], extra: dict | None = None) -> str:
    settings: dict = {
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "Bash",
                    "hooks": [
                        {"type": "command", "command": f"bash .claude/hooks/{name}"}
                        for name in hook_names
                    ],
                }
            ]
        }
    }
    if extra:
        settings.update(extra)
    return json.dumps(settings, indent=2) + "\n"


def _quality_repo(root: Path, settings_extra: dict | None = PERMISSIONS_EXTRA) -> Path:
    files = dict(UNRELATED_SEED)
    for name in QUALITY_HOOKS:
        files[f".claude/hooks/{name}"] = "#!/bin/bash\n"
    files[".claude/settings.json"] = _settings_naming(QUALITY_HOOKS, settings_extra)
    return _mk_git_repo(root, "RepoA", files)


def _security_repo(root: Path, settings_extra: dict | None = PERMISSIONS_EXTRA) -> Path:
    files = dict(UNRELATED_SEED)
    for name in SECURITY_HOOKS:
        files[f".claude/hooks/{name}"] = "#!/bin/bash\n"
    files[".claude/settings.json"] = _settings_naming(SECURITY_HOOKS, settings_extra)
    return _mk_git_repo(root, "RepoA", files)


# (a) quality tool commits the removed hooks and settings.json only
def test_quality_commit_holds_only_the_named_paths(tmp_path, monkeypatch) -> None:
    projects = tmp_path / "projects"
    repo = _quality_repo(projects)
    _add_unrelated_work(repo)
    monkeypatch.setattr(quality_cleanup, "PROJECTS_ROOT", projects)
    _seam(quality_cleanup, monkeypatch)

    status = quality_cleanup.cleanup_repo("owner", "RepoA", dry_run=False)

    assert status.startswith("CLEANED"), status
    branch = f"{ISSUE_NUMBER}-{quality_cleanup.BRANCH_PREFIX}"
    expected = {f".claude/hooks/{name}" for name in QUALITY_HOOKS} | {".claude/settings.json"}
    assert _committed(repo, branch) == expected
    assert UNRELATED_PATHS <= _dirty(repo)


# (b) security tool commits its two hooks and settings.json only
def test_security_commit_holds_only_the_named_paths(tmp_path, monkeypatch) -> None:
    projects = tmp_path / "projects"
    repo = _security_repo(projects)
    _add_unrelated_work(repo)
    monkeypatch.setattr(security_cleanup, "PROJECTS_ROOT", projects)
    _seam(security_cleanup, monkeypatch)

    status = security_cleanup.cleanup_repo("owner", "RepoA", dry_run=False)

    assert status.startswith("CLEANED"), status
    branch = f"{ISSUE_NUMBER}-{security_cleanup.BRANCH_PREFIX}"
    expected = {f".claude/hooks/{name}" for name in SECURITY_HOOKS} | {".claude/settings.json"}
    assert _committed(repo, branch) == expected
    assert UNRELATED_PATHS <= _dirty(repo)


# (c) deploy tool commits the two hooks and settings.json only
def test_deploy_commit_holds_only_the_named_paths(tmp_path, monkeypatch) -> None:
    projects = tmp_path / "projects"
    repo = _mk_git_repo(projects, "RepoA", dict(UNRELATED_SEED))
    _add_unrelated_work(repo)
    source = tmp_path / "hook-source"
    source.mkdir()
    for name in deploy_hooks.HOOK_FILES:
        (source / name).write_text("#!/bin/bash\n", encoding="utf-8")
    monkeypatch.setattr(deploy_hooks, "PROJECTS_ROOT", projects)
    monkeypatch.setattr(deploy_hooks, "HOOKS_SOURCE", source)
    _seam(deploy_hooks, monkeypatch)

    status = deploy_hooks.deploy_to_repo("owner", "RepoA", dry_run=False)

    assert status.startswith("DEPLOYED"), status
    branch = f"{ISSUE_NUMBER}-{deploy_hooks.BRANCH_PREFIX}"
    expected = {f".claude/hooks/{name}" for name in deploy_hooks.HOOK_FILES} | {".claude/settings.json"}
    assert _committed(repo, branch) == expected
    assert UNRELATED_PATHS <= _dirty(repo)


# (d) a settings.json the tool deletes is staged as a deletion and committed
@pytest.mark.parametrize("module", [quality_cleanup, security_cleanup], ids=["quality", "security"])
def test_deleted_settings_json_is_committed_as_a_deletion(tmp_path, monkeypatch, module) -> None:
    projects = tmp_path / "projects"
    maker = _quality_repo if module is quality_cleanup else _security_repo
    repo = maker(projects, settings_extra=None)
    _add_unrelated_work(repo)
    monkeypatch.setattr(module, "PROJECTS_ROOT", projects)
    _seam(module, monkeypatch)

    status = module.cleanup_repo("owner", "RepoA", dry_run=False)

    assert status.startswith("CLEANED"), status
    branch = f"{ISSUE_NUMBER}-{module.BRANCH_PREFIX}"
    deleted = _deleted_in(repo, branch)
    assert ".claude/settings.json" in deleted
    assert {f".claude/hooks/{name}" for name in module.HOOK_FILES_TO_REMOVE} <= deleted
    assert _committed(repo, branch).isdisjoint(UNRELATED_PATHS)


# (e) + (f) the named paths changed nothing (the hook file was never tracked):
# SKIP, no commit, and deleting the untracked hook does not make `git add` fail.
def test_quality_untracked_hook_only_skips_and_makes_no_commit(tmp_path, monkeypatch) -> None:
    projects = tmp_path / "projects"
    repo = _mk_git_repo(projects, "RepoA", dict(UNRELATED_SEED))
    hooks = repo / ".claude" / "hooks"
    hooks.mkdir(parents=True)
    (hooks / QUALITY_HOOKS[0]).write_text("#!/bin/bash\n", encoding="utf-8")
    _add_unrelated_work(repo)
    head_before = _git(repo, "rev-parse", "HEAD").strip()
    monkeypatch.setattr(quality_cleanup, "PROJECTS_ROOT", projects)
    _seam(quality_cleanup, monkeypatch)

    status = quality_cleanup.cleanup_repo("owner", "RepoA", dry_run=False)

    assert status == "SKIP (no changes after cleanup)"
    assert _git(repo, "rev-parse", "HEAD").strip() == head_before
    assert _git(repo, "branch", "--list", f"{ISSUE_NUMBER}-*").strip() == ""
    assert UNRELATED_PATHS <= _dirty(repo)


# (f) for the security tool: an untracked hook file deleted beside a tracked one
def test_security_untracked_hook_deleted_does_not_break_staging(tmp_path, monkeypatch) -> None:
    projects = tmp_path / "projects"
    files = dict(UNRELATED_SEED)
    files[f".claude/hooks/{SECURITY_HOOKS[0]}"] = "#!/bin/bash\n"
    files[".claude/settings.json"] = _settings_naming(SECURITY_HOOKS, {"permissions": {"allow": []}})
    repo = _mk_git_repo(projects, "RepoA", files)
    (repo / ".claude" / "hooks" / SECURITY_HOOKS[1]).write_text("#!/bin/bash\n", encoding="utf-8")
    monkeypatch.setattr(security_cleanup, "PROJECTS_ROOT", projects)
    _seam(security_cleanup, monkeypatch)

    status = security_cleanup.cleanup_repo("owner", "RepoA", dry_run=False)

    assert status.startswith("CLEANED"), status
    branch = f"{ISSUE_NUMBER}-{security_cleanup.BRANCH_PREFIX}"
    assert _committed(repo, branch) == {f".claude/hooks/{SECURITY_HOOKS[0]}", ".claude/settings.json"}


# Work another session had already staged stays staged and out of the commit.
@pytest.mark.parametrize("module", [quality_cleanup, security_cleanup], ids=["quality", "security"])
def test_prestaged_unrelated_work_is_not_committed(tmp_path, monkeypatch, module) -> None:
    projects = tmp_path / "projects"
    maker = _quality_repo if module is quality_cleanup else _security_repo
    repo = maker(projects)
    _add_unrelated_work(repo)
    _git(repo, "add", "--", ".claude/settings.local.json")
    monkeypatch.setattr(module, "PROJECTS_ROOT", projects)
    _seam(module, monkeypatch)

    status = module.cleanup_repo("owner", "RepoA", dry_run=False)

    assert status.startswith("CLEANED"), status
    branch = f"{ISSUE_NUMBER}-{module.BRANCH_PREFIX}"
    assert ".claude/settings.local.json" not in _committed(repo, branch)
    staged = set(_git(repo, "diff", "--cached", "--name-only").split())
    assert ".claude/settings.local.json" in staged
