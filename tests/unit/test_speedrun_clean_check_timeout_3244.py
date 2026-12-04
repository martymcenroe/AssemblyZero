"""speedrun_clean_check bounds every call it makes and closes its stdin (#3244).

The gate sits in two blocking positions: the roll-launch preflight and the end
of `speedrun_reset.py`. A `git ls-remote`, `git fetch` or `gh` call that never
returns used to stall either one with nothing printed, because the one failure
mode the gate's ERROR/exit-2 scheme could not represent was a call that never
comes back. These tests use real child processes and a real git remote whose
transport hangs, so the bound is exercised end to end rather than asserted
about a stub.
"""

from __future__ import annotations

import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

TOOLS = Path(__file__).resolve().parents[2] / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import speedrun_clean_check as scc


def _git(cwd, *args):
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
        cwd=str(cwd), check=True, capture_output=True, text=True,
    )


@pytest.fixture
def hung_origin(tmp_path):
    """A real repo whose origin transport accepts the connection and never answers.

    The ssh command git runs for `ssh://` remotes is a script that sleeps, so
    `git ls-remote origin` and `git fetch origin` block exactly the way an
    unresponsive proxy or a stalled TLS handshake would.
    """
    hang = tmp_path / "hang.sh"
    hang.write_text("#!/bin/sh\nexec sleep 8\n", encoding="utf-8")
    hang.chmod(hang.stat().st_mode | stat.S_IXUSR)

    repo = tmp_path / "boostrepo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    (repo / "README.md").write_text("x", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "init")
    _git(repo, "remote", "add", "origin", "ssh://hang.invalid/boostrepo.git")
    _git(repo, "config", "core.sshCommand", str(hang))
    return repo


class TestTheBound:
    def test_a_call_past_its_bound_returns_a_failed_result_naming_the_call(self, tmp_path):
        sleeper = tmp_path / "sleeper.py"
        sleeper.write_text("import time\ntime.sleep(10)\n", encoding="utf-8")

        started = time.monotonic()
        result = scc._run([sys.executable, str(sleeper)], timeout=0.5)
        elapsed = time.monotonic() - started

        assert elapsed < 5, f"_run waited {elapsed:.1f}s past a 0.5s bound"
        assert result.returncode == scc.TIMEOUT_RETURNCODE
        assert result.returncode != 0
        assert result.stderr.startswith("timed out after 0.5s: ")
        assert str(sleeper) in result.stderr

    def test_network_calls_get_the_longer_bound_and_local_calls_the_default(self):
        network = [
            ["git", "ls-remote", "--heads", "origin"],
            ["git", "fetch", "origin", "--quiet"],
            ["gh", "pr", "list", "--repo", "owner/repo", "--state", "open"],
        ]
        local = [
            ["git", "status", "--porcelain", "-uall"],
            ["git", "remote", "get-url", "origin"],
            ["git", "worktree", "list", "--porcelain"],
        ]
        for cmd in network:
            assert scc._timeout_for(cmd) == scc.NETWORK_TIMEOUT_SECONDS, cmd
        for cmd in local:
            assert scc._timeout_for(cmd) == scc.LOCAL_TIMEOUT_SECONDS, cmd
        assert scc.NETWORK_TIMEOUT_SECONDS > scc.LOCAL_TIMEOUT_SECONDS > 0

    def test_a_prompting_child_cannot_read_the_callers_terminal(self, tmp_path):
        """stdin is closed: a `gh` that prompts gets EOF, not the wrapper's input."""
        reader = tmp_path / "reader.py"
        reader.write_text(
            "import sys\nsys.stdout.write('read:' + repr(sys.stdin.read()))\n",
            encoding="utf-8",
        )
        caller = tmp_path / "caller.py"
        caller.write_text(
            "import sys\n"
            f"sys.path.insert(0, {str(TOOLS)!r})\n"
            "import speedrun_clean_check as scc\n"
            f"result = scc._run([sys.executable, {str(reader)!r}])\n"
            "sys.stdout.write(result.stdout)\n",
            encoding="utf-8",
        )

        outer = subprocess.run(
            [sys.executable, str(caller)],
            input="typed-at-the-wrapper-console\n",
            capture_output=True, text=True, check=False, timeout=60,
        )

        assert outer.returncode == 0, outer.stderr
        assert outer.stdout == "read:''"


@pytest.mark.skipif(os.name == "nt", reason="the hung transport is a POSIX shell script")
class TestAHungRemote:
    def test_a_hung_ls_remote_is_an_error_finding_not_a_hang(self, hung_origin, monkeypatch):
        monkeypatch.setattr(scc, "NETWORK_TIMEOUT_SECONDS", 1)

        findings = scc.find_remote_branch_debris(hung_origin, 4)

        assert findings == [
            "ERROR: git ls-remote failed: timed out after 1s: git ls-remote --heads origin"
        ]

    def test_the_gate_exits_2_and_names_each_call_that_timed_out(
        self, hung_origin, monkeypatch, capsys
    ):
        monkeypatch.setattr(scc, "NETWORK_TIMEOUT_SECONDS", 1)

        started = time.monotonic()
        rc = scc.main(
            ["--repo", str(hung_origin), "--issue", "4", "--base-branch", "main"]
        )
        elapsed = time.monotonic() - started

        out = capsys.readouterr().out
        assert rc == 2
        assert elapsed < 7, f"the gate took {elapsed:.1f}s against 1s bounds"
        assert "timed out after 1s: git ls-remote --heads origin" in out
        assert "timed out after 1s: git fetch origin --quiet" in out
