"""#3176: the two fleet PR tools count each repository by its outcome.

Each tool's ``process_repo`` returns its printed line as a ``RepoLine``, a
``str`` that carries the outcome it is counted under (merged, skipped, would,
errored). ``main`` counts the outcome, never the words of the line, prints a
``total`` and checks that the parts sum to it. A line with no outcome is
counted as errored.

The real ``process_repo``, ``main`` and ``RepoLine`` of each tool run in
process. Only the GitHub boundary functions are replaced, each stub keyed by
repository name; every HTTP request through ``requests`` is refused, so
nothing reaches GitHub.
"""

from __future__ import annotations

import base64
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest
import requests

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import fleet_delete_pr_sentinel as fdps  # noqa: E402
import fleet_set_permission_mode as fspm  # noqa: E402


@contextmanager
def _fake_pat_session(*_args, **_kwargs):
    yield "fake-pat-token"


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


@pytest.fixture(autouse=True)
def _no_http(monkeypatch):
    """Refuse every request: a stub this file forgot must fail, never reach GitHub."""

    def _refuse(*_args, **_kwargs):
        raise AssertionError("a test in this file tried to make a real HTTP request")

    monkeypatch.setattr(requests.Session, "request", _refuse)


def _summary(out: str) -> str:
    lines = [ln for ln in out.splitlines() if ln.startswith("=== Summary ===")]
    assert len(lines) == 1, out
    return lines[0]


def _counts(summary: str) -> dict[str, int]:
    """Each `name: N` pair the summary line prints, read word by word."""
    words = summary.split()
    counts: dict[str, int] = {}
    for word, value in zip(words, words[1:]):
        if word.endswith(":") and value.isdigit():
            counts[word[:-1]] = int(value)
    return counts


def _assert_parts_sum_to_total(summary: str) -> None:
    counts = _counts(summary)
    total = counts.pop("total")
    assert set(counts) == {"merged", "skipped", "would", "errored"}, summary
    assert sum(counts.values()) == total, summary


# ---------------------------------------------------------------------------
# The GitHub boundary of each tool, one shape per repository
# ---------------------------------------------------------------------------

_MUTATORS_FDPS = (
    "create_issue", "get_branch_head", "create_branch",
    "delete_file_on_branch", "create_pr", "wait_for_mergeable", "merge_pr",
)
_MUTATORS_FSPM = (
    "create_issue", "get_branch_head", "create_branch",
    "put_file_on_branch", "create_pr", "wait_for_mergeable", "merge_pr",
)


def _patch_fdps_boundary(monkeypatch, shapes: dict[str, str]) -> None:
    """Stub the sentinel tool's GitHub calls; `shapes` maps repo to its shape."""

    def get_file_info(repo, *_a, **_k):
        return None if shapes[repo] == "absent" else {"sha": "12345678abcd"}

    def find_existing_deletion_pr(repo, *_a, **_k):
        return 5 if shapes[repo] == "open-pr" else None

    def wait_for_mergeable(repo, *_a, **_k):
        return "blocked" if shapes[repo] == "stalled" else "clean"

    def merge_pr(repo, *_a, **_k):
        if shapes[repo] == "merge-failed":
            raise requests.HTTPError("405")
        return "abcdef1234567890"

    monkeypatch.setattr(fdps, "classic_pat_session", _fake_pat_session)
    monkeypatch.setattr(fdps, "get_file_info", get_file_info)
    monkeypatch.setattr(fdps, "find_existing_deletion_pr", find_existing_deletion_pr)
    monkeypatch.setattr(fdps, "create_issue", lambda *_a, **_k: 5)
    monkeypatch.setattr(fdps, "get_branch_head", lambda *_a, **_k: "headsha")
    monkeypatch.setattr(fdps, "create_branch", lambda *_a, **_k: None)
    monkeypatch.setattr(fdps, "delete_file_on_branch", lambda *_a, **_k: None)
    monkeypatch.setattr(fdps, "create_pr", lambda *_a, **_k: 9)
    monkeypatch.setattr(fdps, "wait_for_mergeable", wait_for_mergeable)
    monkeypatch.setattr(fdps, "merge_pr", merge_pr)


