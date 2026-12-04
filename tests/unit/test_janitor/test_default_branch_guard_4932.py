"""#4932: `--apply` refuses to commit on the default branch.

`tools/run_janitor_workflow.py --apply` committed its fixes on whatever branch
was checked out, the default branch included, outside the pull-request path.
With `--apply` and without `--create-pr` it now refuses, before any file is
written, on the remote's default branch (origin/HEAD), on `main` or `master`
whatever the remote says, and on a detached HEAD, where it cannot tell which
branch the commit would land on. It says why on stderr and exits 4.

Every test drives main() inside a real git repository in pytest's tmp_path:
the links probe, `git ls-files`, the fixer's `git add` and `git commit`, and
the branch reads all run as real child processes. The one test that opens a
pull request pushes to a bare repository in tmp_path and answers `gh` with a
stand-in on PATH, so nothing reaches GitHub.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tools import run_janitor_workflow as janitor

BROKEN = "[guide](./guide.md)\n"
FIXED = "[guide](./docs/guide.md)\n"
APPLY = ["--scope", "links", "--reporter", "local", "--apply"]
PR_URL = "https://github.invalid/owner/repo/pull/55"

STAND_IN_GH = '''
import os
import sys

args = sys.argv[1:]
with open(os.environ["GH_STANDIN_LOG"], "a", encoding="utf-8") as log:
    log.write(" ".join(args[:2]) + "\\n")
if args[:2] == ["pr", "create"]:
    sys.stdout.write("''' + PR_URL + '''\\n")
    sys.exit(0)
sys.stderr.write("stand-in gh refuses: " + " ".join(args) + "\\n")
sys.exit(1)
'''


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert result.returncode == 0, f"git {' '.join(args)}: {result.stderr}"
    return result.stdout.strip()


def _make_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, branch: str) -> Path:
    """A committed repository on `branch` whose README links to a moved file."""
    repo = tmp_path / "repo"
    repo.mkdir()
    hooks = tmp_path / "no-hooks"
    hooks.mkdir()
    _git(repo, "init", "-q", "-b", branch)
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


def _add_bare_origin(tmp_path: Path, repo: Path, default_branch: str) -> Path:
    """A bare repository in tmp_path as origin, its HEAD on `default_branch`."""
    origin = tmp_path / "origin.git"
    subprocess.run(
        ["git", "init", "-q", "--bare", "-b", default_branch, str(origin)],
        capture_output=True, text=True, check=True,
    )
    _git(repo, "remote", "add", "origin", str(origin))
    _git(repo, "push", "-q", "origin", f"HEAD:refs/heads/{default_branch}")
    _git(repo, "fetch", "-q", "origin")
    _git(repo, "remote", "set-head", "origin", "--auto")
    return origin


def _assert_untouched(repo: Path, head_before: str) -> None:
    assert (repo / "README.md").read_text(encoding="utf-8") == BROKEN
    assert _git(repo, "rev-parse", "HEAD") == head_before
    assert _git(repo, "status", "--porcelain") == ""


@pytest.mark.parametrize("branch", ["main", "master"])
def test_requirement_1_apply_on_main_or_master_is_refused(
    branch, tmp_path, monkeypatch, capsys, operator_alerts
):
    """Requirement 1: no --create-pr, on the default branch: refuse, say why, exit non-zero."""
    repo = _make_repo(tmp_path, monkeypatch, branch)
    head_before = _git(repo, "rev-parse", "HEAD")

    rc = janitor.main(APPLY)

    err = capsys.readouterr().err
    assert rc != 0
    assert rc == janitor.EXIT_REFUSED_BRANCH
    _assert_untouched(repo, head_before)
    assert f"'{branch}'" in err
    assert "default branch" in err
    assert "--create-pr" in err
    assert len(operator_alerts) == 1
    assert "exit code 4" in operator_alerts[0]["consequence"]


def test_requirement_1_apply_on_the_remotes_default_branch_is_refused(
    tmp_path, monkeypatch, capsys, operator_alerts
):
    """A default branch named neither main nor master is read from origin/HEAD."""
    repo = _make_repo(tmp_path, monkeypatch, "trunk")
    _add_bare_origin(tmp_path, repo, "trunk")
    assert _git(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD") == "origin/trunk"
    head_before = _git(repo, "rev-parse", "HEAD")

    rc = janitor.main(APPLY)

    err = capsys.readouterr().err
    assert rc != 0
    assert rc == janitor.EXIT_REFUSED_BRANCH
    _assert_untouched(repo, head_before)
    assert "'trunk'" in err
    assert "default branch" in err


def test_apply_on_a_detached_head_is_refused(tmp_path, monkeypatch, capsys, operator_alerts):
    """Left open by the issue; the reversible default: refuse, since no branch can be named."""
    repo = _make_repo(tmp_path, monkeypatch, "main")
    _git(repo, "switch", "-q", "--detach", "HEAD")
    head_before = _git(repo, "rev-parse", "HEAD")

    rc = janitor.main(APPLY)

    err = capsys.readouterr().err
    assert rc != 0
    assert rc == janitor.EXIT_REFUSED_BRANCH
    _assert_untouched(repo, head_before)
    assert "detached HEAD" in err


def test_requirement_2_apply_on_a_feature_branch_commits_there(
    tmp_path, monkeypatch, capsys, operator_alerts
):
    """Requirement 2: on any other branch --apply commits as before (passes before and after)."""
    repo = _make_repo(tmp_path, monkeypatch, "main")
    main_before = _git(repo, "rev-parse", "main")
    _git(repo, "switch", "-q", "-c", "janitor-work")

    rc = janitor.main(APPLY)

    assert rc == janitor.EXIT_CLEAN
    assert (repo / "README.md").read_text(encoding="utf-8") == FIXED
    assert _git(repo, "branch", "--show-current") == "janitor-work"
    assert _git(repo, "rev-parse", "HEAD~1") == main_before
    assert _git(repo, "rev-parse", "main") == main_before
    assert _git(repo, "status", "--porcelain") == ""
    assert operator_alerts == []


def test_a_dry_run_on_main_is_not_refused(tmp_path, monkeypatch, capsys, operator_alerts):
    """The guard is for --apply only: a bare run on main previews as before."""
    repo = _make_repo(tmp_path, monkeypatch, "main")
    head_before = _git(repo, "rev-parse", "HEAD")

    rc = janitor.main(["--scope", "links", "--reporter", "local"])

    assert rc == janitor.EXIT_CLEAN
    _assert_untouched(repo, head_before)
    assert "default branch" not in capsys.readouterr().err


def test_create_pr_on_main_is_not_refused(tmp_path, monkeypatch, capsys, operator_alerts):
    """--create-pr moves off the default branch itself, so the guard lets it through."""
    repo = _make_repo(tmp_path, monkeypatch, "main")
    origin = _add_bare_origin(tmp_path, repo, "main")
    gh_bin = tmp_path / "gh-bin"
    gh_bin.mkdir()
    gh = gh_bin / "gh"
    gh.write_text(f"#!{sys.executable}\n" + STAND_IN_GH, encoding="utf-8")
    gh.chmod(0o755)
    gh_log = tmp_path / "gh-calls.txt"
    gh_log.write_text("", encoding="utf-8")
    monkeypatch.setenv("GH_STANDIN_LOG", str(gh_log))
    monkeypatch.setenv("PATH", str(gh_bin) + os.pathsep + os.environ.get("PATH", ""))
    main_before = _git(repo, "rev-parse", "main")

    rc = janitor.main(APPLY + ["--create-pr"])

    err = capsys.readouterr().err
    assert rc == janitor.EXIT_CLEAN, err
    assert "default branch" not in err
    assert "pr create" in gh_log.read_text(encoding="utf-8").splitlines()
    assert _git(repo, "rev-parse", "main") == main_before
    assert _git(repo, "branch", "--show-current").startswith("janitor/fixes-")
    pushed = subprocess.run(
        ["git", "-C", str(origin), "branch", "--list", "janitor/fixes-*"],
        capture_output=True, text=True, check=True,
    ).stdout
    assert "janitor/fixes-" in pushed


def test_the_refusal_has_its_own_exit_code_and_the_docstrings_list_it():
    codes = [janitor.EXIT_CLEAN, janitor.EXIT_UNFIXABLE, janitor.EXIT_FATAL,
             janitor.EXIT_NOT_A_GIT_REPO, janitor.EXIT_REFUSED_BRANCH]
    assert janitor.EXIT_REFUSED_BRANCH == 4
    assert len(set(codes)) == len(codes)
    for text in (janitor.__doc__, janitor.main.__doc__):
        assert "4  " in text or "(4)" in text, text
        assert "default branch" in text
