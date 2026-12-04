"""#2972: setup_lld_worktree measures what it adopts, and says which it did.

Real git in ``tmp_path`` throughout, in the fixture shape of
``test_git_operations_loud_failure.py``: a ``main`` and an ``arc`` branch and
no remote, so ``lld_start_point(repo, "arc")`` resolves to the local ``arc``.
Nothing is patched.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from assemblyzero.workflows.requirements import git_operations as go
from assemblyzero.workflows.requirements.nodes.analyze_codebase import analyze_codebase


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "t")
    (root / "README.md").write_text("seed\n", encoding="utf-8")
    (root / "src").mkdir()
    (root / "src" / "base.py").write_text("def on_the_arc():\n    return 1\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "seed")
    _git(root, "branch", "arc")
    (root / "data").mkdir()
    return root


def _commit_on(repo: Path, branch: str, name: str) -> None:
    """One commit on ``branch`` (made through a throwaway worktree)."""
    tree = repo.parent / f"scratch-{branch}"
    _git(repo, "worktree", "add", "-q", str(tree), branch)
    (tree / name).write_text("own work\n", encoding="utf-8")
    _git(tree, "add", "-A")
    _git(tree, "commit", "-q", "-m", f"own work on {branch}")
    _git(repo, "worktree", "remove", str(tree))


# ---- path two: the branch exists, the worktree does not -----------------------


def test_a_a_leftover_branch_with_commits_of_its_own_is_refused(repo):
    _git(repo, "branch", "7-lld", "arc")
    _commit_on(repo, "7-lld", "own.txt")

    with pytest.raises(go.GitOperationError) as raised:
        go.setup_lld_worktree(repo, 7, base_branch="arc")

    message = str(raised.value)
    assert "7-lld" in message
    assert "1 commit(s)" in message
    assert "'arc'" in message
    assert not go.lld_worktree_path_for(repo, 7).exists()


def test_b_a_pointer_identical_leftover_is_adopted_and_says_so(repo):
    _git(repo, "branch", "7-lld", "arc")
    report: list[str] = []

    path, branch = go.setup_lld_worktree(repo, 7, base_branch="arc", report=report)

    assert branch == "7-lld"
    assert path.is_dir()
    assert report == ["adopted leftover branch 7-lld (pointer-identical to arc)"]


# ---- path one: the worktree directory exists ---------------------------------


def test_c_an_existing_worktree_on_another_branch_is_refused(repo):
    path, _ = go.setup_lld_worktree(repo, 8, base_branch="arc")
    _git(path, "switch", "-q", "-c", "elsewhere")

    with pytest.raises(go.GitOperationError) as raised:
        go.setup_lld_worktree(repo, 8, base_branch="arc")

    message = str(raised.value)
    assert str(path) in message
    assert "elsewhere" in message
    assert "8-lld" in message


def test_d_an_existing_worktree_ahead_of_the_arc_is_reused(repo):
    """Guard: finalize's draft commits ride ahead of the arc; that is reuse."""
    path, _ = go.setup_lld_worktree(repo, 8, base_branch="arc")
    (path / "LLD-008.md").write_text("# draft\n", encoding="utf-8")
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "draft")
    report: list[str] = []

    again, branch = go.setup_lld_worktree(repo, 8, base_branch="arc", report=report)

    assert (again, branch) == (path, "8-lld")
    assert report == [f"adopted existing worktree {path} on 8-lld"]


def test_d_a_second_call_on_a_fresh_worktree_is_reused(repo):
    first, _ = go.setup_lld_worktree(repo, 9, base_branch="arc")
    second, _ = go.setup_lld_worktree(repo, 9, base_branch="arc")
    assert first == second


def test_e_an_existing_worktree_with_a_detached_head_is_refused(repo):
    path, _ = go.setup_lld_worktree(repo, 8, base_branch="arc")
    _git(path, "switch", "-q", "--detach", "HEAD")

    with pytest.raises(go.GitOperationError) as raised:
        go.setup_lld_worktree(repo, 8, base_branch="arc")

    message = str(raised.value)
    assert str(path) in message
    assert "detached" in message
    assert "8-lld" in message


def test_e_an_existing_worktree_off_the_arc_is_refused(repo):
    """The worktree holds 8-lld, but 8-lld no longer descends from the arc."""
    path, _ = go.setup_lld_worktree(repo, 8, base_branch="arc")
    (repo / "arc-moved.txt").write_text("the arc moved on\n", encoding="utf-8")
    _git(repo, "switch", "-q", "arc")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "arc moves")
    _git(repo, "switch", "-q", "main")
    # Rewrite 8-lld onto a history the arc is not in.
    _git(path, "switch", "-q", "--orphan", "tmp-orphan")
    (path / "x.txt").write_text("x\n", encoding="utf-8")
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "unrelated")
    _git(path, "branch", "-f", "8-lld", "tmp-orphan")
    _git(path, "switch", "-q", "8-lld")

    with pytest.raises(go.GitOperationError) as raised:
        go.setup_lld_worktree(repo, 8, base_branch="arc")

    message = str(raised.value)
    assert str(path) in message
    assert "8-lld" in message
    assert "arc" in message


# ---- the [BASE] line in analyze_codebase -------------------------------------


def _analyze(repo: Path, issue: int) -> dict:
    return analyze_codebase({
        "repo_path": str(repo), "issue_number": issue, "base_branch": "arc",
        "issue_text": "add a thing to base.py",
    })


def _base_lines(out: str) -> list[str]:
    return [line.strip() for line in out.splitlines() if "[BASE]" in line]


def test_f_the_base_line_says_which_of_the_three_happened(repo, capsys):
    path_cut = go.lld_worktree_path_for(repo, 21)
    assert not _analyze(repo, 21).get("error_message")
    cut = _base_lines(capsys.readouterr().out)
    assert cut == [f"[BASE] LLD analysis reads origin/arc via {path_cut}"]

    _git(repo, "branch", "22-lld", "arc")
    path_adopted = go.lld_worktree_path_for(repo, 22)
    assert not _analyze(repo, 22).get("error_message")
    adopted = _base_lines(capsys.readouterr().out)
    assert len(adopted) == 1
    assert adopted[0].startswith("[BASE] ")
    assert "adopted leftover branch 22-lld (pointer-identical to arc)" in adopted[0]
    assert str(path_adopted) in adopted[0]
    assert "reads origin/arc" not in adopted[0]

    assert not _analyze(repo, 21).get("error_message")
    reused = _base_lines(capsys.readouterr().out)
    assert len(reused) == 1
    assert reused[0].startswith("[BASE] ")
    assert f"adopted existing worktree {path_cut} on 21-lld" in reused[0]
    assert "reads origin/arc" not in reused[0]


# ---- no base: today's behaviour exactly ---------------------------------------


def test_g_without_a_base_the_old_behaviour_is_kept(repo):
    path, branch = go.setup_lld_worktree(repo, 9)
    assert branch == "9-lld"
    assert path.is_dir()
    assert _git(repo, "rev-parse", "9-lld") == _git(repo, "rev-parse", "main")
    again, _ = go.setup_lld_worktree(repo, 9)
    assert again == path
