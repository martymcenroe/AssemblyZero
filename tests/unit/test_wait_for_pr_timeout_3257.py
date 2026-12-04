"""wait_for_pr's gh call is bounded by --timeout (#3257).

`fetch` ran `gh api` with no timeout and the deadline was checked only after
it returned, so a gh that never answered held the tool forever and exit code
4 could not be emitted. These tests put a real `gh` stand-in, a script in
tmp_path, first on PATH; nothing reaches GitHub.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[2] / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import wait_for_pr

HANG_SECONDS = 20


def _install_gh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")


def test_a_hung_gh_ends_at_the_bound_with_exit_4(tmp_path, monkeypatch, capsys, operator_alerts):
    """Requirement: the --timeout bound holds when gh never answers, and the
    tool exits with the documented timeout code."""
    _install_gh(tmp_path, monkeypatch, f"import time\ntime.sleep({HANG_SECONDS})\n")

    started = time.monotonic()
    code = wait_for_pr.main(["--repo", "o/r", "--pr", "1", "--timeout", "2", "--interval", "0.1"])
    elapsed = time.monotonic() - started

    assert code == wait_for_pr.EXIT_TIMEOUT
    assert elapsed < HANG_SECONDS / 2, f"the bound did not hold: {elapsed:.1f}s"
    assert "did not answer" in capsys.readouterr().err
    whats = [a["what"] for a in operator_alerts]
    assert "gh api did not answer while polling PR state" in whats
    assert "wait_for_pr timed out with no verdict" in whats


def test_fetch_kills_a_call_past_its_timeout(tmp_path, monkeypatch, operator_alerts):
    _install_gh(tmp_path, monkeypatch, f"import time\ntime.sleep({HANG_SECONDS})\n")

    started = time.monotonic()
    assert wait_for_pr.fetch("o/r", 1, timeout=1.0) is None
    assert time.monotonic() - started < HANG_SECONDS / 2
    assert len(operator_alerts) == 1


def test_an_answering_gh_still_gives_its_verdict(tmp_path, monkeypatch, operator_alerts):
    """The bounded call still reads a real answer: a merged PR is exit 2."""
    _install_gh(
        tmp_path, monkeypatch,
        'print(\'{"mergeable_state": "unknown", "merged": true, "state": "closed"}\')\n',
    )

    code = wait_for_pr.main(["--repo", "o/r", "--pr", "1", "--timeout", "5", "--interval", "0.1"])

    assert code == wait_for_pr.EXIT_GONE
    assert operator_alerts == []