def _patch_fspm_boundary(monkeypatch, shapes: dict[str, str]) -> None:
    """Stub the permission-mode tool's GitHub calls; `shapes` maps repo to its shape."""

    def get_file_info(repo, *_a, **_k):
        if shapes[repo] == "absent":
            return None
        return {"content": _b64("{}"), "sha": "12345678"}

    def wait_for_mergeable(repo, *_a, **_k):
        return "dirty" if shapes[repo] == "stalled" else "clean"

    def merge_pr(repo, *_a, **_k):
        if shapes[repo] == "merge-failed":
            raise requests.HTTPError("405")
        return "abcdef1234567890"

    monkeypatch.setattr(fspm, "classic_pat_session", _fake_pat_session)
    monkeypatch.setattr(fspm, "get_file_info", get_file_info)
    monkeypatch.setattr(fspm, "already_set", lambda _c: False)
    monkeypatch.setattr(fspm, "find_existing_pr", lambda *_a, **_k: None)
    monkeypatch.setattr(fspm, "create_issue", lambda *_a, **_k: 2)
    monkeypatch.setattr(fspm, "get_branch_head", lambda *_a, **_k: "sha")
    monkeypatch.setattr(fspm, "create_branch", lambda *_a, **_k: None)
    monkeypatch.setattr(fspm, "put_file_on_branch", lambda *_a, **_k: None)
    monkeypatch.setattr(fspm, "create_pr", lambda *_a, **_k: 8)
    monkeypatch.setattr(fspm, "wait_for_mergeable", wait_for_mergeable)
    monkeypatch.setattr(fspm, "merge_pr", merge_pr)


def _forbid(monkeypatch, module, names) -> list[str]:
    """Replace each mutating call with one that records its name and fails."""
    called: list[str] = []

    def _make(name):
        def _refuse(*_a, **_k):
            called.append(name)
            raise AssertionError(f"{name} must not run in a dry run")
        return _refuse

    for name in names:
        monkeypatch.setattr(module, name, _make(name))
    return called


# ---------------------------------------------------------------------------
# (a) RepoLine: a str that carries a known outcome
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mod", [fdps, fspm], ids=["sentinel", "permission-mode"])
def test_repo_line_refuses_an_unknown_outcome_and_keeps_its_text(mod) -> None:
    with pytest.raises(ValueError) as exc:
        mod.RepoLine("lost", "repo-a: x")
    assert "lost" in str(exc.value)
    assert "merged" in str(exc.value)

    line = mod.RepoLine(mod.MERGED, "repo-a: x")
    assert line == "repo-a: x"
    assert isinstance(line, str)
    assert line.outcome == "merged"


# ---------------------------------------------------------------------------
# The sentinel tool
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("shape", "expected"),
    [
        ("absent", "skipped"),
        ("open-pr", "skipped"),
        ("dry-run", "would"),
        ("stalled", "errored"),
        ("merge-failed", "errored"),
        ("merged", "merged"),
    ],
    ids=["absent", "open-pr", "dry-run", "stalled", "merge-failed", "merged"],
)
def test_sentinel_process_repo_returns_its_outcome(monkeypatch, shape, expected) -> None:
    _patch_fdps_boundary(monkeypatch, {"demo-repo": shape})
    line = fdps.process_repo("demo-repo", "pat", dry_run=(shape == "dry-run"))
    assert line.outcome == expected
    assert line.startswith("demo-repo: ")


def test_sentinel_dry_run_counts_would_and_total(monkeypatch, capsys) -> None:
    _patch_fdps_boundary(monkeypatch, {"repo-a": "present", "repo-b": "present"})
    called = _forbid(monkeypatch, fdps, _MUTATORS_FDPS)
    monkeypatch.setattr(
        sys, "argv",
        ["fleet_delete_pr_sentinel.py", "--repos", "repo-a,repo-b", "--dry-run"],
    )
    rc = fdps.main()
    summary = _summary(capsys.readouterr().out)
    assert rc == 0
    assert called == []
    assert "would: 2" in summary
    assert "total: 2" in summary
    _assert_parts_sum_to_total(summary)


