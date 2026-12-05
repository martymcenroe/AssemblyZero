"""#3177: the claude-key sweep refuses a --repos list longer than --limit.

The module's ``gh`` runner is replaced by a recorder that answers every call
``HTTP 404: Not Found`` (as the loud-failure tests for #4054 do), so a repo that
is processed leaves a recorded call and an outcome in the summary, and a
refused run leaves neither.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import fleet_remove_claude_key as frck  # noqa: E402

NAMES = ("repo-a", "repo-b", "repo-c")


@pytest.fixture
def recorder(monkeypatch):
    calls: list[list[str]] = []

    def runner(cmd, *, timeout=0, input=None):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 1, "", "HTTP 404: Not Found")

    monkeypatch.setattr(frck, "run", runner)
    return calls


# (j), (k) a list over the cap is refused whole, dry run and apply alike
@pytest.mark.parametrize("extra", [[], ["--apply"]], ids=["dry-run", "apply"])
def test_list_over_limit_is_refused_whole(extra, recorder, capsys, operator_alerts) -> None:
    rc = frck.main(["--key", "effort", "--repos", ",".join(NAMES), "--limit", "2", *extra])
    assert rc == 2
    assert recorder == []
    out, err = capsys.readouterr()
    assert "ERROR: Refusing: 3 repos given, the cap is 2" in err
    assert "key=effort over" not in out
    assert len(operator_alerts) == 1


# (l) a list exactly at the cap runs; (m) the default cap runs all three
@pytest.mark.parametrize(
    "limit_args", [["--limit", "3"], []], ids=["at-the-cap", "default-cap"]
)
def test_list_within_limit_processes_every_repo(
    limit_args, recorder, capsys, operator_alerts
) -> None:
    rc = frck.main(["--key", "effort", "--repos", ",".join(NAMES), *limit_args])
    assert rc == 1  # every repo answers 404, so each is an ERROR outcome
    out, err = capsys.readouterr()
    assert "Refusing" not in err
    assert "key=effort over 3 repo(s)" in out
    summary = out.split("===== summary =====", 1)[1]
    for name in NAMES:
        assert any(name in " ".join(call) for call in recorder)
        assert f"{name}: " in summary
