"""The impl stage's worktree is carved from a NAMED base (#1960).

`git worktree add -b issue-N <path>` with no commit-ish branches from whatever
the target repo is checked out on, so the content a roll started from was
decided by ambient state. `--base-branch` did not help: it resolves to the PR
target (`stages.py`: `gh pr create --base`), so a roll could target `main`
while its worktree carried a different branch's tree entirely.

That is the same trap #1852/#1903 closed for hand-driven branching — never cut
a branch from ambient HEAD without checking where HEAD is. The pipeline did it
on every roll.

These tests assert on the argv handed to git. That is deliberately white-box:
the base ref is a positional argument whose ABSENCE was the defect, and no
observable output distinguishes "carved from the right base" from "carved from
whatever was checked out" until a whole roll has run and silently built nothing.
"""

import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from assemblyzero.utils.git import GitBranchError
from assemblyzero.workflows.orchestrator import stages


@pytest.fixture(autouse=True)
def _fake_ses_client(monkeypatch):
    """#4602: loud-failure alerts never reach real SES in unit tests."""
    from assemblyzero.core import alert

    class _FakeSES:
        def send_email(self, **_kw):
            return {"MessageId": "fake"}

    monkeypatch.setattr(alert, "_ses_client", lambda: _FakeSES())


def _completed(returncode=0, stdout="", stderr=""):
    # mock-ok: subprocess boundary, and a REAL CompletedProcess (standard 0024).
    return subprocess.CompletedProcess(
        args=[], returncode=returncode, stdout=stdout, stderr=stderr
    )


class _Recorder:
    """Captures every run_command argv, reporting absent leftover branch for show-ref."""

    def __init__(self):
        self.calls: list[list[str]] = []

    def __call__(self, cmd, *args, **kwargs):
        cmd_list = list(cmd) if isinstance(cmd, list) else [cmd]
        self.calls.append(cmd_list)
        if "show-ref" in cmd_list:
            return _completed(returncode=1)
        return _completed()

    def worktree_add(self) -> list[str] | None:
        for cmd in self.calls:
            if "worktree" in cmd and "add" in cmd:
                return cmd
        return None


@pytest.fixture
def state(tmp_path):
    target = tmp_path / "targetrepo"
    target.mkdir()
    return {
        "issue_number": 4,
        "target_repo": str(target),
        "assemblyzero_root": str(tmp_path / "az"),
    }


class _StoppedAtProvisioning(BaseException):
    """The harness's one stop: provisioning was reached (#3324).

    The worktree add and everything before it is what is under test;
    provisioning and the workflow invocation are not, so the harness ends at
    the first of them. BaseException, not Exception: `run_impl_stage` catches
    Exception and turns it into a failed stage result, so a stop raised as
    Exception could not be told apart from a crash before the add.
    `pytest.raises` on this class alone is the harness's catch; any other
    ending fails the test.
    """


def _run_impl(state, recorder, worktree_missing=True):
    """Drive run_impl_stage far enough to issue the worktree add."""
    wt_path = stages.worktree_path_for(state["issue_number"], state.get("target_repo"))
    real_is_dir = Path.is_dir

    def _is_dir(self):
        if self == wt_path:
            return not worktree_missing
        return real_is_dir(self)

    with patch.object(stages, "run_command", recorder), \
         patch.object(
             stages, "provision_worktree",
             side_effect=_StoppedAtProvisioning("the worktree add is what is under test"),
         ), \
         patch.object(Path, "is_dir", _is_dir), \
         pytest.raises(_StoppedAtProvisioning):
        stages.run_impl_stage(state)
    return recorder.worktree_add()


