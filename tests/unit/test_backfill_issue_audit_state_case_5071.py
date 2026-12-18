"""The issue-audit backfill reads the upper-case state `gh` returns (#5071).

`gh issue list --json state` spells the state `OPEN` or `CLOSED`. The backfill
compared it with lower-case `"open"`, so every real issue was filed under
`docs/audit/done/` and every progress row printed `[CLOSED]`.

Real `fetch_issues`, `get_audit_dir` and `backfill_repo` against `tmp_path`.
Only the GitHub boundary (`run_gh_command`) is replaced by a recorder that
answers as `gh` does.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

import tools.backfill_issue_audit as audit_mod


def _cp(stdout: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=["gh"], returncode=0, stdout=stdout, stderr="")


def _row(number: int, state: str) -> dict:
    return {
        "number": number,
        "title": f"Sample Issue {number}",
        "body": "Body text",
        "state": state,
        "createdAt": "2026-01-01T00:00:00Z",
        "updatedAt": "2026-01-01T00:00:00Z",
        "closedAt": None,
        "author": {"login": "dev"},
        "labels": [],
        "assignees": [],
        "url": f"https://github.com/owner/repo/issues/{number}",
        "comments": [],
    }


def _fake_gh(args: list[str], timeout: int = 30) -> subprocess.CompletedProcess[str]:
    if args[:2] == ["issue", "list"]:
        return _cp(json.dumps([_row(1, "OPEN"), _row(2, "CLOSED")]))
    if args[0] == "api" and args[1].endswith("/comments"):
        return _cp("[]")
    raise AssertionError(f"unexpected gh call: {args}")


def test_open_and_closed_gh_states_pick_active_and_done(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(audit_mod, "run_gh_command", _fake_gh)

    open_issue, closed_issue = audit_mod.fetch_issues("owner/repo")

    open_dir = audit_mod.get_audit_dir(open_issue, tmp_path)
    closed_dir = audit_mod.get_audit_dir(closed_issue, tmp_path)
    assert open_dir.parent == tmp_path / audit_mod.AUDIT_ACTIVE_DIR
    assert closed_dir.parent == tmp_path / audit_mod.AUDIT_DONE_DIR


def test_progress_line_marks_open_and_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(audit_mod, "run_gh_command", _fake_gh)

    audit_mod.backfill_repo("owner/repo", tmp_path, dry_run=True, delay=0.0)

    out = capsys.readouterr().out
    assert out.count("[OPEN]") == 1
    assert out.count("[CLOSED]") == 1
