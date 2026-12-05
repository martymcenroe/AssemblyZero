"""#3167: the GEMINI.md cleanup previews its cut, bounds it, and merges only with --merge.

A bare git repository in tmp_path stands in for the GitHub remote. Only the
GitHub boundary is replaced: the Contents read (``get_gemini_md``), the token,
the mergeable poll and the ``gh`` commands inside ``_run``. Every ``git``
command goes through the tool's own ``_run``, so clone, branch, add, commit and
push run for real against the bare repository.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import fix_gemini_ack as fga  # noqa: E402

DOC = (
    "# GEMINI.md\n\nIntro.\n\n## Session Initialization (The Handshake)\n"
    "Say ACK.\nHALT until the user replies.\n\n## Rules\nKeep this.\n"
)
PR_URL = "https://github.com/o/repo-a/pull/7"
REUSED_PR_URL = "https://github.com/o/repo-a/pull/9"


def _tail_doc(body_lines: int) -> str:
    """A handshake section that is the file's last, so the cut runs to EOF."""
    body = "".join(f"line {i}\n" for i in range(1, body_lines + 1))
    return "# GEMINI.md\n\n## Session Initialization\n" + body


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True)


def _no_run(cmd, cwd=None):
    pytest.fail(f"_run must not be called on this path: {cmd}")


def _no_wait(_repo, _number, _token):
    pytest.fail("_wait_mergeable must not be called without --merge")


@pytest.fixture
def remote(tmp_path, monkeypatch):
    """Install a real bare remote and a gh boundary that records every command."""
    for var, val in (
        ("GIT_AUTHOR_NAME", "Test Author"),
        ("GIT_AUTHOR_EMAIL", "author@example.invalid"),
        ("GIT_COMMITTER_NAME", "Test Committer"),
        ("GIT_COMMITTER_EMAIL", "committer@example.invalid"),
    ):
        monkeypatch.setenv(var, val)
    temp_root = tmp_path / "tmp"
    temp_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp_root))
    monkeypatch.setattr(fga, "_gh_token", lambda: "tok")

    bare = tmp_path / "remote.git"
    real_run = fga._run
    calls: list[list[str]] = []

    def install(seed: str = DOC, open_pr: str = "", api_text: str | None = None):
        _git("init", "--bare", "--initial-branch=main", str(bare))
        work = tmp_path / "seed-work"
        _git("init", "--initial-branch=main", str(work))
        (work / "GEMINI.md").write_text(seed, encoding="utf-8")
        _git("-C", str(work), "add", "GEMINI.md")
        _git("-C", str(work), "commit", "-m", "seed")
        _git("-C", str(work), "push", str(bare), "HEAD:refs/heads/main")

        def fake_run(cmd, cwd=None):
            calls.append(list(cmd))
            if cmd[0] == "git":
                return real_run(cmd, cwd=cwd)
            if cmd[:3] == ["gh", "repo", "clone"]:
                return real_run(["git", "clone", str(bare), cmd[4]])
            if cmd[:3] == ["gh", "pr", "list"]:
                return subprocess.CompletedProcess(cmd, 0, open_pr + "\n" if open_pr else "", "")
            if cmd[:3] == ["gh", "pr", "create"]:
                return subprocess.CompletedProcess(cmd, 0, PR_URL + "\n", "")
            if cmd[:3] == ["gh", "pr", "merge"]:
                return subprocess.CompletedProcess(cmd, 0, "", "")
            raise AssertionError(f"unexpected command: {cmd}")

        monkeypatch.setattr(fga, "_run", fake_run)
        text = seed if api_text is None else api_text
        monkeypatch.setattr(fga, "get_gemini_md", lambda _repo, _token: text)
        return bare, calls

    return install


def _branch_file(bare: Path) -> str:
    return _git("-C", str(bare), "show", f"{fga.BRANCH}:GEMINI.md").stdout


