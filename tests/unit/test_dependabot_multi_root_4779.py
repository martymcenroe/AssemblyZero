"""Multi-root checkout lookup, duplicate refusal, and git-refusal errors (#4779).

Covers:
- T1 (R1): two temporary roots — `resolve_target_repo_dir` finds a repository
  held only under the second root (both via explicit `roots` and via a
  configured `projects_roots_file` setting, including Windows UNC spelling).
- T2 (R2): a repository held under both roots is refused (`DuplicateTargetRepoError`)
  and counted (`#duplicate-clone`) by `process_repo`, with no PRs listed,
  tested, or merged; a repository under no root stays counted (`#missing-clone`).
- T3 (R3): simulated Windows git safe.directory / dubious-ownership refusal on
  the resolved checkout yields a counted, named error (`#git-access-refused`)
  whose diagnostic names the cause and the `safe.directory` change required,
  with zero fallback to another copy.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

TOOLS_DIR = Path(__file__).resolve().parents[2] / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import dependabot_review

from assemblyzero.core import projects_root

# #4743: no test here may start `gh`, or git against a network remote.
pytestmark = pytest.mark.usefixtures("no_network_commands")


@pytest.fixture(autouse=True)
def _projects_roots_are_temporary(temporary_projects_roots):
    """Isolate every test from this machine's real ~/.assemblyzero/config.json."""
    return temporary_projects_roots


def _mk_git_repo(root: Path, name: str) -> Path:
    repo = root / name
    repo.mkdir(parents=True, exist_ok=True)
    (repo / ".git").mkdir(exist_ok=True)
    return repo


