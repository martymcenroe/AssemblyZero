"""#3184: the CLAUDE.md drift linter prints when each origin/main ref was fetched.

Real repositories built with real ``git`` in ``tmp_path``: ``repo-b`` is a
clone of a source repository outside the scan root, fetched once and its
``FETCH_HEAD`` dated 2026-01-01 00:00 UTC; ``repo-c`` has an origin/main ref
made by ``update-ref`` and was never fetched. Nothing is fetched from outside
``tmp_path``.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import lint_per_repo_claude_md as lint

FETCHED_AT = 1767225600  # 2026-01-01 00:00 UTC


def lean_template(name: str) -> str:
    """A lean CLAUDE.md per ADR 0219 that trips no detector."""
    return f"""# CLAUDE.md - {name} Project

You are a team member on the {name} project, not a tool.

## Project Identifiers

- **Repository:** `martymcenroe/{name}`
- **Project Root (Windows):** `C:\\Users\\someone\\Projects\\{name}`
- **Project Root (Unix):** `/c/Users/someone/Projects/{name}`
- **Worktree Pattern:** `{name}-{{IssueID}}`

## Project-Specific Context

_TODO: Add tech stack, architecture, file map, project-type-specific notes,
and any workflow overrides specific to this project. The universal CLAUDE.md
(auto-loaded) covers all fleet-wide rules; this file only adds what is true
for THIS repo specifically._

## Notes

- Some specific note here
- Another note
- Filler to clear the stub threshold
- More filler
- Even more filler so we exceed 20 lines
"""


def _git(*args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=demo", "-c", "user.email=demo@example.invalid", *args],
        check=True,
        capture_output=True,
    )


def _commit_claude_md(repo: Path, name: str) -> None:
    repo.mkdir(parents=True)
    (repo / "CLAUDE.md").write_text(lean_template(name), encoding="utf-8")
    _git("-C", str(repo), "init", "-q", "-b", "main")
    _git("-C", str(repo), "add", "CLAUDE.md")
    _git("-C", str(repo), "commit", "-q", "-m", "init")


@pytest.fixture
def fleet(tmp_path: Path) -> Path:
    source = tmp_path / "source" / "repo-b"
    _commit_claude_md(source, "repo-b")

    root = tmp_path / "root"
    root.mkdir()
    repo_b = root / "repo-b"
    _git("clone", "-q", str(source), str(repo_b))
    _git("-C", str(repo_b), "fetch", "-q")
    fetch_head = repo_b / ".git" / "FETCH_HEAD"
    assert fetch_head.is_file()
    os.utime(fetch_head, (FETCHED_AT, FETCHED_AT))

    repo_c = root / "repo-c"
    _commit_claude_md(repo_c, "repo-c")
    _git("-C", str(repo_c), "update-ref", "refs/remotes/origin/main", "HEAD")
    assert not (repo_c / ".git" / "FETCH_HEAD").exists()
    return root


def _by_name(results) -> dict:
    return {r.repo_name: r for r in results}


def test_k_origin_main_scan_records_each_clone_fetch_time(fleet: Path) -> None:
    rows = _by_name(lint.scan_fleet(fleet, set(), source="origin-main"))

    assert rows["repo-b"].fetch_read is True
    assert rows["repo-b"].last_fetch == datetime(2026, 1, 1, tzinfo=UTC)
    assert rows["repo-c"].fetch_read is True
    assert rows["repo-c"].last_fetch is None


def test_l_text_names_each_fetch_and_the_oldest(fleet: Path) -> None:
    results = lint.scan_fleet(fleet, set(), source="origin-main")
    lines = lint.format_text(results).splitlines()

    line_b = next(line for line in lines if line.startswith("repo-b: "))
    line_c = next(line for line in lines if line.startswith("repo-c: "))
    assert line_b.endswith(" [origin/main fetched 2026-01-01 00:00 UTC]")
    assert line_c.endswith(" [origin/main fetched never (no FETCH_HEAD)]")
    summary = next(i for i, line in enumerate(lines) if line.startswith("Summary:"))
    assert lines[summary + 1] == "Oldest origin/main fetch: repo-c, never (no FETCH_HEAD)"

    only_b = [r for r in results if r.repo_name == "repo-b"]
    lines_b = lint.format_text(only_b).splitlines()
    summary_b = next(i for i, line in enumerate(lines_b) if line.startswith("Summary:"))
    oldest = lines_b[summary_b + 1]
    assert oldest.startswith("Oldest origin/main fetch: repo-b, 2026-01-01 00:00 UTC, ")
    assert oldest.endswith(" days ago")


def test_m_working_tree_output_is_unchanged(fleet: Path) -> None:
    results = lint.scan_fleet(fleet, set(), source="working-tree")
    text = lint.format_text(results)

    assert "origin/main fetched" not in text
    assert "Oldest" not in text


def test_n_json_carries_the_fetch_time(fleet: Path) -> None:
    om = {
        row["repo"]: row
        for row in json.loads(lint.format_json(
            lint.scan_fleet(fleet, set(), source="origin-main")
        ))
    }
    assert om["repo-b"]["origin_main_fetched"] == "2026-01-01T00:00:00+00:00"
    assert om["repo-c"]["origin_main_fetched"] == "never"

    wt = json.loads(lint.format_json(
        lint.scan_fleet(fleet, set(), source="working-tree")
    ))
    assert all(row["origin_main_fetched"] is None for row in wt)


def test_o_main_default_source_prints_the_oldest_line(fleet: Path, capsys) -> None:
    rc = lint.main(["--projects-root", str(fleet)])

    assert rc == 0
    assert "Oldest origin/main fetch:" in capsys.readouterr().out


def test_p_unreadable_git_dir_raises_and_alerts(
    tmp_path: Path, monkeypatch, operator_alerts
) -> None:
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    plain = tmp_path / "not-a-repo"
    plain.mkdir()

    with pytest.raises(RuntimeError):
        lint.last_fetch_time(plain)
    assert operator_alerts
