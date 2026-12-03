"""Regression tests for #4286, #4287, and #4288.

- #4286: read_halt_bundles rejects a bundle without halted_at when a since
  window is set (alerting and raising ValueError naming the bundle path), while
  keeping the same bundle when since is None.
- #4287: _preserve_dirty routes failed git checkout -b and failed git commit
  (non-"nothing to commit") through _sweep_failed so both alert naming the
  worktree and command while keeping the worktree; "nothing to commit" still
  proceeds without alerting.
- #4288: factory_report.build_report reads state_persistence.STATE_DIR (or an
  explicit workflow_state_dir) instead of hardcoding Path.home(), and
  tests/home_state_guard.py catches unit-test reads of real workflow_state.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from datetime import datetime
from pathlib import Path

import pytest

from assemblyzero.core import state_persistence
from assemblyzero.speedrun import factory_report as fr
from assemblyzero.speedrun import worktrees as wt

ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# #4286: undated halt bundle with a since window
# ---------------------------------------------------------------------------


class TestReadHaltBundlesUndated4286:
    @pytest.mark.parametrize(
        "payload",
        [
            {"stage": "lld"},
            {"stage": "lld", "halted_at": ""},
            {"stage": "lld", "halted_at": "   "},
            {"stage": "lld", "halted_at": None},
        ],
        ids=["missing", "empty", "whitespace", "none"],
    )
    def test_t1_undated_bundle_with_since_alerts_and_raises_naming_path(
        self, tmp_path: Path, operator_alerts, payload: dict
    ) -> None:
        bundle = tmp_path / "docs" / "lineage" / "42" / "halt-evidence.json"
        bundle.parent.mkdir(parents=True)
        bundle.write_text(json.dumps(payload), encoding="utf-8")

        with pytest.raises(ValueError) as exc_info:
            fr.read_halt_bundles([tmp_path], since=datetime(2026, 8, 27))

        assert str(bundle) in str(exc_info.value)
        assert "halted_at" in str(exc_info.value)
        assert len(operator_alerts) == 1
        assert str(bundle) in operator_alerts[0]["cause"]

    def test_t2_undated_bundle_with_since_none_is_kept(
        self, tmp_path: Path, operator_alerts
    ) -> None:
        bundle = tmp_path / "docs" / "lineage" / "42" / "halt-evidence.json"
        bundle.parent.mkdir(parents=True)
        bundle.write_text(json.dumps({"stage": "lld"}), encoding="utf-8")

        bundles = fr.read_halt_bundles([tmp_path], since=None)

        assert len(bundles) == 1
        assert bundles[0]["_path"] == str(bundle)
        assert operator_alerts == []


# ---------------------------------------------------------------------------
# #4287: _preserve_dirty alerts on checkout -b and commit failures
# ---------------------------------------------------------------------------


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert result.returncode == 0, f"git {' '.join(args)}: {result.stderr}"
    return result


@pytest.fixture
def git_repo_with_origin(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "Test")
    (root / "README.md").write_text("base\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "base")
    bare = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", str(bare))
    _git(root, "remote", "add", "origin", str(bare))
    return root


def _make_dirty_worktree(repo: Path, issue: int) -> Path:
    path = wt.pipeline_worktree_path(repo, issue)
    _git(repo, "worktree", "add", "-q", str(path), "-b", f"issue-{issue}")
    (path / "wip.py").write_text("half_done = True\n", encoding="utf-8")
    return path


class TestPreserveDirtyAlerts4287:
    def test_t1_failed_checkout_b_alerts_and_keeps_worktree(
        self, git_repo_with_origin: Path, operator_alerts, monkeypatch
    ) -> None:
        repo = git_repo_with_origin
        dirty1 = _make_dirty_worktree(repo, 21)
        dirty2 = _make_dirty_worktree(repo, 22)
        real_run = wt._run

        def fake_run(args: list[str]) -> subprocess.CompletedProcess:
            if "checkout" in args and "-b" in args and str(dirty1.resolve()) in args:
                return subprocess.CompletedProcess(
                    args, 128, "", "fatal: a branch already exists"
                )
            return real_run(args)

        monkeypatch.setattr(wt, "_run", fake_run)

        result = wt.sweep_pipeline_worktrees(repo, log=lambda _m: None)

        assert dirty1.exists() and (dirty1 / "wip.py").exists()
        assert not dirty2.exists(), "sweep must continue to the next worktree"
        assert len(result.problems) == 1
        assert result.problems[0].path == dirty1.resolve()
        assert len(operator_alerts) == 1
        alert = operator_alerts[0]
        assert dirty1.name in alert["what"]
        assert "git checkout -b" in alert["cause"]
        assert "128" in alert["cause"]
        assert "branch already exists" in alert["cause"]
        assert "kept" in alert["consequence"]

    def test_t2_failed_commit_alerts_and_keeps_worktree(
        self, git_repo_with_origin: Path, operator_alerts, monkeypatch
    ) -> None:
        repo = git_repo_with_origin
        dirty = _make_dirty_worktree(repo, 23)
        real_run = wt._run

        def fake_run(args: list[str]) -> subprocess.CompletedProcess:
            if "commit" in args:
                return subprocess.CompletedProcess(
                    args, 128, "", "fatal: Unable to create index.lock: File exists"
                )
            return real_run(args)

        monkeypatch.setattr(wt, "_run", fake_run)

        entry = wt._preserve_dirty(repo, dirty.resolve(), lambda _m: None)

        assert not entry.ok and entry.action == "reported"
        assert dirty.exists() and (dirty / "wip.py").exists()
        assert len(operator_alerts) == 1
        alert = operator_alerts[0]
        assert dirty.name in alert["what"]
        assert "git commit" in alert["cause"]
        assert "128" in alert["cause"]
        assert "index.lock" in alert["cause"]
        assert "kept" in alert["consequence"]

    def test_t3_nothing_to_commit_proceeds_without_alert(
        self, git_repo_with_origin: Path, operator_alerts
    ) -> None:
        """A clean worktree passed to _preserve_dirty makes real `git commit`
        exit 1 with 'nothing to commit'; preservation proceeds without alerting."""
        repo = git_repo_with_origin
        path = wt.pipeline_worktree_path(repo, 24)
        _git(repo, "worktree", "add", "-q", str(path), "-b", "issue-24")

        entry = wt._preserve_dirty(repo, path.resolve(), lambda _m: None)

        assert entry.ok
        assert not path.exists()
        assert operator_alerts == []


# ---------------------------------------------------------------------------
# #4288: factory_report never reads real ~/.assemblyzero/workflow_state in tests
# ---------------------------------------------------------------------------


class TestFactoryReportStateIsolation4288:
    def test_t1_corrupt_bundle_in_home_stand_in_does_not_fail_build_report_or_cli(
        self, tmp_path: Path
    ) -> None:
        fake_home = tmp_path / "real_home"
        corrupt = (
            fake_home / ".assemblyzero" / "workflow_state" / "corrupt" / "halt-evidence.json"
        )
        corrupt.parent.mkdir(parents=True)
        corrupt.write_text("{not valid json", encoding="utf-8")

        env = {
            **os.environ,
            "HOME": str(fake_home),
            "USERPROFILE": str(fake_home),
            "PYTHONPATH": str(ROOT),
        }
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                str(ROOT / "tests" / "unit" / "test_factory_report.py"),
                "-k",
                "TestBuildReport or TestCli",
                "-p",
                "no:cacheprovider",
                "-q",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            cwd=str(ROOT),
            timeout=120,
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert "passed" in result.stdout

    def test_t2_build_report_without_override_reads_only_redirected_state_dir(
        self, tmp_path: Path
    ) -> None:
        repo = tmp_path / "target"
        audit_dir = repo / "docs" / "lineage" / "active" / "9-lld"
        audit_dir.mkdir(parents=True)

        # state_persistence.STATE_DIR is redirected under tmp_path by home_state_guard
        state_dir = Path(state_persistence.STATE_DIR)
        assert state_dir.is_relative_to(tmp_path)
        bundle = state_dir / "target" / "halt-evidence.json"
        bundle.parent.mkdir(parents=True)
        bundle.write_text(
            json.dumps(
                {
                    "workflow": "requirements",
                    "stage": "lld",
                    "issue": 9,
                    "audit_dir": str(audit_dir),
                    "halted_at": "2026-08-27T12:00:00+00:00",
                }
            ),
            encoding="utf-8",
        )

        report = fr.build_report(repo)

        assert report["halts"]["total"] == 1
        assert report["halts"]["by_stage"] == {"requirements:lld": 1}

    def test_r2_home_state_read_guard_catches_raw_workflow_state_read_in_unit_test(
        self, tmp_path: Path
    ) -> None:
        home = tmp_path / "home"
        wf_state = home / ".assemblyzero" / "workflow_state"
        wf_state.mkdir(parents=True)
        (wf_state / "real-bundle.json").write_text("{}", encoding="utf-8")

        suite = tmp_path / "suite"
        unit_dir = suite / "tests" / "unit"
        unit_dir.mkdir(parents=True)
        (suite / "conftest.py").write_text(
            textwrap.dedent(
                f"""
                import sys
                sys.path.insert(0, {str(ROOT)!r})
                from tests.conftest import (  # noqa: F401
                    pytest_runtest_logfinish,
                    pytest_runtest_logstart,
                    pytest_sessionfinish,
                    pytest_sessionstart,
                )
                """
            ),
            encoding="utf-8",
        )
        (unit_dir / "test_reads_raw.py").write_text(
            textwrap.dedent(
                """
                from pathlib import Path

                def test_reads_real_workflow_state():
                    root = Path.home() / ".assemblyzero" / "workflow_state"
                    try:
                        list(root.iterdir())
                    except PermissionError:
                        pass
                """
            ),
            encoding="utf-8",
        )
        env = {
            **os.environ,
            "HOME": str(home),
            "USERPROFILE": str(home),
            "PYTHONPATH": str(ROOT),
        }

        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                str(unit_dir / "test_reads_raw.py"),
                "--rootdir",
                str(suite),
                "-p",
                "no:cacheprovider",
                "-q",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            cwd=str(suite),
            timeout=120,
            check=False,
        )
        assert result.returncode == 1, result.stdout + result.stderr
        assert "read the operator's real ~/.assemblyzero/workflow_state" in result.stdout
        assert "test_reads_real_workflow_state" in result.stdout