def _configure_two_roots(tmp_path: Path, monkeypatch, root1: Path, root2: Path) -> None:
    """Point projects_root's config pointer at a temporary two-root JSON file."""
    setting = tmp_path / "projects-roots.json"
    setting.write_text(
        json.dumps({"roots": [str(root1), str(root2)]}),
        encoding="utf-8",
    )
    cfg = tmp_path / "config.json"
    cfg.write_text(
        json.dumps({"paths": {"projects_roots_file": {"unix": str(setting), "windows": str(setting)}}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(projects_root, "CONFIG_PATH", cfg)
    monkeypatch.setattr(projects_root, "_windows", lambda: False)


class TestDependabotMultiRoot4779:
    def test_t1_r1_finds_repo_held_only_under_second_root(self, tmp_path, monkeypatch):
        """T1 (R1): two temporary roots — finds a repository held only under the second."""
        root1 = tmp_path / "root_c"
        root2 = tmp_path / "root_ext4"
        root1.mkdir()
        root2.mkdir()
        default_parent = _mk_git_repo(root1, "AssemblyZero-scheduled")
        moved = _mk_git_repo(root2, "sample-moved-repo")

        # Direct explicit roots list:
        resolved = dependabot_review.resolve_target_repo_dir(
            "owner/sample-moved-repo",
            default_parent,
            roots=[root1, root2],
        )
        assert resolved == moved

        # Through the configured projects_roots_file pointer (#4773):
        _configure_two_roots(tmp_path, monkeypatch, root1, root2)
        resolved_from_config = dependabot_review.resolve_target_repo_dir(
            "owner/sample-moved-repo",
            default_parent,
        )
        assert resolved_from_config == moved

    def test_t1_r1_windows_root_spelling_uses_wsl_localhost(self):
        """R1: projects_root spells an ext4 Ubuntu root via //wsl.localhost/Ubuntu on Windows."""
        assert (
            projects_root.spell_root("/home/example/Projects", windows=True)
            == "//wsl.localhost/Ubuntu/home/example/Projects"
        )

    def test_t2_r2_repo_under_both_roots_is_refused_and_counted(
        self, tmp_path, monkeypatch, capsys,
    ):
        """T2 (R2): a name under both roots is refused and counted; never tested or merged."""
        root1 = tmp_path / "root_c"
        root2 = tmp_path / "root_ext4"
        root1.mkdir()
        root2.mkdir()
        default_parent = _mk_git_repo(root1, "AssemblyZero-scheduled")
        copy1 = _mk_git_repo(root1, "dup-repo")
        copy2 = _mk_git_repo(root2, "dup-repo")
        _configure_two_roots(tmp_path, monkeypatch, root1, root2)

        with pytest.raises(dependabot_review.DuplicateTargetRepoError) as exc_info:
            dependabot_review.resolve_target_repo_dir("owner/dup-repo", default_parent)
        assert str(copy1) in str(exc_info.value)
        assert str(copy2) in str(exc_info.value)

        with patch.object(
            dependabot_review, "list_dependabot_prs",
            side_effect=AssertionError("must not list or test PRs on duplicate checkout"),
        ):
            sub = dependabot_review.process_repo("owner/dup-repo", default_parent)

        err = capsys.readouterr().err
        assert sub["merged"] == []
        assert sub["deferred"] == []
        assert sub["errored"] == ["owner/dup-repo#duplicate-clone"]
        assert str(copy1) in err
        assert str(copy2) in err

    def test_t2_r2_repo_under_no_root_stays_a_counted_error(
        self, tmp_path, monkeypatch, capsys,
    ):
        """R2: a repository under none of the roots stays a counted error (#missing-clone)."""
        root1 = tmp_path / "root_c"
        root2 = tmp_path / "root_ext4"
        root1.mkdir()
        root2.mkdir()
        default_parent = _mk_git_repo(root1, "AssemblyZero-scheduled")
        _configure_two_roots(tmp_path, monkeypatch, root1, root2)

        assert dependabot_review.resolve_target_repo_dir("owner/absent-repo", default_parent) is None

        sub = dependabot_review.process_repo("owner/absent-repo", default_parent)
        err = capsys.readouterr().err
        assert sub["errored"] == ["owner/absent-repo#missing-clone"]
        assert str(root1 / "absent-repo") in err
        assert str(root2 / "absent-repo") in err

    def test_t2_r2_missing_configured_root_is_a_counted_error(
        self, tmp_path, monkeypatch, capsys,
    ):
        """R2: a missing Projects root raises TargetRootsConfigError rather than skipping."""
        root1 = tmp_path / "root_c"
        root1.mkdir()
        missing_root = tmp_path / "root_missing"
        default_parent = _mk_git_repo(root1, "AssemblyZero-scheduled")
        _mk_git_repo(root1, "some-repo")
        _configure_two_roots(tmp_path, monkeypatch, root1, missing_root)

        sub = dependabot_review.process_repo("owner/some-repo", default_parent)
        err = capsys.readouterr().err
        assert sub["errored"] == ["owner/some-repo#roots-config-error"]
        assert str(missing_root) in err

    def test_t3_r3_git_safe_directory_refusal_is_counted_and_actionable(
        self, tmp_path, monkeypatch, capsys,
    ):
        """T3 (R3): simulated git dubious-ownership / safe.directory refusal produces
        a counted error whose diagnostic names the cause and fix, with no fallback."""
        root1 = tmp_path / "root_c"
        root2 = tmp_path / "root_ext4"
        root1.mkdir()
        root2.mkdir()
        default_parent = _mk_git_repo(root1, "AssemblyZero-scheduled")
        ext4_repo = _mk_git_repo(root2, "moved-repo")
        _configure_two_roots(tmp_path, monkeypatch, root1, root2)

        git_refusal = subprocess.CompletedProcess(
            args=["git"],
            returncode=128,
            stdout="",
            stderr=(
                f"fatal: detected dubious ownership in repository at '{ext4_repo}'\n"
                "To add an exception for this directory, call:\n"
                f"    git config --global --add safe.directory '{ext4_repo}'\n"
            ),
        )
        seen_cmds: list[list[str]] = []

        def fake_run(cmd, **_kwargs):
            seen_cmds.append(cmd)
            return git_refusal

        with (
            patch.object(dependabot_review, "run", side_effect=fake_run),
            patch.object(
                dependabot_review, "list_dependabot_prs",
                side_effect=AssertionError("must not proceed or fall back after git refusal"),
            ),
        ):
            sub = dependabot_review.process_repo("owner/moved-repo", default_parent)

        err = capsys.readouterr().err
        assert sub["merged"] == []
        assert sub["deferred"] == []
        assert sub["errored"] == ["owner/moved-repo#git-access-refused"]
        assert "dubious ownership" in err.lower()
        assert "safe.directory" in err
        assert "git config --global --add safe.directory" in err
        assert str(ext4_repo) in err
        # Only attempted git on the resolved ext4 checkout — never fell back to root1.
        assert len(seen_cmds) == 1
        assert str(ext4_repo) in seen_cmds[0]
        assert str(root1 / "moved-repo") not in seen_cmds[0]


def _configure_two_roots_with_live_copies(
    tmp_path: Path, monkeypatch, root1: Path, root2: Path, live_copies: dict,
) -> None:
    """As _configure_two_roots, with a live_copies map in the roots setting (#5110)."""
    _configure_two_roots(tmp_path, monkeypatch, root1, root2)
    setting = tmp_path / "projects-roots.json"
    setting.write_text(
        json.dumps({"roots": [str(root1), str(root2)], "live_copies": live_copies}),
        encoding="utf-8",
    )


class TestDependabotLiveCopies5110:
    """#5110: a repository under two roots is processed from the copy live_copies names."""

    def test_live_copies_entry_is_processed_from_the_named_copy(self, tmp_path, monkeypatch, capsys):
        root1 = tmp_path / "root_c"
        root2 = tmp_path / "root_ext4"
        root1.mkdir()
        root2.mkdir()
        default_parent = _mk_git_repo(root1, "AssemblyZero-scheduled")
        old_copy = _mk_git_repo(root1, "twin-repo")
        live = _mk_git_repo(root2, "twin-repo")
        _configure_two_roots_with_live_copies(
            tmp_path, monkeypatch, root1, root2,
            {"twin-repo": {"path": str(live), "word": "a test ruling"}},
        )

        assert dependabot_review.resolve_target_repo_dir("owner/twin-repo", default_parent) == live

        canaried: list[Path] = []
        listed: list[str] = []

        def fake_canary(target):
            canaried.append(target)
            return []

        def fake_list(repo):
            listed.append(repo)
            return []

        with (
            patch.object(dependabot_review, "check_for_orphan_worktrees", side_effect=fake_canary),
            patch.object(dependabot_review, "list_dependabot_prs", side_effect=fake_list),
        ):
            sub = dependabot_review.process_repo("owner/twin-repo", default_parent)

        err = capsys.readouterr().err
        assert sub["errored"] == []
        assert canaried == [live]
        assert old_copy not in canaried
        assert listed == ["owner/twin-repo"]
        assert "more than one Projects root" not in err

    def test_no_live_copies_entry_is_still_refused_and_counted_once(self, tmp_path, monkeypatch, capsys):
        root1 = tmp_path / "root_c"
        root2 = tmp_path / "root_ext4"
        root1.mkdir()
        root2.mkdir()
        default_parent = _mk_git_repo(root1, "AssemblyZero-scheduled")
        copy1 = _mk_git_repo(root1, "dup-repo")
        copy2 = _mk_git_repo(root2, "dup-repo")
        _configure_two_roots_with_live_copies(
            tmp_path, monkeypatch, root1, root2,
            {"another-repo": {"path": str(root2 / "another-repo")}},
        )

        with pytest.raises(dependabot_review.DuplicateTargetRepoError) as exc_info:
            dependabot_review.resolve_target_repo_dir("owner/dup-repo", default_parent)
        assert not isinstance(exc_info.value, dependabot_review.LiveCopyRefusedError)
        assert str(copy1) in str(exc_info.value)
        assert str(copy2) in str(exc_info.value)

        with patch.object(
            dependabot_review, "list_dependabot_prs",
            side_effect=AssertionError("must not list or test PRs on an unmapped duplicate"),
        ):
            sub = dependabot_review.process_repo("owner/dup-repo", default_parent)

        err = capsys.readouterr().err
        assert sub["errored"] == ["owner/dup-repo#duplicate-clone"]
        # #5107: one repository-level entry, which the pre-pass records so the
        # sweep does not count it a second time.
        assert dependabot_review._repo_level_errors("owner/dup-repo", sub) == ["owner/dup-repo#duplicate-clone"]
        assert "more than one Projects root" in err
        assert str(copy1) in err and str(copy2) in err

    @pytest.mark.parametrize("named", ["not_a_copy_found", "not_a_git_checkout"])
    def test_live_copies_entry_that_cannot_be_used_is_refused_with_a_stated_outcome(
        self, tmp_path, monkeypatch, capsys, named,
    ):
        root1 = tmp_path / "root_c"
        root2 = tmp_path / "root_ext4"
        root1.mkdir()
        root2.mkdir()
        default_parent = _mk_git_repo(root1, "AssemblyZero-scheduled")
        _mk_git_repo(root1, "twin-repo")
        if named == "not_a_copy_found":
            _mk_git_repo(root2, "twin-repo")
            entry = _mk_git_repo(tmp_path / "root_other", "twin-repo")
            reason = "not one of the copies found"
        else:
            entry = root2 / "twin-repo"
            entry.mkdir()
            reason = "not a git checkout"
        _configure_two_roots_with_live_copies(
            tmp_path, monkeypatch, root1, root2, {"twin-repo": {"path": str(entry)}},
        )

        with pytest.raises(dependabot_review.LiveCopyRefusedError) as exc_info:
            dependabot_review.resolve_target_repo_dir("owner/twin-repo", default_parent)
        assert reason in str(exc_info.value)

        with (
            patch.object(
                dependabot_review, "check_for_orphan_worktrees",
                side_effect=AssertionError("must not pick a copy by guess"),
            ),
            patch.object(
                dependabot_review, "list_dependabot_prs",
                side_effect=AssertionError("must not list or test PRs when the live copy cannot be used"),
            ),
        ):
            sub = dependabot_review.process_repo("owner/twin-repo", default_parent)

        err = capsys.readouterr().err
        assert sub["merged"] == []
        assert sub["deferred"] == []
        assert sub["errored"] == ["owner/twin-repo#live-copy-refused"]
        assert dependabot_review._repo_level_errors("owner/twin-repo", sub) == ["owner/twin-repo#live-copy-refused"]
        assert str(entry) in err
        assert reason in err
