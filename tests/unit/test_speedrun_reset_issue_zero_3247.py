"""`--issue 0` is refused, never read as `--all-issues` (#3247).

`--issue` and `--all-issues` are a required mutually exclusive pair, so
`--issue 0` leaves `args.all_issues` False. The old branch tested `args.issue`
for truthiness, and 0 is falsy, so a one-character typo in a single-issue reset
fell through to the sweep of every issue in `run-log.jsonl`. GitHub issue
numbers start at 1, so a non-positive number is refused at parse time, before
the run-log is read or a plan is printed.

The repo is real (a git repo with a GitHub-shaped origin URL, which `git remote
get-url` reads locally) and the run-log is a real file; nothing reaches GitHub.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[2] / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import speedrun_reset as sr


def _git(cwd, *args):
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
        cwd=str(cwd), check=True, capture_output=True, text=True,
    )


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "boostrepo"
    r.mkdir()
    _git(r, "init", "-b", "main")
    (r / "README.md").write_text("x", encoding="utf-8")
    _git(r, "add", "README.md")
    _git(r, "commit", "-m", "init")
    _git(r, "remote", "add", "origin", "https://github.com/owner/boostrepo.git")
    log = r / "data" / "speedrun" / "run-log.jsonl"
    log.parent.mkdir(parents=True)
    log.write_text("", encoding="utf-8")
    return r


@pytest.mark.parametrize("bad", ["0", "-4"])
@pytest.mark.parametrize("execute", [False, True])
def test_a_non_positive_issue_is_refused_before_anything_is_read(
    repo, monkeypatch, capsys, bad, execute
):
    argv = ["speedrun_reset.py", "--repo", str(repo), "--issue", bad]
    if execute:
        argv.append("--execute")
    monkeypatch.setattr(sys, "argv", argv)

    with pytest.raises(SystemExit) as exited:
        sr.main()

    assert exited.value.code == 2
    captured = capsys.readouterr()
    assert f"--issue must be a positive issue number, got {int(bad)}" in captured.err
    assert "run-log" not in captured.out
    assert "RESET PLAN" not in captured.out
