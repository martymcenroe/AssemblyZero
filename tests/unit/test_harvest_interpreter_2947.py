"""#2947: the harvest probe runs its script under the interpreter running it.

Each test writes a real ``assemblyzero-harvest.py`` into a ``tmp_path`` repo
and lets ``probe_harvest`` run it as a real child process. Only the alert
transport is replaced (with a recorder), as the janitor's other probe tests do:
``harvest.py`` binds ``alert_operator`` by name, so the conftest recorder on
``assemblyzero.core.alert`` does not reach it.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from assemblyzero.workflows.janitor.probes import harvest

PRINT_INTERPRETER = (
    "import sys\n"
    "print('DRIFT: ' + sys.executable)\n"
)


def _repo_with_script(tmp_path: Path, source: str) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    script = repo / "assemblyzero-harvest.py"
    script.write_text(source, encoding="utf-8")
    script.chmod(0o755)
    return repo


@pytest.fixture
def alerts(monkeypatch) -> list[dict]:
    calls: list[dict] = []
    monkeypatch.setattr(harvest, "alert_operator", lambda **kw: calls.append(kw))
    return calls


def _reported(result) -> list[str]:
    return [f.message for f in result.findings]


def test_a_the_script_runs_under_the_probes_own_interpreter(tmp_path, alerts):
    """(a) The child reports ``sys.executable`` of the process running the probe."""
    repo = _repo_with_script(tmp_path, PRINT_INTERPRETER)

    result = harvest.probe_harvest(str(repo))

    assert result.status == "findings"
    assert _reported(result) == [f"DRIFT: {sys.executable}"]
    assert alerts == []


def test_b_the_interpreter_does_not_depend_on_path(tmp_path, monkeypatch, alerts):
    """(b) PATH-independent proof: with an empty PATH a bare ``python`` cannot start.

    The interpreter named by absolute path still runs and reports itself.
    """
    repo = _repo_with_script(tmp_path, PRINT_INTERPRETER)
    empty_bin = tmp_path / "empty-bin"
    empty_bin.mkdir()
    monkeypatch.setenv("PATH", str(empty_bin))

    result = harvest.probe_harvest(str(repo))

    assert result.status == "findings"
    assert _reported(result) == [f"DRIFT: {sys.executable}"]
    assert alerts == []


def test_c_guard_a_nonzero_exit_is_never_read_as_clean(tmp_path, alerts):
    """(c) Guard, already met at the tip: rc=3 with DRIFT on stdout raises, no finding."""
    repo = _repo_with_script(
        tmp_path,
        "import sys\nprint('DRIFT: should be ignored')\nsys.exit(3)\n",
    )

    with pytest.raises(RuntimeError, match="rc=3"):
        harvest.probe_harvest(str(repo))
    assert len(alerts) == 1
    assert "rc=3" in alerts[0]["cause"]