def _bare_has_branch(bare: Path) -> bool:
    out = _git("-C", str(bare), "branch", "--list", fga.BRANCH).stdout
    return fga.BRANCH in out


# (a) the dry run prints the removed-line count and a unified diff
def test_dry_run_prints_count_and_unified_diff(monkeypatch) -> None:
    monkeypatch.setattr(fga, "_run", _no_run)
    monkeypatch.setattr(fga, "get_gemini_md", lambda _r, _t: DOC)
    out = fga.fix_repo("repo-a", "tok", apply=False)
    assert out.startswith("repo-a: WOULD remove 4 line(s) from GEMINI.md")
    lines = out.splitlines()
    assert "-Say ACK." in lines
    assert "-## Session Initialization (The Handshake)" in lines
    assert "-## Rules" not in lines


# (b) a cut over the bound refuses the repo, in a dry run too
def test_cut_over_bound_is_refused(monkeypatch, capsys, operator_alerts) -> None:
    seed = _tail_doc(45)
    with pytest.raises(fga.CutTooLargeError) as exc:
        fga.plan_cut("repo-a", seed)
    msg = str(exc.value)
    assert "repo-a" in msg and "46" in msg and "40" in msg

    monkeypatch.setattr(fga, "_gh_token", lambda: "tok")
    monkeypatch.setattr(fga, "_run", _no_run)
    monkeypatch.setattr(fga, "get_gemini_md", lambda _r, _t: seed)
    rc = fga.main(["--repo", "repo-a"])
    assert rc == 1
    assert "ERROR: repo-a" in capsys.readouterr().err
    assert any(
        a.get("repo") == "repo-a" or "repo-a" in a.get("cause", "")
        for a in operator_alerts
    )


# (b) on the apply path the over-bound repo is refused before anything is cloned
def test_cut_over_bound_with_apply_clones_nothing(
    remote, monkeypatch, capsys, operator_alerts
) -> None:
    bare, calls = remote(seed=_tail_doc(45))
    monkeypatch.setattr(fga, "_wait_mergeable", _no_wait)
    rc = fga.main(["--repo", "repo-a", "--apply"])
    assert rc == 1
    assert calls == []
    assert not _bare_has_branch(bare)
    assert "CutTooLargeError" in capsys.readouterr().err


# default 5: the bound is checked again on the cloned text, which is what is pushed
def test_cloned_text_over_bound_is_refused_before_push(remote, monkeypatch) -> None:
    bare, calls = remote(seed=_tail_doc(45), api_text=DOC)
    monkeypatch.setattr(fga, "_wait_mergeable", _no_wait)
    with pytest.raises(fga.CutTooLargeError):
        fga.fix_repo("repo-a", "tok", apply=True)
    assert [c[:3] for c in calls if c[0] == "gh"] == [
        ["gh", "pr", "list"],
        ["gh", "repo", "clone"],
    ]
    assert not any(c[0] == "git" and "push" in c for c in calls)
    assert not _bare_has_branch(bare)


# (c) a cut of exactly the bound passes
def test_cut_of_exactly_forty_lines_passes(monkeypatch) -> None:
    seed = _tail_doc(39)
    fixed, removed = fga.plan_cut("repo-a", seed)
    assert removed == 40
    assert fixed == "# GEMINI.md\n\n"
    monkeypatch.setattr(fga, "_run", _no_run)
    monkeypatch.setattr(fga, "get_gemini_md", lambda _r, _t: seed)
    assert "WOULD remove 40 line(s)" in fga.fix_repo("repo-a", "tok", apply=False)


# (d) --apply opens the PR and merges none
def test_apply_without_merge_opens_pr_and_merges_none(remote, monkeypatch) -> None:
    bare, calls = remote()
    monkeypatch.setattr(fga, "_wait_mergeable", _no_wait)
    out = fga.fix_repo("repo-a", "tok", apply=True)
    assert PR_URL in out
    assert "not merged" in out
    assert not any(c[:3] == ["gh", "pr", "merge"] for c in calls)
    pushed = _branch_file(bare)
    assert "## Rules" in pushed
    assert "Session Initialization" not in pushed


