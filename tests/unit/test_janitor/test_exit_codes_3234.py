"""#3234: a --silent janitor run that fails says why on stderr, and its exit
code tells a wrong working directory from a crash.

Both failure paths used to return 2, so a caller (a scheduled --silent run
most of all) could not branch on the failure class. The working-directory
check runs the real `git rev-parse` as a child process in pytest's tmp_path;
`GIT_CEILING_DIRECTORIES` keeps git from finding a repository above it.
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from tools import run_janitor_workflow as janitor


def _git(repo: Path, *args: str) -> None:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert result.returncode == 0, f"git {' '.join(args)}: {result.stderr}"


@pytest.fixture
def outside_any_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    plain = tmp_path / "plain"
    plain.mkdir()
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    monkeypatch.chdir(plain)
    return plain


@pytest.fixture
def inside_a_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    monkeypatch.chdir(repo)
    return repo


def test_not_a_git_repository_has_its_own_exit_code_and_message_under_silent(
    outside_any_repo, capsys, operator_alerts,
):
    rc = janitor.main(["--silent", "--reporter", "local"])

    out, err = capsys.readouterr()
    assert rc == janitor.EXIT_NOT_A_GIT_REPO == 3
    assert out == ""
    assert "ERROR: not a git repository" in err
    assert len(operator_alerts) == 1
    assert "exit code 3" in operator_alerts[0]["consequence"]


def test_a_crash_keeps_the_fatal_code_and_names_the_exception_under_silent(
    inside_a_repo, capsys, operator_alerts,
):
    with patch.object(janitor, "build_janitor_graph", side_effect=RuntimeError("graph exploded")):
        rc = janitor.main(["--silent", "--reporter", "local"])

    out, err = capsys.readouterr()
    assert rc == janitor.EXIT_FATAL == 2
    assert out == ""
    assert "ERROR: Fatal error (RuntimeError): graph exploded" in err
    assert len(operator_alerts) == 1
    assert "exit code 2" in operator_alerts[0]["consequence"]


def test_the_two_failure_classes_never_share_a_code():
    codes = [janitor.EXIT_CLEAN, janitor.EXIT_UNFIXABLE, janitor.EXIT_FATAL,
             janitor.EXIT_NOT_A_GIT_REPO]
    assert len(set(codes)) == len(codes)


def test_the_docstrings_list_every_exit_code():
    """The docstring named one fatal code for both failure classes."""
    for text in (janitor.__doc__, janitor.main.__doc__):
        for code in ("0", "1", "2", "3"):
            assert f"{code}  " in text or f"({code})" in text, (code, text)
        assert "not inside a" in text
