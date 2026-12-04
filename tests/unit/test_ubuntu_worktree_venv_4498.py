"""On Ubuntu a landed worktree leaves no cached Poetry virtualenv behind (#4498).

Measured on Ubuntu (`virtualenvs.in-project = false`,
`virtualenvs.path = ~/.cache/pypoetry/virtualenvs`): Poetry keys each worktree's
environment to the worktree's path outside the worktree, so `git worktree
remove` cannot reach it. On Windows (`virtualenvs.in-project = true`), `.venv`
lives inside the worktree and goes with it. In GitHub Actions CI,
`.github/workflows/ci.yml` sets `virtualenvs-in-project: true` for caching.

T1: reads `poetry config virtualenvs.in-project` and checks the docstring
    claim for this platform.
T2: creates a real linked worktree with an isolated cached Poetry virtualenv
    (`virtualenvs.in-project = false`), runs the archival tool with
    `--evict-venv`, removes the worktree, and verifies no orphan virtualenv
    remains in the cache.
T3: verifies eviction refuses while another process runs from either the
    worktree or its cached Poetry environment (#3614, #3626, #4498).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest

import tools.archive_worktree_lineage as awl

ROOT = Path(__file__).resolve().parents[2]
TOOL = ROOT / "tools" / "archive_worktree_lineage.py"

MINIMAL_PYPROJECT = """\
[project]
name = "sample-worktree-4498"
version = "0.1.0"
requires-python = ">=3.10"

[build-system]
requires = ["poetry-core"]
build-backend = "poetry.core.masonry.api"
"""


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout


def _isolated_ubuntu_poetry_env(tmp_path: Path) -> tuple[dict[str, str], Path]:
    cache_dir = tmp_path / "poetry-cache"
    venvs_dir = cache_dir / "virtualenvs"
    venvs_dir.mkdir(parents=True)
    env = os.environ.copy()
    env.pop("VIRTUAL_ENV", None)
    env.pop("POETRY_ACTIVE", None)
    env["POETRY_CACHE_DIR"] = str(cache_dir)
    env["POETRY_VIRTUALENVS_IN_PROJECT"] = "false"
    env["POETRY_VIRTUALENVS_PATH"] = str(venvs_dir)
    env["POETRY_VIRTUALENVS_CREATE"] = "true"
    return env, venvs_dir


def _make_linked_worktree(tmp_path: Path) -> tuple[Path, Path]:
    main_repo = tmp_path / "main-repo"
    main_repo.mkdir()
    _git(main_repo, "init", "-b", "main")
    _git(main_repo, "config", "user.email", "test@example.com")
    _git(main_repo, "config", "user.name", "Test")
    (main_repo / "pyproject.toml").write_text(MINIMAL_PYPROJECT, encoding="utf-8")
    _git(main_repo, "add", "pyproject.toml")
    _git(main_repo, "commit", "-m", "init")

    worktree = tmp_path / "main-repo-4498"
    _git(main_repo, "worktree", "add", "-b", "4498-test", str(worktree), "main")
    return main_repo, worktree


# ---------------------------------------------------------------------------
# T1 (R1): docstring matches measured `poetry config virtualenvs.in-project`
# ---------------------------------------------------------------------------


def test_t1_docstring_matches_measured_poetry_in_project():
    """T1: `poetry config virtualenvs.in-project` matches the docstring's claim for this platform."""
    if shutil.which("poetry") is None:
        pytest.skip("poetry is not on PATH")

    result = subprocess.run(
        ["poetry", "config", "virtualenvs.in-project"],
        capture_output=True,
        text=True,
        check=True,
    )
    measured = result.stdout.strip().lower()
    assert measured in {"true", "false"}, f"unexpected poetry config value: {measured!r}"

    doc = awl.__doc__ or ""
    assert "Poetry here keeps each environment inside its project" not in doc
    assert "Windows workstation: `virtualenvs.in-project = true`" in doc
    assert "Ubuntu workstation: `virtualenvs.in-project = false`" in doc
    assert "GitHub Actions CI:" in doc and "virtualenvs-in-project: true" in doc

    if os.environ.get("GITHUB_ACTIONS") == "true":
        expected = "true"
        claim = "virtualenvs-in-project: true"
    elif sys.platform == "win32":
        expected = "true"
        claim = "Windows workstation: `virtualenvs.in-project = true`"
    else:
        expected = "false"
        claim = "Ubuntu workstation: `virtualenvs.in-project = false`"

    assert claim in doc
    assert measured == expected, (
        f"Measured `poetry config virtualenvs.in-project` is {measured!r}, "
        f"which disagrees with the docstring claim {claim!r} for this platform"
    )


