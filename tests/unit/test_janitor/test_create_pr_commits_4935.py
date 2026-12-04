"""#4935: `--apply --create-pr` commits its fixes on the branch it pushes.

`create_fix_pr` ran `git checkout -b`, `git push` and `gh pr create` with no
`git add` or `git commit` between them, and `n1_fixer` skipped its own commit
whenever `create_pr` was set. The pushed branch pointed at the commit the run
started from, the fixed files stayed uncommitted in the working tree, and the
pull request it asked for held no change.

Every test drives main() inside a real git repository in pytest's tmp_path
whose `origin` is a bare repository in tmp_path: the links probe, the fixer's
`git add` and `git commit`, the branch and the push all run as real child
processes. `gh` is a stand-in on PATH that answers `pr create` with a URL and
logs every call, so nothing reaches GitHub.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from assemblyzero.workflows.janitor import graph
from tools import run_janitor_workflow as janitor

BROKEN = "[guide](./guide.md)\n"
FIXED = "[guide](./docs/guide.md)\n"
APPLY_PR = ["--scope", "links", "--reporter", "local", "--apply", "--create-pr"]
PR_URL = "https://github.invalid/owner/repo/pull/77"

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


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    assert result.returncode == 0, f"git {' '.join(args)}: {result.stderr}"
    return result.stdout.strip()


def make_repo_with_origin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """A committed repository on main, README linking to a moved file, a bare origin."""
    repo = tmp_path / "repo"
    repo.mkdir()
    hooks = tmp_path / "no-hooks"
    hooks.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "Janitor Test")
    git(repo, "config", "user.email", "janitor-test@example.invalid")
    git(repo, "config", "commit.gpgsign", "false")
    git(repo, "config", "core.hooksPath", str(hooks))
    (repo / "README.md").write_text(BROKEN, encoding="utf-8")
    (repo / "docs").mkdir()
    (repo / "docs" / "guide.md").write_text("# Guide\n", encoding="utf-8")
    git(repo, "add", "README.md", "docs/guide.md")
    git(repo, "commit", "-q", "-m", "initial")

    origin = tmp_path / "origin.git"
    subprocess.run(
        ["git", "init", "-q", "--bare", "-b", "main", str(origin)],
        capture_output=True, text=True, check=True,
    )
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-q", "origin", "HEAD:refs/heads/main")
    git(repo, "fetch", "-q", "origin")
    git(repo, "remote", "set-head", "origin", "--auto")

    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    monkeypatch.chdir(repo)
    return repo, origin


def stand_in_gh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Put the stand-in gh first on PATH; return the file it logs its calls to."""
    gh_bin = tmp_path / "gh-bin"
    gh_bin.mkdir()
    gh = gh_bin / "gh"
    gh.write_text(f"#!{sys.executable}\n" + STAND_IN_GH, encoding="utf-8")
    gh.chmod(0o755)
    gh_log = tmp_path / "gh-calls.txt"
    gh_log.write_text("", encoding="utf-8")
    monkeypatch.setenv("GH_STANDIN_LOG", str(gh_log))
    monkeypatch.setenv("PATH", str(gh_bin) + os.pathsep + os.environ.get("PATH", ""))
    return gh_log


def pushed_janitor_branch(origin: Path) -> str:
    """The one janitor branch in the bare origin."""
    listed = git(origin, "for-each-ref", "--format=%(refname:short)", "refs/heads/janitor/")
    branches = [line for line in listed.splitlines() if line]
    assert len(branches) == 1, branches
    return branches[0]


def test_requirement_1_pushed_branch_carries_one_commit_with_the_fix(
    tmp_path, monkeypatch, capsys, operator_alerts
):
    repo, origin = make_repo_with_origin(tmp_path, monkeypatch)
    gh_log = stand_in_gh(tmp_path, monkeypatch)
    main_before = git(repo, "rev-parse", "main")

    rc = janitor.main(APPLY_PR)

    err = capsys.readouterr().err
    assert rc == janitor.EXIT_CLEAN, err
    assert "pr create" in gh_log.read_text(encoding="utf-8").splitlines()
    branch = pushed_janitor_branch(origin)
    assert git(origin, "rev-list", "--count", f"main..{branch}") == "1"
    assert git(origin, "diff", "--name-only", f"main..{branch}").splitlines() == ["README.md"]
    assert git(origin, "show", f"{branch}:README.md") + "\n" == FIXED
    assert git(origin, "rev-parse", "main") == main_before
    assert git(repo, "rev-parse", "main") == main_before


def test_requirement_2_working_tree_is_clean_after_the_run(
    tmp_path, monkeypatch, capsys, operator_alerts
):
    repo, _origin = make_repo_with_origin(tmp_path, monkeypatch)
    stand_in_gh(tmp_path, monkeypatch)

    rc = janitor.main(APPLY_PR)

    assert rc == janitor.EXIT_CLEAN, capsys.readouterr().err
    assert git(repo, "status", "--porcelain") == ""
    assert (repo / "README.md").read_text(encoding="utf-8") == FIXED


def test_no_changed_file_opens_no_pull_request(tmp_path, monkeypatch, capsys, operator_alerts):
    """A fixer run that changed no file pushes no branch and asks for no pull request."""
    repo, origin = make_repo_with_origin(tmp_path, monkeypatch)
    gh_log = stand_in_gh(tmp_path, monkeypatch)
    state = {
        "repo_root": str(repo),
        "dry_run": False,
        "create_pr": True,
        "all_findings": [],
    }

    out = graph.n1_fixer(state)

    assert "exit_code" not in out, out
    assert gh_log.read_text(encoding="utf-8") == ""
    assert git(origin, "for-each-ref", "refs/heads/janitor/") == ""
    assert git(repo, "branch", "--show-current") == "main"
    assert "no pull request" in capsys.readouterr().out
