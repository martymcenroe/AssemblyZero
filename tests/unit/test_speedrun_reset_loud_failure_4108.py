"""Standard 0034 loud-failure regression tests for tools/speedrun_reset.py (#4108).

Covers all 32 non-compliant sweep sites in tools/speedrun_reset.py.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import speedrun_reset as sr


def _completed(stdout: str = "", stderr: str = "", returncode: int = 0):
    return subprocess.CompletedProcess(
        args=[], returncode=returncode, stdout=stdout, stderr=stderr
    )


class TestSpeedrunResetLoudFailure:
    def test_sites_113_117_127_close_open_prs_failures_raise_and_alert(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        # :113 gh pr list fails
        monkeypatch.setattr(sr, "_run", lambda *_a, **_k: _completed(stderr="auth error", returncode=1))
        with pytest.raises(RuntimeError, match="gh pr list failed"):
            sr.close_open_prs("o/r", 7)

        # :117 invalid JSON
        monkeypatch.setattr(sr, "_run", lambda *_a, **_k: _completed(stdout="{bad-json", returncode=0))
        with pytest.raises(RuntimeError, match="invalid JSON"):
            sr.close_open_prs("o/r", 7)

        # :127 gh pr close fails
        calls = iter([
            _completed(stdout='[{"number": 5, "title": "t", "headRefName": "issue-7"}]', returncode=0),
            _completed(stderr="permission denied", returncode=1),
        ])
        monkeypatch.setattr(sr, "_run", lambda *_a, **_k: next(calls))
        with pytest.raises(RuntimeError, match="could not close PR #5"):
            sr.close_open_prs("o/r", 7)

        assert len(operator_alerts) == 3
        assert "ERROR:" in capsys.readouterr().err

    def test_site_140_worktree_is_dirty_logs_error_and_alerts_on_git_fail(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(sr, "_run", lambda *_a, **_k: _completed(stderr="corrupt index", returncode=128))
        assert sr.worktree_is_dirty(tmp_path) is True
        assert "ERROR: git status failed" in capsys.readouterr().err
        assert operator_alerts

    def test_site_208_unregistered_worktree_move_failure_raises_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        wt = tmp_path / "demo-7"
        wt.mkdir()
        monkeypatch.setattr(sr, "worktree_is_dirty", lambda _p: False)
        monkeypatch.setattr(sr, "preserve_ignored_files", lambda *_a: None)
        monkeypatch.setattr(sr, "_run", lambda *_a, **_k: _completed(stderr="not registered", returncode=128))
        monkeypatch.setattr(Path, "rename", mock.Mock(side_effect=PermissionError("locked")))
        with pytest.raises(RuntimeError, match="could not move unregistered worktree"):
            sr._remove_worktree_at(tmp_path, wt, 7)
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_site_226_forget_worktree_unexpected_error_logs_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(sr, "_run", lambda *_a, **_k: _completed(stderr="fatal: lock file exists", returncode=128))
        sr._forget_worktree(tmp_path, tmp_path / "wt")
        assert "ERROR: git worktree remove failed" in capsys.readouterr().err
        assert operator_alerts

    def test_site_233_current_branch_git_failure_raises_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(sr, "_run", lambda *_a, **_k: _completed(stderr="not a git repo", returncode=128))
        with pytest.raises(RuntimeError, match="git rev-parse --abbrev-ref HEAD failed"):
            sr.current_branch(tmp_path)
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_sites_262_343_dispose_pipeline_branches_list_failure_raises_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(sr, "_run", lambda *_a, **_k: _completed(stderr="bad refs", returncode=128))
        with pytest.raises(RuntimeError, match="git branch --list failed"):
            sr.dispose_pipeline_branches(tmp_path, 7, "main")
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_site_408_default_base_ref_unresolvable_raises_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(sr, "_run", lambda *_a, **_k: _completed(stderr="unknown ref", returncode=128))
        with pytest.raises(RuntimeError, match="could not resolve origin/HEAD"):
            sr._default_base_ref(tmp_path)
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_sites_462_485_delete_remote_branches_failures_raise_and_alert(
        self, tmp_path, monkeypatch, operator_alerts
    ) -> None:
        monkeypatch.setattr(sr, "_run", lambda *_a, **_k: _completed(stderr="network down", returncode=128))
        with pytest.raises(sr.ResetPreservationError):
            sr.delete_remote_branches(tmp_path, 7, "main")

        seq = iter([
            _completed(stdout="deadbeef\trefs/heads/issue-7\n", returncode=0),
            _completed(stdout="main\n", returncode=0),
            _completed(stderr="remote rejected", returncode=1),
        ])
        monkeypatch.setattr(sr, "_run", lambda *_a, **_k: next(seq))
        monkeypatch.setattr(sr, "_secure_remote_tip", lambda *_a: None)
        with pytest.raises(sr.ResetPreservationError):
            sr.delete_remote_branches(tmp_path, 7, "main")
        assert len(operator_alerts) == 2

    def test_sites_532_537_archive_lineage_failure_raises_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        src_dir = tmp_path / "docs" / "lineage" / "active" / "7-run"
        src_dir.mkdir(parents=True)
        monkeypatch.setattr(sr.shutil, "move", mock.Mock(side_effect=OSError("cross-device")))
        monkeypatch.setattr(sr.shutil, "copytree", lambda *_a, **_k: None)  # fails to create target
        with pytest.raises(RuntimeError, match="could not archive lineage dir"):
            sr.archive_lineage_dirs(tmp_path, 7)
        assert src_dir.is_dir(), "source must survive when copytree did not produce target"
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_sites_563_571_pin_checkpoint_git_errors_raise_and_alert(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        # :563 real git log error
        monkeypatch.setattr(sr, "_run", lambda *_a, **_k: _completed(stderr="fatal: bad object store", returncode=128))
        with pytest.raises(RuntimeError, match="git log failed"):
            sr.pin_checkpoint(tmp_path, 7)

        # :571 update-ref fails
        calls = iter([
            _completed(stdout="abcdef1234567890\n", returncode=0),
            _completed(stderr="cannot lock ref", returncode=128),
        ])
        monkeypatch.setattr(sr, "_run", lambda *_a, **_k: next(calls))
        with pytest.raises(RuntimeError, match="git update-ref failed"):
            sr.pin_checkpoint(tmp_path, 7)
        assert len(operator_alerts) == 2
        assert "ERROR:" in capsys.readouterr().err

    def test_site_585_is_git_tracked_git_error_raises_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        f = tmp_path / "LLD-007.md"
        f.write_text("x", encoding="utf-8")
        monkeypatch.setattr(sr, "_run", lambda *_a, **_k: _completed(stderr="fatal: index locked", returncode=128))
        with pytest.raises(RuntimeError, match="git ls-files failed"):
            sr._is_git_tracked(tmp_path, f)
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_sites_650_656_relocate_lld_artifacts_errors_raise_and_log(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        drafts = tmp_path / "docs" / "lld" / "drafts"
        drafts.mkdir(parents=True)
        spec = drafts / "spec-0007-demo.md"
        spec.write_text("x", encoding="utf-8")
        monkeypatch.setattr(sr, "_is_git_tracked", lambda *_a: False)

        # :650 move fails -> raises
        real_move = sr.shutil.move
        monkeypatch.setattr(sr.shutil, "move", mock.Mock(side_effect=PermissionError("locked")))
        with pytest.raises(RuntimeError, match="could not relocate artifact"):
            sr.relocate_lld_artifacts(tmp_path, 7)

        # :656 rmdir fails -> logs ERROR and alerts
        monkeypatch.setattr(sr.shutil, "move", real_move)
        monkeypatch.setattr(Path, "rmdir", mock.Mock(side_effect=OSError("dir busy")))
        assert sr.relocate_lld_artifacts(tmp_path, 7) == 1
        assert len(operator_alerts) == 2
        assert "ERROR:" in capsys.readouterr().err

    def test_sites_668_672_683_reopen_issue_failures_raise_and_alert(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(sr, "_run", lambda *_a, **_k: _completed(stderr="gh failed", returncode=1))
        with pytest.raises(RuntimeError, match="gh issue view"):
            sr.reopen_issue("o/r", 7)

        monkeypatch.setattr(sr, "_run", lambda *_a, **_k: _completed(stdout="{bad", returncode=0))
        with pytest.raises(RuntimeError, match="invalid JSON"):
            sr.reopen_issue("o/r", 7)

        seq = iter([
            _completed(stdout='{"state": "CLOSED"}', returncode=0),
            _completed(stderr="forbidden", returncode=1),
        ])
        monkeypatch.setattr(sr, "_run", lambda *_a, **_k: next(seq))
        with pytest.raises(RuntimeError, match="could not reopen issue #7"):
            sr.reopen_issue("o/r", 7)
        assert len(operator_alerts) == 3
        assert "ERROR:" in capsys.readouterr().err

    def test_sites_761_772_all_logged_issues_missing_and_corrupt_raise_and_alert(
        self, tmp_path, capsys, operator_alerts
    ) -> None:
        with pytest.raises(FileNotFoundError, match="run-log.jsonl"):
            sr.all_logged_issues(tmp_path)

        log_path = tmp_path / "data" / "speedrun" / "run-log.jsonl"
        log_path.parent.mkdir(parents=True)
        log_path.write_text('{"issue": 1}\n{not json\n', encoding="utf-8")
        with pytest.raises(ValueError, match="line 2|:2"):
            sr.all_logged_issues(tmp_path)
        assert len(operator_alerts) == 2
        assert "ERROR:" in capsys.readouterr().err

    def test_sites_795_801_823_839_844_849_859_main_and_cli_entry_loud_failures(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        # :795 missing repo
        monkeypatch.setattr(sys, "argv", ["speedrun_reset.py", "--repo", str(tmp_path / "missing"), "--issue", "7"])
        assert sr.main() == 1

        # :801 remote unreadable
        monkeypatch.setattr(sys, "argv", ["speedrun_reset.py", "--repo", str(tmp_path), "--issue", "7"])
        monkeypatch.setattr(sr, "_gh_repo", mock.Mock(side_effect=RuntimeError("no origin")))
        assert sr.main() == 1

        # :823 live orchestrator
        monkeypatch.setattr(
            sys, "argv", ["speedrun_reset.py", "--repo", str(tmp_path), "--issue", "7", "--execute"]
        )
        monkeypatch.setattr(sr, "_gh_repo", lambda _p: "o/r")
        monkeypatch.setattr(sr, "current_branch", lambda _p: "main")
        monkeypatch.setattr(sr, "confirm_reset", lambda *_a: True)
        monkeypatch.setattr(sr, "refuse_if_orchestrator_is_live", mock.Mock(side_effect=sr.LiveOrchestratorError("busy")))
        assert sr.main() == 1

        # :839 verification branch unreadable -> raises RuntimeError
        monkeypatch.setattr(sr, "refuse_if_orchestrator_is_live", lambda *_a: None)
        monkeypatch.setattr(sr, "reset_one_issue", lambda *_a, **_k: None)
        import speedrun_clean_check as scc

        monkeypatch.setattr(scc, "current_branch", lambda _p: "")
        with pytest.raises(RuntimeError, match="post-reset verification"):
            sr.main()

        # :844 verification errors -> return 2 + alert
        monkeypatch.setattr(scc, "current_branch", lambda _p: "main")
        monkeypatch.setattr(scc, "check_repo", lambda *_a: ["ERROR: gh failed"])
        assert sr.main() == 2

        # :849 remaining debris -> return 1 + alert
        monkeypatch.setattr(scc, "check_repo", lambda *_a: ["local branch issue-7 remains"])
        assert sr.main() == 1

        # :859 _cli_entry catches unhandled exception -> return 1 + alert
        monkeypatch.setattr(sr, "main", mock.Mock(side_effect=RuntimeError("boom")))
        assert sr._cli_entry() == 1

        assert len(operator_alerts) == 7
        assert "ERROR:" in capsys.readouterr().err
