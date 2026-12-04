"""#3054: N4's ``git ls-files`` question is bounded, and a missing git is named.

``came_from_base`` asks git whether a planned file is tracked, once per planned
file and before any model call. It had no ``timeout=``, so a concurrent git
holding the index lock (or a credential prompt, or a stalled mount) left the
implementation stage silent with nothing to end it; and a ``git`` absent from
PATH left as a bare ``FileNotFoundError`` traceback.

What is now true:

* the call passes ``timeout=GIT_QUERY_TIMEOUT_SECONDS``;
* a timeout and a missing git each print an ERROR line naming the path and
  ``git ls-files`` on stderr and re-raise the original exception, as exit 128
  already did since #4428. Neither is answered ``False``: ``False`` means
  "untracked", which the skip-on-resume guard reads as this run's own output
  and skips past a base file (#2032);
* neither caller (``_should_skip_existing_file``, ``resolve_change_type``)
  turns the unknown into an answer.

Real child processes throughout: a ``git`` shim that sleeps on a PATH holding
only the shim, an empty PATH for the missing git, and real git in ``tmp_path``
for the guards. The only patch is the timeout constant, made small.
"""

from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path

import pytest

from assemblyzero.workflows.testing.nodes.implementation import orchestrator

SLEEP = shutil.which("sleep") or "/usr/bin/sleep"


def _error_lines(err: str) -> list[str]:
    return [line for line in err.splitlines() if line.startswith("ERROR")]


def _loud(err: str, *needles: str) -> bool:
    """One ERROR line on stderr carries every needle."""
    return any(all(n in line for n in needles) for line in _error_lines(err))


@pytest.fixture
def hanging_git(tmp_path, monkeypatch):
    """A ``git`` that sleeps 30 seconds, alone on PATH; the bound set to 1s."""
    shim_dir = tmp_path / "shim-bin"
    shim_dir.mkdir()
    shim = shim_dir / "git"
    shim.write_text(f"#!/bin/sh\nexec {SLEEP} 30\n", encoding="utf-8")
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", str(shim_dir))
    # raising=False: before the fix the constant does not exist, and the test
    # must then fail on the hang, not on the patch.
    monkeypatch.setattr(orchestrator, "GIT_QUERY_TIMEOUT_SECONDS", 1, raising=False)
    return shim


@pytest.fixture
def no_git(tmp_path, monkeypatch):
    """PATH holds one empty directory, so no ``git`` can be found."""
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    return empty


def _work(tmp_path: Path) -> Path:
    work = tmp_path / "work"
    (work / "src").mkdir(parents=True)
    (work / "src" / "x.py").write_text("x = 1\n", encoding="utf-8")
    return work


class TestTheGitQueryIsBounded:
    def test_a_git_that_hangs_times_out_and_is_named(self, tmp_path, hanging_git, capsys):
        work = _work(tmp_path)
        started = time.monotonic()

        with pytest.raises(subprocess.TimeoutExpired):
            orchestrator.came_from_base(work, "src/x.py")

        assert time.monotonic() - started < 15
        err = capsys.readouterr().err
        assert _loud(err, "src/x.py", "git ls-files", "timed out")

    def test_the_bound_is_a_module_constant_above_zero(self):
        assert isinstance(orchestrator.GIT_QUERY_TIMEOUT_SECONDS, int)
        assert orchestrator.GIT_QUERY_TIMEOUT_SECONDS > 0


class TestAMissingGitIsNamed:
    def test_git_absent_from_path_raises_with_an_error_line(self, tmp_path, no_git, capsys):
        work = _work(tmp_path)

        with pytest.raises(FileNotFoundError):
            orchestrator.came_from_base(work, "src/x.py")

        assert _loud(capsys.readouterr().err, "src/x.py", "git ls-files", "not found")


class TestNoCallerAnswersTheUnknown:
    def test_the_skip_guard_raises_rather_than_answers(self, tmp_path, hanging_git):
        work = _work(tmp_path)

        with pytest.raises(subprocess.TimeoutExpired):
            orchestrator._should_skip_existing_file(
                "Add", work / "src" / "x.py", 0, repo_root=work, filepath="src/x.py",
            )

    def test_resolve_change_type_raises_rather_than_answers(self, tmp_path, hanging_git):
        work = _work(tmp_path)

        with pytest.raises(subprocess.TimeoutExpired):
            orchestrator.resolve_change_type("Add", work, "src/x.py", work / "src" / "x.py")

    def test_a_missing_git_reaches_neither_caller_as_an_answer(self, tmp_path, no_git):
        work = _work(tmp_path)

        with pytest.raises(FileNotFoundError):
            orchestrator._should_skip_existing_file(
                "Add", work / "src" / "x.py", 0, repo_root=work, filepath="src/x.py",
            )
        with pytest.raises(FileNotFoundError):
            orchestrator.resolve_change_type("Add", work, "src/x.py", work / "src" / "x.py")


class TestTheAnswersGitCanGiveAreKept:
    """Guards: pass before the change and after it. PATH is left as it is."""

    def test_tracked_and_untracked_keep_their_answers(self, tmp_path):
        repo = tmp_path / "repo"
        subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True)
        (repo / "src").mkdir()
        (repo / "src" / "base.py").write_text("x = 1\n", encoding="utf-8")
        (repo / "src" / "new.py").write_text("y = 1\n", encoding="utf-8")
        subprocess.run(
            ["git", "-C", str(repo), "add", "--", "src/base.py"], check=True, capture_output=True,
        )

        assert orchestrator.came_from_base(repo, "src/base.py") is True
        assert orchestrator.came_from_base(repo, "src/new.py") is False

    def test_not_a_repository_still_raises_called_process_error(self, tmp_path, capsys):
        work = _work(tmp_path)

        with pytest.raises(subprocess.CalledProcessError) as raised:
            orchestrator.came_from_base(work, "src/x.py")

        assert raised.value.returncode not in (0, 1)
        assert _loud(capsys.readouterr().err, "src/x.py", "git ls-files")
