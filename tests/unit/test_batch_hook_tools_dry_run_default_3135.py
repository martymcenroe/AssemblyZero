"""see #3135: the three batch hook tools default to a dry run; `--execute` plus a typed phrase opts in.

The tools' source holds `git checkout` (a banned command), so the law's
"Destructive Scripts" section puts them in the `--execute` tier with the
typed-confirmation gate (`tools/_gate.py`), not `--apply`.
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
import batch_cleanup_quality_hooks as quality_cleanup  # noqa: E402
import batch_cleanup_security_hooks as security_cleanup  # noqa: E402
import batch_deploy_hooks as deploy_hooks  # noqa: E402

TOOLS = {
    "quality": (quality_cleanup, "cleanup_repo", "clean-quality-hooks"),
    "security": (security_cleanup, "cleanup_repo", "clean-security-hooks"),
    "deploy": (deploy_hooks, "deploy_to_repo", "deploy-hooks"),
}


def _hook_names(module) -> list[str]:
    return list(getattr(module, "HOOK_FILES_TO_REMOVE", None) or module.HOOK_FILES)


def _settings(names: list[str]) -> str:
    return json.dumps(
        {
            "hooks": {
                "PreToolUse": [
                    {
                        "matcher": "Bash",
                        "hooks": [{"type": "command", "command": f"bash hooks/{n}"} for n in names],
                    }
                ]
            }
        }
    )


def _real_fake_repo(projects: Path, module) -> Path:
    """A real `git init` repository holding the tool's hook files and a settings.json.

    For the deploy tool the hooks are present but settings.json names none of
    them, so the repo is not "already patched" and the dry run reports it.
    """
    repo = projects / "RepoA"
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=str(repo), check=True)
    hooks = repo / ".claude" / "hooks"
    hooks.mkdir(parents=True)
    names = _hook_names(module)
    for name in names:
        (hooks / name).write_text("#!/bin/bash\n", encoding="utf-8")
    text = _settings([] if module is deploy_hooks else names)
    (repo / ".claude" / "settings.json").write_text(text, encoding="utf-8")
    return repo


def _snapshot(repo: Path) -> dict[str, str]:
    claude = repo / ".claude"
    return {
        str(p.relative_to(repo)): p.read_text(encoding="utf-8")
        for p in sorted(claude.rglob("*"))
        if p.is_file()
    }


def _valid_home(root: Path) -> Path:
    home = root / "claude-home"
    (home / "hooks").mkdir(parents=True)
    names = security_cleanup.HOOK_FILES_TO_REMOVE
    (home / "settings.json").write_text(_settings(names), encoding="utf-8")
    for name in names:
        (home / "hooks" / name).write_text("#!/bin/bash\n", encoding="utf-8")
    return home


def _forbid_run(module, monkeypatch) -> list[list[str]]:
    calls: list[list[str]] = []

    def guard(cmd, cwd=None, check=True):
        calls.append(list(cmd))
        raise AssertionError(f"a dry run must not run {cmd}")

    monkeypatch.setattr(module, "run", guard)
    return calls


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(_gate, "GATE_REFUSAL_LOG", tmp_path / "gate-refusals.jsonl")
    monkeypatch.setattr(security_cleanup, "CLAUDE_HOME", _valid_home(tmp_path), raising=False)

    def make(name: str, stdin_text: str = ""):
        module, func, operation = TOOLS[name]
        projects = tmp_path / "projects"
        repo = _real_fake_repo(projects, module)
        monkeypatch.setattr(module, "PROJECTS_ROOT", projects)
        stdin = io.StringIO(stdin_text)
        monkeypatch.setattr(sys, "stdin", stdin)
        return module, func, operation, repo, stdin

    return make


# (a) no flag: a dry run that touches nothing and reads no prompt
@pytest.mark.parametrize("name", list(TOOLS))
def test_no_flag_is_a_dry_run(name, setup, monkeypatch, capsys) -> None:
    module, _func, _operation, repo, stdin = setup(name, f"approve forbidden {TOOLS[name][2]} for owner\n")
    before = _snapshot(repo)
    calls = _forbid_run(module, monkeypatch)

    rc = module.main(["--owner", "owner", "--repo", "RepoA"])

    out = capsys.readouterr().out
    assert rc == 0
    assert calls == []
    assert _snapshot(repo) == before
    assert "DRY RUN" in out and "EXECUTE" not in out
    assert "WOULD" in out
    assert stdin.tell() == 0


# (b) --dry-run is a kept alias for the default
@pytest.mark.parametrize("name", list(TOOLS))
def test_dry_run_alias_behaves_the_same(name, setup, monkeypatch, capsys) -> None:
    module, _func, _operation, repo, stdin = setup(name, "anything\n")
    before = _snapshot(repo)
    calls = _forbid_run(module, monkeypatch)

    rc = module.main(["--owner", "owner", "--repo", "RepoA", "--dry-run"])

    out = capsys.readouterr().out
    assert rc == 0
    assert calls == []
    assert _snapshot(repo) == before
    assert "DRY RUN" in out and "EXECUTE" not in out
    assert stdin.tell() == 0


def _record_func(module, func, monkeypatch) -> list[tuple]:
    seen: list[tuple] = []

    def fake(owner, repo_name, dry_run, **kwargs):
        seen.append((owner, repo_name, dry_run))
        return "SKIP (recorded)"

    monkeypatch.setattr(module, func, fake)
    return seen


# (c) --execute with the exact phrase reaches the work with dry_run=False
@pytest.mark.parametrize("name", list(TOOLS))
def test_execute_with_exact_phrase_runs_live(name, setup, monkeypatch, capsys) -> None:
    operation = TOOLS[name][2]
    module, func, _operation, _repo, _stdin = setup(name, f"approve forbidden {operation} for owner\n")
    assert module.OPERATION == operation
    seen = _record_func(module, func, monkeypatch)

    rc = module.main(["--owner", "owner", "--repo", "RepoA", "--execute"])

    assert rc == 0
    assert seen == [("owner", "RepoA", False)]
    assert "EXECUTE" in capsys.readouterr().out


# (d) --execute and --dry-run together are refused by argparse
@pytest.mark.parametrize("name", list(TOOLS))
def test_execute_with_dry_run_exits_2(name, setup, monkeypatch, capsys) -> None:
    module, func, _operation, _repo, _stdin = setup(name)
    seen = _record_func(module, func, monkeypatch)
    with pytest.raises(SystemExit) as excinfo:
        module.main(["--repo", "RepoA", "--execute", "--dry-run"])
    assert excinfo.value.code == 2
    assert seen == []
    assert "not allowed with argument" in capsys.readouterr().err


# (e) a wrong phrase or EOF exits 2 before any repository is touched
@pytest.mark.parametrize("stdin_text", ["approve forbidden something-else for owner\n", ""], ids=["wrong", "eof"])
@pytest.mark.parametrize("name", list(TOOLS))
def test_execute_refused_phrase_exits_2_and_touches_nothing(
    name, stdin_text, setup, monkeypatch
) -> None:
    module, func, operation, repo, _stdin = setup(name, stdin_text)
    before = _snapshot(repo)
    seen = _record_func(module, func, monkeypatch)
    calls = _forbid_run(module, monkeypatch)

    with pytest.raises(SystemExit) as excinfo:
        module.main(["--owner", "owner", "--repo", "RepoA", "--execute"])

    assert excinfo.value.code == 2
    assert seen == []
    assert calls == []
    assert _snapshot(repo) == before
    # The refusal is the gate's (it logs the operation), not argparse's.
    refusal = json.loads(_gate.GATE_REFUSAL_LOG.read_text(encoding="utf-8").splitlines()[-1])
    assert refusal["operation"] == operation and refusal["target"] == "owner"


# (f) --apply is not a flag of any of the three
@pytest.mark.parametrize("name", list(TOOLS))
def test_apply_is_rejected(name, setup) -> None:
    module, _func, _operation, _repo, _stdin = setup(name)
    with pytest.raises(SystemExit) as excinfo:
        module.main(["--repo", "RepoA", "--apply"])
    assert excinfo.value.code == 2
