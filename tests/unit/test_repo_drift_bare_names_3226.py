"""repo_drift_check.py finds repositories a handoff names without a path prefix (#3226).

A handoff wrote its subject repository only as a repo-relative path
(``AZ/data/...``) and as a bare name in a status table. The extractor matched
only path-prefixed forms, so the repository was never checked, and a --quiet run
printed nothing, which read as "no drift". Every test here builds real git
repositories (a bare origin and a clone) in pytest's tmp_path; nothing reaches a
network remote or another repository.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
from pathlib import Path
from types import ModuleType

import pytest

_TOOL = Path(__file__).resolve().parents[2] / "tools" / "repo_drift_check.py"

# Isolate the git calls this file makes from the host's global and system
# config (hooks, signing, default branch).
_GIT_ENV = {
    **os.environ,
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
}

# The shape of the handoff in the issue: the subject repository appears only
# repo-relative and as a bare table cell, never after a Projects root.
_HANDOFF = """<!-- handoff-start -->
# Checkpoint: audit of AZ

## Files to Read First
1. AZ/data/scratch-2026-12-04-audit/resume-state.md
2. AZ/docs/reports/3226/implementation-report.md

## Current State
| Repo | Commit | Notes |
|---|---|---|
| AZ | 59ef115f | main, clean |

See CLAUDE.md, the data and docs folders, and the main branch.
<!-- handoff-end -->
"""


def _load_tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location("repo_drift_check_3226", _TOOL)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _git(*args: str, cwd: Path) -> None:
    subprocess.run(
        ["git", "-C", str(cwd), *args],
        check=True,
        capture_output=True,
        text=True,
        env=_GIT_ENV,
    )


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A Projects root holding one real repository, AZ, cloned from a local
    bare origin, beside plain directories and a file that are not repositories."""
    projects = tmp_path / "Projects"
    projects.mkdir()
    seed = tmp_path / "seed"
    seed.mkdir()
    _git("init", "-q", "-b", "main", cwd=seed)
    (seed / "README").write_text("x\n", encoding="utf-8")
    _git("add", "README", cwd=seed)
    _git("commit", "-q", "-m", "init", cwd=seed)
    origin = tmp_path / "AZ-origin.git"
    _git("clone", "-q", "--bare", str(seed), str(origin), cwd=tmp_path)
    _git("clone", "-q", str(origin), str(projects / "AZ"), cwd=tmp_path)
    for plain in ("data", "docs", "main", "CLAUDE"):
        (projects / plain).mkdir()
    (projects / "CLAUDE.md").write_text("x\n", encoding="utf-8")
    return projects


class TestBareNamesAreExtracted:
    def test_repo_relative_and_table_names_are_extracted(self, root: Path) -> None:
        mod = _load_tool()
        assert mod.extract_repo_names(_HANDOFF, roots=[root]) == ["AZ"]

    def test_common_words_and_plain_directories_are_not_repos(self, root: Path) -> None:
        """Control: CLAUDE, data, docs and main exist here as plain directories
        and are still rejected, because none is a git repository."""
        mod = _load_tool()
        text = "See CLAUDE.md, CLAUDE, the data and docs folders, and main."
        assert mod.extract_repo_names(text, roots=[root]) == []

    def test_a_bare_worktree_name_normalises_to_its_repo(self, root: Path) -> None:
        _git("worktree", "add", "-q", "-b", "wt", str(root / "AZ-4321"), cwd=root / "AZ")
        mod = _load_tool()
        assert mod.extract_repo_names("Worked in AZ-4321 today.", roots=[root]) == ["AZ"]

    def test_build_report_checks_the_bare_named_repo(self, root: Path) -> None:
        mod = _load_tool()
        report = mod.build_report(_HANDOFF, roots=[root])
        assert [(r["name"], r["status"]) for r in report["repos"]] == [("AZ", "in_sync")]


class TestTheReportSaysWhatItLookedAt:
    def test_json_counts_the_candidate_names_seen(
        self, root: Path, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        mod = _load_tool()
        monkeypatch.setattr(mod, "PROJECTS_ROOT", root)
        handoff = tmp_path / "h.md"
        # Six distinct names: Worked, in, AZ, and, docs, today.
        handoff.write_text("Worked in AZ and docs today.", encoding="utf-8")

        rc = mod.main(["--handoff", str(handoff), "--json"])
        parsed = json.loads(capsys.readouterr().out)
        assert rc == 0
        assert parsed["names_extracted"] == ["AZ"]
        assert parsed["candidates_seen"] == 6

    def test_quiet_clean_run_names_what_it_checked(
        self, root: Path, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        mod = _load_tool()
        monkeypatch.setattr(mod, "PROJECTS_ROOT", root)
        handoff = tmp_path / "h.md"
        handoff.write_text(_HANDOFF, encoding="utf-8")

        rc = mod.main(["--handoff", str(handoff), "--quiet"])
        out = capsys.readouterr().out
        assert rc == 0
        assert "Checked 1 repository named in the handoff: AZ" in out
        assert "candidate names seen" in out

    def test_quiet_run_that_found_no_repo_says_so(
        self, root: Path, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        mod = _load_tool()
        monkeypatch.setattr(mod, "PROJECTS_ROOT", root)
        handoff = tmp_path / "h.md"
        handoff.write_text("Nothing here names a repository.", encoding="utf-8")

        rc = mod.main(["--handoff", str(handoff), "--quiet"])
        out = capsys.readouterr().out
        assert rc == 0
        assert "Checked 0 repositories" in out
        assert "5 candidate names seen" in out
