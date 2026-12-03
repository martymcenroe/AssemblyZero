"""Standard 0034 loud-failure tests for seven audit tools (#4666, #4658, #4657, #4651, #4649, #4660, #4656).

One test per ledger 0908 sweep site (33 sites total):
- #4666 tools/banned_command_sweep.py: sites :88, :161, :176
- #4658 tools/audit_loud_failure.py: sites :41, :47, :64, :85
- #4657 tools/audit_halt_sites.py: sites :86, :234, :264
- #4651 tools/audit_fail_open.py: sites :89, :93, :151, :262, :317, :324, :350
- #4649 tools/audit_default_arg_patches.py: sites :156, :195, :200, :245, :321
- #4660 tools/audit_tracked_log_writers.py: sites :133, :171, :173, :224, :252
- #4656 tools/audit_gitignore_drift.py: sites :94, :116, :127, :171, :180, :233
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from assemblyzero.core.fail_open_audit import Coverage, Finding
from assemblyzero.core.gate_registry import HaltSite, WalkCoverage
from assemblyzero.core.loud_failure_check import Finding as LoudFinding

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"


def _load_tool(name: str):
    spec = importlib.util.spec_from_file_location(f"tool_{name}", TOOLS_DIR / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


banned_sweep = _load_tool("banned_command_sweep")
audit_loud = _load_tool("audit_loud_failure")
audit_halt = _load_tool("audit_halt_sites")
audit_fail_open = _load_tool("audit_fail_open")
audit_default_arg = _load_tool("audit_default_arg_patches")
audit_tracked = _load_tool("audit_tracked_log_writers")
audit_gitignore = _load_tool("audit_gitignore_drift")


# ---------------------------------------------------------------------------
# #4666: tools/banned_command_sweep.py (3 sites)
# ---------------------------------------------------------------------------


class TestBannedCommandSweepLoudFailure4666:
    def test_88_unreadable_file_raises_and_main_alerts_exit_2(
        self, tmp_path, operator_alerts, capsys,
    ):
        repo_cmd = tmp_path / "sample" / ".claude" / "commands"
        repo_cmd.mkdir(parents=True)
        bad = repo_cmd / "unreadable.md"
        bad.mkdir()  # directory with .md suffix -> Path.read_text raises OSError

        with pytest.raises(OSError, match="unreadable.md"):
            banned_sweep.scan_file(bad, "sample")

        rc = banned_sweep.main(["--root", str(tmp_path)])
        assert rc == 2
        assert "ERROR" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "unreadable.md" in operator_alerts[0]["cause"]

    def test_161_missing_root_exits_2_and_alerts(self, tmp_path, operator_alerts, capsys):
        missing = tmp_path / "no-such-root"
        rc = banned_sweep.main(["--root", str(missing)])
        assert rc == 2
        assert "not a directory" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert str(missing) in operator_alerts[0]["cause"]

    def test_176_unhandled_exception_alerts_and_exits_2(
        self, tmp_path, operator_alerts, capsys,
    ):
        with patch.object(banned_sweep, "sweep", side_effect=RuntimeError("boom-sweep")):
            rc = banned_sweep.main(["--root", str(tmp_path)])
        assert rc == 2
        assert "boom-sweep" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "boom-sweep" in operator_alerts[0]["cause"]


# ---------------------------------------------------------------------------
# #4658: tools/audit_loud_failure.py (4 sites)
# ---------------------------------------------------------------------------


class TestAuditLoudFailure4658:
    def test_41_git_ls_files_failure_alerts_and_exits_1(self, operator_alerts, capsys):
        err = subprocess.CalledProcessError(128, ["git", "ls-files"], stderr="fatal: not a git repo")
        with patch.object(audit_loud, "tracked_sources", side_effect=err):
            rc = audit_loud.main(["--check"])
        assert rc == 1
        assert "ERROR" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "CalledProcessError" in operator_alerts[0]["cause"]

    def test_47_missing_or_corrupt_baseline_alerts_and_exits_1(
        self, tmp_path, monkeypatch, operator_alerts, capsys,
    ):
        bad_baseline = tmp_path / "corrupt.json"
        bad_baseline.write_text("{not-json", encoding="utf-8")
        monkeypatch.setattr(audit_loud, "BASELINE_PATH", bad_baseline)
        with (
            patch.object(audit_loud, "tracked_sources", return_value=[]),
            patch.object(audit_loud, "scan", return_value=[]),
        ):
            rc = audit_loud.main(["--check"])
        assert rc == 1
        assert "ERROR" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_64_write_baseline_refused_on_new_sites_alerts(
        self, tmp_path, monkeypatch, operator_alerts, capsys,
    ):
        baseline = tmp_path / "baseline.json"
        baseline.write_text(json.dumps({"entries": {}}), encoding="utf-8")
        monkeypatch.setattr(audit_loud, "BASELINE_PATH", baseline)
        finding = LoudFinding(
            key="tools/x.py::f::swallowed_handler::1",
            path="tools/x.py", line=10, kind="swallowed_handler",
            detail="except Exception",
        )
        with (
            patch.object(audit_loud, "tracked_sources", return_value=["tools/x.py"]),
            patch.object(audit_loud, "scan", return_value=[finding]),
        ):
            rc = audit_loud.main(["--write-baseline"])
        assert rc == 1
        assert "REFUSED" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "tools/x.py::f::swallowed_handler::1" in operator_alerts[0]["cause"]

    def test_85_check_mode_new_or_stale_sites_alerts(
        self, tmp_path, monkeypatch, operator_alerts, capsys,
    ):
        baseline = tmp_path / "baseline.json"
        baseline.write_text(json.dumps({"entries": {"tools/old.py::g::1": 3581}}), encoding="utf-8")
        monkeypatch.setattr(audit_loud, "BASELINE_PATH", baseline)
        with (
            patch.object(audit_loud, "tracked_sources", return_value=[]),
            patch.object(audit_loud, "scan", return_value=[]),
        ):
            rc = audit_loud.main(["--check"])
        assert rc == 1
        assert "FAIL" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "tools/old.py::g::1" in operator_alerts[0]["cause"]


# ---------------------------------------------------------------------------
# #4657: tools/audit_halt_sites.py (3 sites)
# ---------------------------------------------------------------------------


class TestAuditHaltSitesLoudFailure4657:
    def test_86_unreadable_baseline_logs_error_alerts_and_raises(
        self, tmp_path, operator_alerts, capsys,
    ):
        bad = tmp_path / "missing-baseline.json"
        cov = WalkCoverage(files_scanned=1, functions_scanned=1, files_unparseable=[])
        with pytest.raises(RuntimeError, match="missing-baseline.json"):
            audit_halt.denominator_drift([], cov, bad)
        assert "ERROR" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "missing-baseline.json" in operator_alerts[0]["cause"]

    def test_234_check_fails_when_files_unparseable_non_empty(
        self, tmp_path, operator_alerts, capsys,
    ):
        cov = WalkCoverage(
            files_scanned=2, functions_scanned=3, files_unparseable=["assemblyzero/broken.py"],
        )
        with (
            patch.object(audit_halt, "scan_halt_sites", return_value=([], cov)),
            patch.object(audit_halt, "renumberings", return_value=([], [], [])),
            patch.object(audit_halt, "mismatched_emits", return_value=[]),
        ):
            rc = audit_halt.main(["--root", str(tmp_path), "--check"])
        err = capsys.readouterr().err
        assert rc == 1
        assert "unparseable" in err
        assert "assemblyzero/broken.py" in err
        assert len(operator_alerts) == 1
        assert "unparseable" in operator_alerts[0]["cause"]

    def test_264_registry_check_failure_writes_stderr_and_alerts(
        self, tmp_path, operator_alerts, capsys,
    ):
        cov = WalkCoverage(files_scanned=1, functions_scanned=1, files_unparseable=[])
        unreg = HaltSite(
            path="assemblyzero/x.py", qualname="fn", kind="return", index=1,
            line=10, head="return {'error_message': 'boom'}",
        )
        with (
            patch.object(audit_halt, "scan_halt_sites", return_value=([unreg], cov)),
            patch.object(audit_halt, "renumberings", return_value=([], [unreg], [])),
            patch.object(audit_halt, "mismatched_emits", return_value=[]),
        ):
            rc = audit_halt.main(["--root", str(tmp_path), "--check"])
        captured = capsys.readouterr()
        assert rc == 1
        assert "ERROR: FAIL" in captured.err
        assert "unregistered" in captured.err
        assert len(operator_alerts) == 1


# ---------------------------------------------------------------------------
# #4651: tools/audit_fail_open.py (7 sites)
# ---------------------------------------------------------------------------


class TestAuditFailOpenLoudFailure4651:
    def test_89_missing_baseline_raises_naming_path(self, tmp_path):
        missing = tmp_path / "no-baseline.json"
        with pytest.raises(FileNotFoundError, match="no-baseline.json"):
            audit_fail_open.load_baseline(missing)

    def test_93_unparseable_baseline_json_raises(self, tmp_path):
        bad = tmp_path / "bad.json"
        bad.write_text("{corrupt", encoding="utf-8")
        with pytest.raises(ValueError, match="bad.json"):
            audit_fail_open.load_baseline(bad)

    def test_151_check_fails_and_alerts_on_unparseable_files(
        self, tmp_path, operator_alerts, capsys,
    ):
        cov = Coverage(
            files_scanned=1, functions_scanned=1, handlers_examined=0,
            returns_examined=0, branches_examined=0,
            files_unparseable=["assemblyzero/bad_syntax.py"],
        )
        with patch.object(audit_fail_open, "scan", return_value=([], cov)):
            rc = audit_fail_open.main(["--root", str(tmp_path), "--check"])
        err = capsys.readouterr().err
        assert rc == 1
        assert "ERROR" in err
        assert "assemblyzero/bad_syntax.py" in err
        assert len(operator_alerts) == 1

    def test_262_denominator_drift_unreadable_baseline_raises(self, tmp_path):
        missing = tmp_path / "absent.json"
        cov = Coverage(files_scanned=1, files_unparseable=[], functions_scanned=1)
        with pytest.raises(RuntimeError, match="absent.json"):
            audit_fail_open.denominator_drift([], cov, missing)

    def test_317_strict_denominator_drift_writes_stderr_and_alerts(
        self, tmp_path, monkeypatch, operator_alerts, capsys,
    ):
        baseline = tmp_path / "baseline.json"
        baseline.write_text(
            json.dumps({
                "measured_against": {"files_scanned": 99, "sites_examined": 1, "findings_total": 0},
                "undeclared": [],
            }),
            encoding="utf-8",
        )
        monkeypatch.setattr(audit_fail_open, "BASELINE_PATH", baseline)
        cov = Coverage(files_scanned=1, files_unparseable=[], functions_scanned=1)
        with patch.object(audit_fail_open, "scan", return_value=([], cov)):
            rc = audit_fail_open.main(["--root", str(tmp_path), "--check", "--strict"])
        err = capsys.readouterr().err
        assert rc == 1
        assert "ERROR: FAIL" in err
        assert len(operator_alerts) == 1

    def test_324_new_sites_write_stderr_and_alert(
        self, tmp_path, monkeypatch, operator_alerts, capsys,
    ):
        baseline = tmp_path / "baseline.json"
        baseline.write_text(json.dumps({"undeclared": []}), encoding="utf-8")
        monkeypatch.setattr(audit_fail_open, "BASELINE_PATH", baseline)
        cov = Coverage(
            files_scanned=1, files_unparseable=[], functions_scanned=1, handlers_examined=1,
        )
        new_site = Finding(
            path="assemblyzero/x.py", line=12, qualname="fn",
            category="handler", what_fails="io", what_happens="returns None",
            outcome="continue", visibility="silent", spends_after="no",
            declared=False,
        )
        with patch.object(audit_fail_open, "scan", return_value=([new_site], cov)):
            rc = audit_fail_open.main(["--root", str(tmp_path), "--check"])
        err = capsys.readouterr().err
        assert rc == 1
        assert "ERROR: FAIL" in err
        assert "assemblyzero/x.py:12" in err
        assert len(operator_alerts) == 1

    def test_350_unhandled_exception_alerts_and_exits_1(
        self, tmp_path, operator_alerts, capsys,
    ):
        cov = Coverage(files_scanned=1, files_unparseable=[], functions_scanned=1)
        with (
            patch.object(audit_fail_open, "scan", return_value=([], cov)),
            patch.object(audit_fail_open, "write_baseline", side_effect=OSError("disk full")),
        ):
            rc = audit_fail_open.main(["--root", str(tmp_path), "--write-baseline"])
        assert rc == 1
        assert "disk full" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "disk full" in operator_alerts[0]["cause"]


# ---------------------------------------------------------------------------
# #4649: tools/audit_default_arg_patches.py (5 sites)
# ---------------------------------------------------------------------------


class TestAuditDefaultArgPatchesLoudFailure4649:
    def test_156_unreadable_test_file_raises_naming_file(self, tmp_path):
        unreadable = tmp_path / "test_dir.py"
        unreadable.mkdir()
        with pytest.raises(OSError, match="test_dir.py"):
            audit_default_arg.patched_names(unreadable)

    def test_195_missing_configured_source_dir_raises(self, tmp_path, monkeypatch):
        monkeypatch.setattr(audit_default_arg, "ROOT", tmp_path)
        with pytest.raises(FileNotFoundError, match="missing_src"):
            audit_default_arg.scan_sources(("missing_src",))

    def test_200_unparseable_source_module_raises(self, tmp_path, monkeypatch):
        src = tmp_path / "pkg"
        src.mkdir()
        broken = src / "broken.py"
        broken.write_text("def broken(:\n", encoding="utf-8")
        monkeypatch.setattr(audit_default_arg, "ROOT", tmp_path)
        with pytest.raises(RuntimeError, match="broken.py"):
            audit_default_arg.scan_sources(("pkg",))

    def test_245_missing_configured_test_dir_raises(self, tmp_path, monkeypatch):
        (tmp_path / "pkg").mkdir()
        monkeypatch.setattr(audit_default_arg, "ROOT", tmp_path)
        with pytest.raises(FileNotFoundError, match="missing_tests"):
            audit_default_arg.audit(("pkg",), ("missing_tests",))

    def test_321_unhandled_exception_alerts_and_exits_1(
        self, tmp_path, monkeypatch, operator_alerts, capsys,
    ):
        monkeypatch.setattr(audit_default_arg, "ROOT", tmp_path)
        monkeypatch.setattr(audit_default_arg, "SOURCE_DIRS", ("absent_src",))
        monkeypatch.setattr(audit_default_arg, "TEST_DIRS", ("absent_tests",))
        rc = audit_default_arg.main([])
        assert rc == 1
        assert "ERROR" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "absent_src" in operator_alerts[0]["cause"]


# ---------------------------------------------------------------------------
# #4660: tools/audit_tracked_log_writers.py (5 sites)
# ---------------------------------------------------------------------------


class TestAuditTrackedLogWritersLoudFailure4660:
    def test_133_unreadable_source_raises_naming_file(self, tmp_path):
        unreadable = tmp_path / "unreadable.py"
        unreadable.mkdir()
        with pytest.raises(OSError, match="unreadable.py"):
            audit_tracked.find_path_constants(unreadable)

    def test_171_git_ls_files_spawn_failure_raises(self, tmp_path):
        with (
            patch.object(audit_tracked.subprocess, "run", side_effect=OSError("git missing")),
            pytest.raises(RuntimeError, match="git ls-files"),
        ):
            audit_tracked.tracked_paths(tmp_path)

    def test_173_git_ls_files_nonzero_raises_with_code_and_stderr(self, tmp_path):
        with pytest.raises(RuntimeError, match="exited 128"):
            audit_tracked.tracked_paths(tmp_path)

    def test_224_root_not_a_repo_alerts_and_exits_1(
        self, tmp_path, operator_alerts, capsys,
    ):
        rc = audit_tracked.main(["--root", str(tmp_path)])
        assert rc == 1
        assert "Not a git repo" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert str(tmp_path) in operator_alerts[0]["cause"]

    def test_252_unhandled_tsv_write_error_alerts_and_exits_1(
        self, tmp_path, operator_alerts, capsys,
    ):
        subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
        bad_output = tmp_path / "output_is_dir"
        bad_output.mkdir()
        rc = audit_tracked.main(["--root", str(tmp_path), "--output", str(bad_output)])
        assert rc == 1
        assert "ERROR" in capsys.readouterr().err
        assert len(operator_alerts) == 1


# ---------------------------------------------------------------------------
# #4656: tools/audit_gitignore_drift.py (6 sites)
# ---------------------------------------------------------------------------


class TestAuditGitignoreDriftLoudFailure4656:
    def test_94_git_returns_stderr_and_logs_error_on_nonzero(self, tmp_path, capsys):
        code, _out, err = audit_gitignore.git(["status"], tmp_path)
        assert code != 0
        assert err != ""
        assert "ERROR" in capsys.readouterr().err

    def test_116_is_dirty_raises_when_git_status_fails(self, tmp_path):
        with pytest.raises(RuntimeError, match="git status failed"):
            audit_gitignore.is_dirty(tmp_path)

    def test_127_ignores_data_g_raises_on_git_error_code(self, tmp_path):
        with pytest.raises(RuntimeError, match="git check-ignore failed"):
            audit_gitignore.ignores_data_g(tmp_path)

    def test_171_missing_root_alerts_and_exits_2(
        self, tmp_path, operator_alerts, capsys,
    ):
        missing = tmp_path / "no-such-projects-root"
        rc = audit_gitignore.main(["--root", str(missing)])
        assert rc == 2
        assert "not a directory" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert str(missing) in operator_alerts[0]["cause"]

    def test_180_unreadable_gitignore_alerts_and_exits_1(
        self, tmp_path, operator_alerts, capsys,
    ):
        repo = tmp_path / "broken-repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        (repo / ".gitignore").mkdir()  # directory with .gitignore name -> read_text OSError
        rc = audit_gitignore.main(["--root", str(tmp_path)])
        assert rc == 1
        assert "ERROR" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_233_unhandled_backfill_error_alerts_and_exits_1(
        self, tmp_path, operator_alerts, capsys,
    ):
        repo = tmp_path / "sample-repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        (repo / ".gitignore").write_text("*.log\n", encoding="utf-8")
        subprocess.run(["git", "add", ".gitignore"], cwd=repo, check=True)
        subprocess.run(
            ["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init"],
            cwd=repo, check=True,
        )
        with patch.object(audit_gitignore, "backfill", side_effect=OSError("disk full")):
            rc = audit_gitignore.main(["--root", str(tmp_path), "--apply"])
        assert rc == 1
        assert "disk full" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "disk full" in operator_alerts[0]["cause"]