# (e) --apply --merge waits and squash-merges the PR it opened
def test_apply_with_merge_squash_merges(remote, monkeypatch) -> None:
    bare, calls = remote()
    monkeypatch.setattr(fga, "_wait_mergeable", lambda _r, _n, _t: "clean")
    out = fga.fix_repo("repo-a", "tok", apply=True, merge=True)
    assert out.startswith("repo-a: fixed via")
    assert calls[-1][:4] == ["gh", "pr", "merge", "7"]
    assert "--squash" in calls[-1]
    assert "## Rules" in _branch_file(bare)


# (f) a PR an earlier --apply left open is reused: no clone, no push
def test_open_pr_is_reused_for_merge(remote, monkeypatch) -> None:
    bare, calls = remote(open_pr=REUSED_PR_URL)
    waited: list[str] = []

    def wait(_repo, number, _token):
        waited.append(number)
        return "clean"

    monkeypatch.setattr(fga, "_wait_mergeable", wait)
    out = fga.fix_repo("repo-a", "tok", apply=True, merge=True)
    assert out == f"repo-a: fixed via {REUSED_PR_URL}"
    assert waited == ["9"]
    assert not any(c[:3] == ["gh", "repo", "clone"] for c in calls)
    assert not any(c[0] == "git" and "push" in c for c in calls)
    assert calls[-1][:4] == ["gh", "pr", "merge", "9"]
    assert not _bare_has_branch(bare)


def test_open_pr_is_reported_without_merge(remote, monkeypatch) -> None:
    _bare, calls = remote(open_pr=REUSED_PR_URL)
    monkeypatch.setattr(fga, "_wait_mergeable", _no_wait)
    out = fga.fix_repo("repo-a", "tok", apply=True)
    assert "already open" in out
    assert REUSED_PR_URL in out
    assert "not merged" in out
    assert not any(c[:3] == ["gh", "repo", "clone"] for c in calls)
    assert not any(c[:3] == ["gh", "pr", "merge"] for c in calls)


# (g) --merge without --apply is a command-line error, before any token is read
def test_merge_without_apply_is_a_usage_error(monkeypatch, capsys) -> None:
    def no_token():
        pytest.fail("_gh_token must not be called when the command line is refused")

    monkeypatch.setattr(fga, "_gh_token", no_token)
    with pytest.raises(SystemExit) as exc:
        fga.main(["--fleet", "--merge"])
    assert exc.value.code == 2
    assert "--merge requires --apply" in capsys.readouterr().err


# (h) the closing lines say what was and was not merged
def test_dry_run_closing_line_names_merge_flag(monkeypatch, capsys) -> None:
    monkeypatch.setattr(fga, "_gh_token", lambda: "tok")
    monkeypatch.setattr(fga, "_run", _no_run)
    monkeypatch.setattr(fga, "get_gemini_md", lambda _r, _t: DOC)
    assert fga.main(["--repo", "repo-a"]) == 0
    assert "nothing is merged without --merge" in capsys.readouterr().out


def test_apply_closing_line_says_none_merged(remote, monkeypatch, capsys) -> None:
    _bare, calls = remote()
    monkeypatch.setattr(fga, "_wait_mergeable", _no_wait)
    assert fga.main(["--repo", "repo-a", "--apply"]) == 0
    assert "none merged" in capsys.readouterr().out
    assert not any(c[:3] == ["gh", "pr", "merge"] for c in calls)


# (i) a repo without GEMINI.md is skipped in the dry run, nothing run
def test_dry_run_without_gemini_md_is_skipped(monkeypatch) -> None:
    monkeypatch.setattr(fga, "_run", _no_run)
    monkeypatch.setattr(fga, "get_gemini_md", lambda _r, _t: None)
    assert fga.fix_repo("repo-a", "tok", apply=False) == "repo-a: no GEMINI.md (skipped)"