class TestBaseIsNamedExplicitly:
    def test_base_branch_from_state_is_passed_as_the_base_ref(self, state):
        state["base_branch"] = "hardening-run-12"
        cmd = _run_impl(state, _Recorder())

        assert cmd is not None, "no worktree add was issued"
        assert cmd[-1] == "origin/hardening-run-12", cmd
        # And it must come AFTER -b <branch>, i.e. be the base, not the name.
        assert cmd[cmd.index("-b") + 1] == "issue-4", cmd

    def test_the_new_branch_name_is_still_the_issue_branch(self, state):
        state["base_branch"] = "main"
        cmd = _run_impl(state, _Recorder())

        assert "-b" in cmd and cmd[cmd.index("-b") + 1] == "issue-4", cmd

    def test_resolved_base_is_printed(self, state, capsys):
        state["base_branch"] = "speedrun-attempt-3"
        _run_impl(state, _Recorder())

        assert "Worktree base: origin/speedrun-attempt-3" in capsys.readouterr().out

    def test_the_base_is_fetched_into_the_remote_tracking_ref(self, state):
        """#3763: `fetch origin b:b` is refused while b is checked out in any
        worktree (a campaign's seed always holds it); the remote-tracking ref
        is not, and the worktree is cut from it."""
        state["base_branch"] = "hardening-run-20"
        recorder = _Recorder()
        _run_impl(state, recorder)

        fetches = [c for c in recorder.calls if "fetch" in c]
        assert fetches, recorder.calls
        assert fetches[0][-2:] == ["origin", "hardening-run-20"], fetches[0]
        assert not any(":" in arg for arg in fetches[0][-2:]), "no local-ref refspec"

    def test_a_failed_fetch_fails_the_stage_rather_than_build_stale(self, state):
        """#3763: boostgauge #2 run-issue2-052813 warned and built from a stale
        local ref, against an August LLD. A fetch that fails now stops."""
        state["base_branch"] = "hardening-run-20"

        class _FetchRefused(_Recorder):
            def __call__(self, cmd, *args, **kwargs):
                self.calls.append(list(cmd))
                if "show-ref" in cmd:
                    return _completed(returncode=1)
                if "fetch" in cmd:
                    return _completed(returncode=1, stderr="fatal: could not read from remote")
                return _completed()

        recorder = _FetchRefused()
        wt_path = stages.worktree_path_for(state["issue_number"], state.get("target_repo"))
        real_is_dir = Path.is_dir
        with patch.object(stages, "run_command", recorder), \
             patch.object(Path, "is_dir", lambda self: False if self == wt_path else real_is_dir(self)):
            new_state = stages.run_impl_stage(state)

        assert recorder.worktree_add() is None, "no worktree may be cut from a stale ref"
        result = new_state["stage_results"]["impl"]
        assert result["status"] == "failed"
        assert "could not fetch origin/hardening-run-20" in result["error_message"]

    def test_worktree_belongs_to_the_target_repo(self, state):
        """#1374: `git -C <target>` must still precede the subcommand."""
        state["base_branch"] = "main"
        cmd = _run_impl(state, _Recorder())

        assert cmd[:3] == ["git", "-C", state["target_repo"]], cmd


class TestFallbackWhenStateCarriesNoBase:
    def test_falls_back_to_the_target_repos_current_branch(self, state):
        with patch.object(stages, "current_branch", return_value="main"):
            cmd = _run_impl(state, _Recorder())

        assert cmd[-1] == "main", cmd

    def test_detached_head_fails_the_stage_loudly(
        self, state, capsys
    ):
        """#4602: an unresolved base branch fails the impl stage loudly rather
        than silently carving a worktree from ambient HEAD."""
        recorder = _Recorder()
        with patch.object(
            stages, "current_branch", side_effect=GitBranchError("detached")
        ), patch.object(stages, "run_command", recorder):
            new_state = stages.run_impl_stage(state)

        assert recorder.worktree_add() is None
        res = new_state["stage_results"]["impl"]
        assert res["status"] == "failed"
        assert "Base branch unresolved" in res["error_message"]
        assert "ERROR:" in capsys.readouterr().err

    @pytest.mark.parametrize(
        "error", [FileNotFoundError("no such dir"), NotADirectoryError("nope")]
    )
    def test_unrunnable_target_path_fails_the_stage_loudly(self, state, error):
        """#4602: an OSError resolving base branch fails the impl stage loudly
        and never attempts to carve from ambient HEAD."""
        recorder = _Recorder()
        with patch.object(stages, "current_branch", side_effect=error), \
             patch.object(stages, "run_command", recorder):
            new_state = stages.run_impl_stage(state)

        assert recorder.worktree_add() is None
        res = new_state["stage_results"]["impl"]
        assert res["status"] == "failed"
        assert "Base branch unresolved" in res["error_message"]


class TestExistingWorktreeUntouched:
    def test_no_add_when_the_worktree_already_exists(self, state):
        state["base_branch"] = "main"
        recorder = _Recorder()
        cmd = _run_impl(state, recorder, worktree_missing=False)

        assert cmd is None, f"worktree add issued for an existing worktree: {cmd}"