def test_r3_claude_md_lineage_step_passes_evict_venv_and_documents_both_platforms():
    """R3: CLAUDE.md matches the eviction route and documents Ubuntu vs Windows."""
    text = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    assert (
        "tools/archive_worktree_lineage.py --worktree . --issue {ID} --main-repo . --evict-venv"
        in text
    )
    assert "virtualenvs.in-project = false" in text
    assert "virtualenvs.in-project = true" in text
    assert "~/.cache/pypoetry/virtualenvs" in text


# ---------------------------------------------------------------------------
# T2 (R2): landed worktree with cached Poetry env leaves no orphan behind
# ---------------------------------------------------------------------------


@pytest.mark.skipif(shutil.which("poetry") is None, reason="poetry is not on PATH")
def test_t2_ubuntu_cached_worktree_venv_is_evicted_and_leaves_no_orphan(tmp_path):
    """T2: evicting before worktree removal leaves zero virtualenvs in the cache."""
    env, venvs_dir = _isolated_ubuntu_poetry_env(tmp_path)
    main_repo, worktree = _make_linked_worktree(tmp_path)

    created = subprocess.run(
        ["poetry", "env", "use", sys.executable],
        cwd=str(worktree),
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert created.returncode == 0
    assert not (worktree / ".venv").exists()

    listed_before = subprocess.run(
        ["poetry", "env", "list", "--full-path"],
        cwd=str(worktree),
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    envs_before = awl._parse_poetry_env_list(listed_before.stdout)
    assert len(envs_before) == 1
    cached_env = envs_before[0]
    assert cached_env.is_dir()
    assert cached_env.parent.resolve() == venvs_dir.resolve()

    run_tool = subprocess.run(
        [
            sys.executable,
            str(TOOL),
            "--worktree",
            str(worktree),
            "--issue",
            "4498",
            "--main-repo",
            str(main_repo),
            "--evict-venv",
        ],
        cwd=str(worktree),
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "WARNING: removing this worktree's poetry environment" in run_tool.stdout

    listed_after = subprocess.run(
        ["poetry", "env", "list", "--full-path"],
        cwd=str(worktree),
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert awl._parse_poetry_env_list(listed_after.stdout) == []
    assert not cached_env.exists()

    _git(main_repo, "worktree", "remove", str(worktree))
    assert [p for p in venvs_dir.iterdir() if p.is_dir()] == []


# ---------------------------------------------------------------------------
# T3 (R2): refusal while a process runs from the worktree or its cached venv
# ---------------------------------------------------------------------------


def test_t3_refuses_eviction_while_process_runs_from_cached_venv(tmp_path, monkeypatch, operator_alerts):
    """T3 (unit): a process whose cmdline runs from a cached venv is caught even when cwd is elsewhere."""
    wt = tmp_path / "AssemblyZero-4498"
    wt.mkdir()
    (wt / "pyproject.toml").write_text(MINIMAL_PYPROJECT, encoding="utf-8")
    cached_venv = tmp_path / "cache" / "assemblyzero-tools-abc123-py3.14"
    cached_venv.mkdir(parents=True)

    monkeypatch.setattr(awl, "require_linked_worktree", lambda _p: None)
    monkeypatch.setattr(awl, "_own_lineage", lambda: {1})
    monkeypatch.setattr(awl, "poetry_env_paths", lambda _p: [cached_venv])

    procs = [
        SimpleNamespace(
            info={
                "pid": 8844,
                "name": "python3.14",
                "exe": "/usr/bin/python3.14",
                "cwd": "/elsewhere",
                "cmdline": [str(cached_venv / "bin" / "python"), "-m", "pytest"],
            }
        ),
        SimpleNamespace(
            info={
                "pid": 99,
                "name": "bash",
                "exe": "/usr/bin/bash",
                "cwd": "/elsewhere",
                "cmdline": ["bash"],
            }
        ),
    ]
    monkeypatch.setattr(psutil, "process_iter", lambda attrs: iter(procs))
    spawned: list[object] = []
    monkeypatch.setattr(awl.subprocess, "run", lambda *a, **k: spawned.append(a))

    with pytest.raises(SystemExit) as exc:
        awl.evict_poetry_venv(wt)

    assert "PID 8844" in str(exc.value)
    assert "PID 99" not in str(exc.value)
    assert spawned == []
    assert len(operator_alerts) == 1


@pytest.mark.skipif(
    shutil.which("poetry") is None or sys.platform == "win32",
    reason="Linux cached-venv live process check requires poetry on Linux",
)
def test_t3_real_process_running_from_cached_venv_blocks_eviction(tmp_path, monkeypatch, operator_alerts):
    """T3 (live): a real process executing the cached venv's python blocks eviction even from outside cwd."""
    env, venvs_dir = _isolated_ubuntu_poetry_env(tmp_path)
    main_repo, worktree = _make_linked_worktree(tmp_path)

    subprocess.run(
        ["poetry", "env", "use", sys.executable],
        cwd=str(worktree),
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    listed = subprocess.run(
        ["poetry", "env", "list", "--full-path"],
        cwd=str(worktree),
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    cached_env = awl._parse_poetry_env_list(listed.stdout)[0]
    venv_python = cached_env / "bin" / "python"
    assert venv_python.exists()

    sleeper_script = tmp_path / "hold_venv.py"
    sleeper_script.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")

    for key in (
        "POETRY_CACHE_DIR",
        "POETRY_VIRTUALENVS_IN_PROJECT",
        "POETRY_VIRTUALENVS_PATH",
        "POETRY_VIRTUALENVS_CREATE",
    ):
        monkeypatch.setenv(key, env[key])
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    monkeypatch.delenv("POETRY_ACTIVE", raising=False)

    child = subprocess.Popen([str(venv_python), str(sleeper_script)], cwd=str(tmp_path))
    try:
        with pytest.raises(SystemExit) as exc:
            awl.evict_poetry_venv(worktree)
        assert f"PID {child.pid}" in str(exc.value)
        assert cached_env.is_dir(), "cached venv must remain intact while process runs from it"
        assert len(operator_alerts) == 1
    finally:
        child.terminate()
        child.wait(timeout=10)

    # Once the process has exited, eviction succeeds and clears the cache.
    awl.evict_poetry_venv(worktree)
    assert not cached_env.exists()
    assert [p for p in venvs_dir.iterdir() if p.is_dir()] == []
    _git(main_repo, "worktree", "remove", str(worktree))


def test_poetry_env_paths_fails_loudly_when_poetry_env_list_errors(
    tmp_path, monkeypatch, capsys, operator_alerts
):
    """Fail closed: if `poetry env list` errors, abort instead of proceeding without cached-venv checks."""
    wt = tmp_path / "AssemblyZero-4498"
    wt.mkdir()
    (wt / "pyproject.toml").write_text(MINIMAL_PYPROJECT, encoding="utf-8")
    monkeypatch.setattr(
        awl.subprocess,
        "run",
        lambda *_a, **_kw: subprocess.CompletedProcess(
            args=["poetry"], returncode=1, stdout="", stderr="poetry config broken"
        ),
    )
    with pytest.raises(SystemExit) as exc:
        awl.poetry_env_paths(wt)
    assert exc.value.code == 1
    assert "poetry config broken" in capsys.readouterr().err
    assert len(operator_alerts) == 1