def test_sentinel_mixed_run_parts_sum_to_total(monkeypatch, capsys) -> None:
    _patch_fdps_boundary(monkeypatch, {
        "repo-a": "merged",
        "repo-b": "absent",
        "repo-c": "open-pr",
        "repo-d": "stalled",
        "repo-e": "merge-failed",
    })
    monkeypatch.setattr(
        sys, "argv",
        ["fleet_delete_pr_sentinel.py", "--repos", "repo-a,repo-b,repo-c,repo-d,repo-e"],
    )
    rc = fdps.main()
    summary = _summary(capsys.readouterr().out)
    assert rc == 1
    assert "merged: 1  skipped: 2  would: 0  errored: 2  total: 5" in summary
    _assert_parts_sum_to_total(summary)


def test_sentinel_counts_the_outcome_not_the_words(monkeypatch, capsys, operator_alerts) -> None:
    lines = {
        "repo-a": fdps.RepoLine(fdps.SKIPPED, "repo-a: ERROR in the words only"),
        "repo-b": fdps.RepoLine(fdps.MERGED, "repo-b: done"),
    }
    monkeypatch.setattr(fdps, "classic_pat_session", _fake_pat_session)
    monkeypatch.setattr(fdps, "process_repo", lambda repo, *_a, **_k: lines[repo])
    monkeypatch.setattr(sys, "argv", ["fleet_delete_pr_sentinel.py", "--repos", "repo-a,repo-b"])
    rc = fdps.main()
    captured = capsys.readouterr()
    summary = _summary(captured.out)
    assert rc == 0
    assert "merged: 1  skipped: 1" in summary
    assert "errored: 0" in summary
    assert "finished with" not in captured.err
    assert operator_alerts == []


def test_sentinel_line_without_outcome_is_counted_as_errored(
    monkeypatch, capsys, operator_alerts
) -> None:
    monkeypatch.setattr(fdps, "classic_pat_session", _fake_pat_session)
    monkeypatch.setattr(fdps, "process_repo", lambda *_a, **_k: "repo-a: done")
    monkeypatch.setattr(sys, "argv", ["fleet_delete_pr_sentinel.py", "--repos", "repo-a"])
    rc = fdps.main()
    captured = capsys.readouterr()
    summary = _summary(captured.out)
    assert rc == 1
    assert "no outcome" in captured.err
    assert "errored: 1" in summary
    assert "total: 1" in summary
    assert operator_alerts


# ---------------------------------------------------------------------------
# The permission-mode tool
# ---------------------------------------------------------------------------


def test_permission_mode_dry_run_counts_would_and_total(monkeypatch, capsys) -> None:
    _patch_fspm_boundary(monkeypatch, {"repo-a": "present", "repo-b": "present"})
    called = _forbid(monkeypatch, fspm, _MUTATORS_FSPM)
    rc = fspm.main(["--repos", "repo-a,repo-b", "--dry-run"])
    summary = _summary(capsys.readouterr().out)
    assert rc == 0
    assert called == []
    assert "would: 2" in summary
    assert "total: 2" in summary
    _assert_parts_sum_to_total(summary)


def test_permission_mode_mixed_run_parts_sum_to_total(monkeypatch, capsys) -> None:
    _patch_fspm_boundary(monkeypatch, {
        "repo-a": "merged",
        "repo-b": "absent",
        "repo-c": "stalled",
        "repo-d": "merge-failed",
    })
    rc = fspm.main(["--repos", "repo-a,repo-b,repo-c,repo-d"])
    summary = _summary(capsys.readouterr().out)
    assert rc == 1
    assert "merged: 1  skipped: 1  errored: 2  would: 0  total: 4" in summary
    _assert_parts_sum_to_total(summary)


def test_permission_mode_counts_the_outcome_not_the_words(monkeypatch, capsys) -> None:
    monkeypatch.setattr(fspm, "classic_pat_session", _fake_pat_session)
    monkeypatch.setattr(
        fspm, "process_repo",
        lambda *_a: fspm.RepoLine(fspm.SKIPPED, "repo-a: ERROR in the words only"),
    )
    rc = fspm.main(["--repos", "repo-a"])
    summary = _summary(capsys.readouterr().out)
    assert rc == 0
    assert "errored: 0" in summary


def test_permission_mode_line_without_outcome_is_counted_as_errored(monkeypatch, capsys) -> None:
    monkeypatch.setattr(fspm, "classic_pat_session", _fake_pat_session)
    monkeypatch.setattr(fspm, "process_repo", lambda *_a: "repo-a: done")
    rc = fspm.main(["--repos", "repo-a"])
    assert rc == 1
    assert "no outcome" in capsys.readouterr().err
