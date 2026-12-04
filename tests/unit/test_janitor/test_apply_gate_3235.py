"""#3235: the janitor writes and commits only with --apply.

tools/run_janitor_workflow.py applied every auto-fix and committed it
directly by default; --dry-run was the opt-out. A mutating tool defaults to a
dry run, so --apply is now the one flag that writes and commits, --dry-run is
retired and refused by argparse, and --auto-fix refuses a value it does not
know instead of reading every unknown one as false.

The run tests drive main() inside a real git repository in pytest's
tmp_path: the links probe, its `git ls-files` and the fixer's `git add` and
`git commit` all run as real child processes. Nothing is mocked.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tools import run_janitor_workflow as janitor

BROKEN = "[guide](./guide.md)\n"
FIXED = "[guide](./docs/guide.md)\n"


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert result.returncode == 0, f"git {' '.join(args)}: {result.stderr}"
    return result.stdout.strip()


@pytest.fixture
def repo_with_broken_link(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A committed repository whose README links to a file that moved."""
    repo = tmp_path / "repo"
    repo.mkdir()
    hooks = tmp_path / "no-hooks"
    hooks.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.name", "Janitor Test")
    _git(repo, "config", "user.email", "janitor-test@example.invalid")
    _git(repo, "config", "commit.gpgsign", "false")
    _git(repo, "config", "core.hooksPath", str(hooks))
    (repo / "README.md").write_text(BROKEN, encoding="utf-8")
    (repo / "docs").mkdir()
    (repo / "docs" / "guide.md").write_text("# Guide\n", encoding="utf-8")
    _git(repo, "add", "README.md", "docs/guide.md")
    _git(repo, "commit", "-q", "-m", "initial")
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    monkeypatch.chdir(repo)
    return repo


def test_bare_run_writes_nothing_and_commits_nothing(repo_with_broken_link, capsys, operator_alerts):
    repo = repo_with_broken_link
    head_before = _git(repo, "rev-parse", "HEAD")

    rc = janitor.main(["--scope", "links", "--reporter", "local"])

    out = capsys.readouterr().out
    assert rc == janitor.EXIT_CLEAN
    assert (repo / "README.md").read_text(encoding="utf-8") == BROKEN
    assert _git(repo, "rev-parse", "HEAD") == head_before
    assert _git(repo, "status", "--porcelain") == ""
    assert "dry run" in out
    assert "Would fix: 1" in out
    assert "[DRY RUN] 1 fix(es) not applied; pass --apply" in out
    assert operator_alerts == []


def test_apply_writes_the_fix_and_commits_it(repo_with_broken_link, capsys, operator_alerts):
    repo = repo_with_broken_link
    # #4932: --apply without --create-pr refuses the default branch.
    _git(repo, "switch", "-q", "-c", "janitor-work")
    head_before = _git(repo, "rev-parse", "HEAD")

    rc = janitor.main(["--scope", "links", "--reporter", "local", "--apply"])

    out = capsys.readouterr().out
    assert rc == janitor.EXIT_CLEAN
    assert (repo / "README.md").read_text(encoding="utf-8") == FIXED
    assert _git(repo, "rev-parse", "HEAD~1") == head_before
    assert _git(repo, "status", "--porcelain") == ""
    assert "Fixed:     1" in out
    assert "dry run" not in out
    assert operator_alerts == []


def test_bare_run_state_is_a_dry_run(repo_with_broken_link):
    state = janitor.build_initial_state(janitor.parse_args([]))
    assert state["dry_run"] is True


def test_apply_state_is_not_a_dry_run(repo_with_broken_link):
    state = janitor.build_initial_state(janitor.parse_args(["--apply"]))
    assert state["dry_run"] is False


def test_dry_run_flag_is_retired_and_refused(capsys):
    with pytest.raises(SystemExit) as exc:
        janitor.parse_args(["--dry-run"])
    assert exc.value.code == 2
    assert "unrecognized arguments: --dry-run" in capsys.readouterr().err


@pytest.mark.parametrize("value", ["ture", "", "maybe", "off"])
def test_auto_fix_refuses_an_unknown_value(value, capsys):
    with pytest.raises(SystemExit) as exc:
        janitor.parse_args(["--auto-fix", value])
    assert exc.value.code == 2
    assert "invalid value" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("value", "expected"),
    [("true", True), ("TRUE", True), ("1", True), ("yes", True),
     ("false", False), ("False", False), ("0", False), ("no", False)],
)
def test_auto_fix_reads_the_known_values(value, expected):
    assert janitor.parse_args(["--auto-fix", value]).auto_fix is expected


def test_help_names_apply_and_not_dry_run(capsys):
    with pytest.raises(SystemExit):
        janitor.parse_args(["--help"])
    out = capsys.readouterr().out
    assert "--apply" in out
    assert "--dry-run" not in out
