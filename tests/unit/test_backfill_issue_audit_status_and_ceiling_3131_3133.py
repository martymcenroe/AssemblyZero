"""The issue-audit backfill counts created and updated truly and fetches every issue.

#3131: the status comes from whether the audit directory existed before the
run, so a dry run reports what the real run would do.
#3133: with no `--limit`, the issue list is asked for up to
`ISSUE_FETCH_CEILING` and a list that reaches the ceiling is refused loudly;
an explicit `--limit` says when it stopped there.

Real `backfill_issue`, `backfill_repo`, `fetch_issues`, `write_audit_files`
and `print_summary` against `tmp_path`. Only the GitHub boundary is replaced:
`run_gh_command` by a recorder, or `fetch_with_backoff` returning no comments.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

import tools.backfill_issue_audit as audit_mod


def _cp(rc: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=["gh"], returncode=rc, stdout=stdout, stderr=stderr)


def _issue(number: int = 7, state: str = "open") -> audit_mod.Issue:
    return audit_mod.Issue(
        number=number,
        title=f"Sample Issue {number}",
        body="Body text",
        state=state,
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-01T00:00:00Z",
        closed_at=None,
        author="dev",
        labels=[],
        assignees=[],
        url=f"https://github.com/owner/repo/issues/{number}",
        comments_url=f"https://github.com/owner/repo/issues/{number}/comments",
    )


def _gh_item(number: int) -> dict:
    """One `gh issue list --json` row, spelled as gh spells an open issue."""
    return {
        "number": number,
        "title": f"Sample Issue {number}",
        "body": "Body text",
        "state": "OPEN",
        "createdAt": "2026-01-01T00:00:00Z",
        "updatedAt": "2026-01-01T00:00:00Z",
        "closedAt": None,
        "author": {"login": "dev"},
        "labels": [],
        "assignees": [],
        "url": f"https://github.com/owner/repo/issues/{number}",
        "comments": [],
    }


class _GhRecorder:
    """Stands in for `run_gh_command`: answers the list call and every comments call."""

    def __init__(self, count: int) -> None:
        self.rows = [_gh_item(n) for n in range(1, count + 1)]
        self.calls: list[tuple[list[str], int]] = []

    def __call__(self, args: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
        self.calls.append((list(args), timeout))
        if args[:2] == ["issue", "list"]:
            return _cp(0, json.dumps(self.rows))
        if args[0] == "api" and args[1].endswith("/comments"):
            return _cp(0, "[]")
        raise AssertionError(f"unexpected gh call: {args}")

    def list_calls(self) -> list[tuple[list[str], int]]:
        return [c for c in self.calls if c[0][:2] == ["issue", "list"]]


# ---------------------------------------------------------------------------
# #3131: created and updated come from whether the directory existed
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("dry_run", "pre_existing", "force", "expected"),
    [
        (False, False, False, "created"),
        (False, True, True, "updated"),
        (True, False, False, "created"),
        (True, True, True, "updated"),
    ],
    ids=["case01", "case02", "case03", "case04"],
)
def test_status_follows_whether_directory_existed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    dry_run: bool,
    pre_existing: bool,
    force: bool,
    expected: str,
) -> None:
    monkeypatch.setattr(audit_mod, "fetch_with_backoff", lambda *_a, **_kw: [])
    issue = _issue()
    audit_dir = audit_mod.get_audit_dir(issue, tmp_path)
    if pre_existing:
        audit_dir.mkdir(parents=True)
        (audit_dir / "001-issue.md").write_text("old\n", encoding="utf-8")

    result = audit_mod.backfill_issue(
        issue, "owner/repo", tmp_path, force=force, dry_run=dry_run, delay=0.0
    )

    assert result.status == expected
    if dry_run and not pre_existing:
        assert not audit_dir.exists()


def test_summary_counts_one_created_and_one_updated(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    recorder = _GhRecorder(2)
    monkeypatch.setattr(audit_mod, "run_gh_command", recorder)
    audit_mod.get_audit_dir(_issue(1, state="OPEN"), tmp_path).mkdir(parents=True)

    results = audit_mod.backfill_repo("owner/repo", tmp_path, force=True, delay=0.0)
    audit_mod.print_summary(results)
    out = capsys.readouterr().out

    assert "Created: 1" in out
    assert "Updated: 1" in out


# ---------------------------------------------------------------------------
# #3133: the list is fetched to its end, or refused at the ceiling
# ---------------------------------------------------------------------------


def test_fetch_asks_for_the_ceiling_with_a_long_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    recorder = _GhRecorder(1)
    monkeypatch.setattr(audit_mod, "run_gh_command", recorder)

    audit_mod.fetch_issues("owner/repo")

    [(args, timeout)] = recorder.list_calls()
    at = args.index("--limit")
    assert args[at + 1] == str(audit_mod.ISSUE_FETCH_CEILING)
    assert "1000" not in args
    assert timeout == 600


def test_list_reaching_the_ceiling_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(audit_mod, "ISSUE_FETCH_CEILING", 2, raising=False)

    monkeypatch.setattr(audit_mod, "run_gh_command", _GhRecorder(2))
    with pytest.raises(RuntimeError) as info:
        audit_mod.fetch_issues("owner/repo")
    text = str(info.value)
    assert "Failed to fetch issues" in text
    assert "2" in text
    assert "rate limit" not in text.lower()
    assert "429" not in text

    monkeypatch.setattr(audit_mod, "run_gh_command", _GhRecorder(1))
    assert len(audit_mod.fetch_issues("owner/repo")) == 1


def test_backfill_stops_loudly_at_the_ceiling(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    operator_alerts: list,
) -> None:
    monkeypatch.setattr(audit_mod, "ISSUE_FETCH_CEILING", 2, raising=False)
    monkeypatch.setattr(audit_mod, "run_gh_command", _GhRecorder(2))

    with pytest.raises(audit_mod._AlertedBackfillError):
        audit_mod.backfill_repo("owner/repo", tmp_path, delay=0.0)

    assert "ERROR:" in capsys.readouterr().err
    assert len(operator_alerts) == 1
    assert not (tmp_path / "docs").exists()


def test_explicit_limit_says_when_it_stopped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(audit_mod, "run_gh_command", _GhRecorder(2))
    audit_mod.backfill_repo("owner/repo", tmp_path, dry_run=True, delay=0.0, limit=2)
    assert "stopped at --limit 2" in capsys.readouterr().out

    audit_mod.backfill_repo("owner/repo", tmp_path, dry_run=True, delay=0.0, limit=5)
    out = capsys.readouterr().out
    assert "Found 2 issues" in out
    assert "stopped" not in out
