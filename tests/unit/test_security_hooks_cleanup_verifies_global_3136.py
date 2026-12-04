"""#3136: the security-hook cleanup verifies the global registration before deleting.

Every test builds a fake Claude home under ``tmp_path`` with real files and
points ``security_cleanup.CLAUDE_HOME`` at it; the real home is never read.
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

TOOLS_DIR = Path(__file__).resolve().parents[2] / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import _gate  # noqa: E402
import batch_cleanup_security_hooks as security_cleanup  # noqa: E402

HOOKS = security_cleanup.HOOK_FILES_TO_REMOVE  # ["secret-guard.sh", "bash-gate.sh"]


def _settings(names: list[str]) -> str:
    return json.dumps(
        {
            "hooks": {
                "PreToolUse": [
                    {
                        "matcher": "Bash",
                        "hooks": [
                            {"type": "command", "command": f"bash ~/.claude/hooks/{name}"}
                            for name in names
                        ],
                    }
                ]
            }
        }
    )


def _home(
    root: Path,
    *,
    settings_text: str | None = None,
    registered: list[str] | None = None,
    scripts: list[str] | None = None,
) -> Path:
    home = root / "claude-home"
    (home / "hooks").mkdir(parents=True)
    if settings_text is None and registered is not None:
        settings_text = _settings(registered)
    if settings_text is not None:
        (home / "settings.json").write_text(settings_text, encoding="utf-8")
    for name in HOOKS if scripts is None else scripts:
        (home / "hooks" / name).write_text("#!/bin/bash\n", encoding="utf-8")
    return home


def _valid_home(root: Path) -> Path:
    return _home(root, registered=list(HOOKS))


# (a)
def test_valid_home_passes(tmp_path) -> None:
    security_cleanup.verify_global_security_hooks(_valid_home(tmp_path))


# (b)
def test_missing_settings_raises_naming_it(tmp_path) -> None:
    home = _home(tmp_path)
    with pytest.raises(RuntimeError) as excinfo:
        security_cleanup.verify_global_security_hooks(home)
    assert str(home / "settings.json") in str(excinfo.value)


# (c)
def test_unparseable_settings_raises_naming_it(tmp_path) -> None:
    home = _home(tmp_path, settings_text="{not json")
    with pytest.raises(RuntimeError) as excinfo:
        security_cleanup.verify_global_security_hooks(home)
    assert str(home / "settings.json") in str(excinfo.value)


# (d)
def test_unregistered_hook_is_named_and_registered_one_is_not(tmp_path) -> None:
    home = _home(tmp_path, registered=["secret-guard.sh"])
    with pytest.raises(RuntimeError) as excinfo:
        security_cleanup.verify_global_security_hooks(home)
    message = str(excinfo.value)
    assert "bash-gate.sh" in message
    assert "secret-guard.sh" not in message


# (e)
def test_missing_script_is_named(tmp_path) -> None:
    home = _home(tmp_path, registered=list(HOOKS), scripts=["secret-guard.sh"])
    with pytest.raises(RuntimeError) as excinfo:
        security_cleanup.verify_global_security_hooks(home)
    message = str(excinfo.value)
    assert str(home / "hooks" / "bash-gate.sh") in message
    assert str(home / "hooks" / "secret-guard.sh") not in message


# (f)
def test_two_failures_are_both_named_in_one_message(tmp_path) -> None:
    home = _home(tmp_path, registered=["bash-gate.sh"], scripts=["bash-gate.sh"])
    with pytest.raises(RuntimeError) as excinfo:
        security_cleanup.verify_global_security_hooks(home)
    message = str(excinfo.value)
    assert "PreToolUse" in message and "secret-guard.sh" in message
    assert str(home / "hooks" / "secret-guard.sh") in message


# (g)
def test_failure_writes_error_and_alerts(tmp_path, capsys, operator_alerts) -> None:
    home = _home(tmp_path)
    with pytest.raises(RuntimeError):
        security_cleanup.verify_global_security_hooks(home)
    assert "ERROR:" in capsys.readouterr().err
    assert len(operator_alerts) == 1


def test_module_override_is_used_when_no_argument(tmp_path, monkeypatch) -> None:
    home = _home(tmp_path)
    monkeypatch.setattr(security_cleanup, "CLAUDE_HOME", home)
    with pytest.raises(RuntimeError) as excinfo:
        security_cleanup.verify_global_security_hooks()
    assert str(home / "settings.json") in str(excinfo.value)


def _real_fake_repo(projects: Path) -> Path:
    repo = projects / "RepoA"
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=str(repo), check=True)
    hooks = repo / ".claude" / "hooks"
    hooks.mkdir(parents=True)
    for name in HOOKS:
        (hooks / name).write_text("#!/bin/bash\n", encoding="utf-8")
    (repo / ".claude" / "settings.json").write_text(_settings(list(HOOKS)), encoding="utf-8")
    return repo


def _run_recorder(monkeypatch) -> list[list[str]]:
    calls: list[list[str]] = []

    def record(cmd, cwd=None, check=True):
        calls.append(list(cmd))
        raise AssertionError(f"run must not be called: {cmd}")

    monkeypatch.setattr(security_cleanup, "run", record)
    return calls


def _assert_untouched(repo: Path) -> None:
    for name in HOOKS:
        assert (repo / ".claude" / "hooks" / name).is_file()
    assert (repo / ".claude" / "settings.json").is_file()


# (h) a failing home stops main before any repository is touched
@pytest.mark.parametrize("flags", [["--execute"], ["--dry-run"]], ids=["execute", "dry-run-alias"])
def test_main_with_failing_home_returns_1_and_touches_nothing(
    tmp_path, monkeypatch, capsys, flags
) -> None:
    projects = tmp_path / "projects"
    repo = _real_fake_repo(projects)
    monkeypatch.setattr(security_cleanup, "PROJECTS_ROOT", projects)
    monkeypatch.setattr(security_cleanup, "CLAUDE_HOME", _home(tmp_path, registered=["secret-guard.sh"]))
    calls = _run_recorder(monkeypatch)
    stdin = io.StringIO("approve forbidden clean-security-hooks for owner\n")
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setattr(_gate, "GATE_REFUSAL_LOG", tmp_path / "gate-refusals.jsonl")

    rc = security_cleanup.main(["--owner", "owner", "--repo", "RepoA", *flags])

    assert rc == 1
    assert calls == []
    _assert_untouched(repo)
    assert stdin.tell() == 0
    assert "ERROR:" in capsys.readouterr().err


# (i) a valid home reaches cleanup_repo once
def test_main_with_valid_home_reaches_cleanup_once(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(security_cleanup, "CLAUDE_HOME", _valid_home(tmp_path))
    seen: list[tuple] = []

    def fake_cleanup(owner, repo_name, dry_run, **kwargs):
        seen.append((owner, repo_name, dry_run))
        return "WOULD CLEAN (secret-guard.sh)"

    monkeypatch.setattr(security_cleanup, "cleanup_repo", fake_cleanup)
    rc = security_cleanup.main(["--repo", "RepoA"])
    assert rc == 0
    assert len(seen) == 1


# (j) the default (no flag) dry run verifies too
def test_default_dry_run_verifies_the_home(tmp_path, monkeypatch) -> None:
    projects = tmp_path / "projects"
    repo = _real_fake_repo(projects)
    monkeypatch.setattr(security_cleanup, "PROJECTS_ROOT", projects)
    monkeypatch.setattr(security_cleanup, "CLAUDE_HOME", _home(tmp_path))
    calls = _run_recorder(monkeypatch)
    seen: list[str] = []
    monkeypatch.setattr(
        security_cleanup, "cleanup_repo", lambda *a, **k: seen.append("called") or "WOULD CLEAN"
    )

    rc = security_cleanup.main(["--repo", "RepoA"])

    assert rc == 1
    assert seen == []
    assert calls == []
    _assert_untouched(repo)
