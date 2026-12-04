"""#4927: repo_drift_check.py's docstring lists the exit codes main returns.

The module docstring listed 0, 1 and 2 and said 2 covered every check error;
main returns a fourth code, 3, for check failures other than a failed fetch.
These tests read the docstring's "Exit codes" section and main's own comment
above its return statements, and hold the two to the same four codes and the
same meanings. The last test runs main against a real handoff file in
pytest's tmp_path that names a repository directory which does not exist, and
checks it returns the code the docstring gives for that case.
"""
from __future__ import annotations

import inspect

from tools import repo_drift_check


def _docstring_exit_codes() -> dict[str, str]:
    lines = (repo_drift_check.__doc__ or "").splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("Exit codes"))
    codes: dict[str, str] = {}
    for line in lines[start + 1:]:
        if not line.strip():
            break
        code, _, meaning = line.strip().partition(" -- ")
        codes[code] = meaning.replace(" -- ", " — ")
    return codes


def _main_comment_exit_codes() -> dict[str, str]:
    codes: dict[str, str] = {}
    for line in inspect.getsource(repo_drift_check.main).splitlines():
        text = line.strip()
        if not text.startswith("#   "):
            continue
        code, sep, meaning = text[len("#   "):].partition(" = ")
        if sep and code.isdigit():
            codes[code] = meaning
    return codes


def test_docstring_lists_the_four_codes_main_returns():
    assert sorted(_docstring_exit_codes()) == ["0", "1", "2", "3"]


def test_docstring_meanings_match_mains_comment():
    main_codes = _main_comment_exit_codes()
    assert sorted(main_codes) == ["0", "1", "2", "3"]
    assert _docstring_exit_codes() == main_codes


def test_docstring_exit_2_is_only_a_failed_fetch():
    codes = _docstring_exit_codes()
    assert codes["2"].startswith("fetch failed")
    assert codes["3"].startswith("other check failures only")


def test_missing_repo_directory_exits_with_the_documented_code_3(
    tmp_path, monkeypatch, capsys, operator_alerts,
):
    projects = tmp_path / "Projects"
    projects.mkdir()
    handoff = tmp_path / "handoff.md"
    handoff.write_text(
        f"Worked in {projects.as_posix()}/GhostRepo/tools today.\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    monkeypatch.chdir(tmp_path)

    rc = repo_drift_check.main(["--handoff", str(handoff), "--json"])

    out = capsys.readouterr().out
    assert "GhostRepo" in out
    assert rc == 3
    assert len(operator_alerts) == 1
    assert _docstring_exit_codes()["3"].startswith("other check failures only")
