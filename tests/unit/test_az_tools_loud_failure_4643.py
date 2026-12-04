"""Regression tests for Standard 0034 loud-failure fixes on AssemblyZero tools.

Covers all 40 sweep-ledger sites across four issues:
- #4643: tools/archive_worktree_lineage.py (10 sites)
- #4644: tools/assemblyzero-generate.py (6 sites)
- #4645: tools/assemblyzero-harvest.py (12 sites)
- #4646: tools/assemblyzero-permissions.py (12 sites)
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import psutil
import pytest

import tools.archive_worktree_lineage as awl

TOOLS_DIR = Path(__file__).resolve().parents[2] / "tools"


def _load_hyphenated(module_name: str, filename: str):
    spec = importlib.util.spec_from_file_location(module_name, TOOLS_DIR / filename)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    return mod


gen_mod = _load_hyphenated("az_generate_4643_test", "assemblyzero-generate.py")
harvest_mod = _load_hyphenated("az_harvest_4643_test", "assemblyzero-harvest.py")
perms_mod = _load_hyphenated("az_permissions_4643_test", "assemblyzero-permissions.py")


def _cp(rc: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=["cmd"], returncode=rc, stdout=stdout, stderr=stderr)


# ---------------------------------------------------------------------------
# #4643: tools/archive_worktree_lineage.py (10 sites)
# ---------------------------------------------------------------------------


class TestArchiveWorktreeLineageLoudFailure:
    """Loud-failure regression tests for tools/archive_worktree_lineage.py (#4643)."""

    def test_53_missing_active_lineage_documented_noop(self, tmp_path, capsys):
        wt = tmp_path / "wt"
        main = tmp_path / "main"
        wt.mkdir()
        main.mkdir()
        assert awl.archive_lineage(wt, 42, main) == []
        assert "legitimate" in capsys.readouterr().out

    def test_74_copytree_oserror_logs_alerts_and_reraises(self, monkeypatch, tmp_path, capsys, operator_alerts):
        wt = tmp_path / "wt"
        main = tmp_path / "main"
        (wt / "docs" / "lineage" / "active" / "42-lld").mkdir(parents=True)
        main.mkdir()

        def boom(_src, _dst):
            raise OSError("disk full")

        monkeypatch.setattr(awl.shutil, "copytree", boom)
        with pytest.raises(OSError, match="disk full"):
            awl.archive_lineage(wt, 42, main)
        assert "ERROR: issue #42" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "disk full" in operator_alerts[0]["cause"]

    def test_94_rev_parse_failure_carries_rc_and_stderr_into_refusal_and_alert(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ):
        monkeypatch.setattr(awl.subprocess, "run", lambda *_a, **_kw: _cp(128, "", "not a git repository"))
        with pytest.raises(SystemExit) as exc:
            awl.require_linked_worktree(tmp_path)
        assert "exit 128" in str(exc.value)
        assert "not a git repository" in str(exc.value)
        assert "ERROR: REFUSED:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_108_non_linked_worktree_refusal_prefixes_error_and_alerts(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ):
        same = str(tmp_path / ".git")
        monkeypatch.setattr(awl.subprocess, "run", lambda *_a, **_kw: _cp(0, same, ""))
        with pytest.raises(SystemExit) as exc:
            awl.require_linked_worktree(tmp_path)
        assert str(exc.value).startswith("ERROR: REFUSED:")
        assert "ERROR: REFUSED:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_124_git_add_failure_logs_alerts_and_exits_1(self, monkeypatch, tmp_path, capsys, operator_alerts):
        def boom(*_a, **_kw):
            raise subprocess.CalledProcessError(128, ["git", "add"], stderr="index.lock exists")

        monkeypatch.setattr(awl.subprocess, "run", boom)
        with pytest.raises(SystemExit) as exc:
            awl.stage_archived(tmp_path, 42)
        assert exc.value.code == 1
        assert "index.lock exists" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_131_git_diff_cached_error_rc_128_fails_loudly(self, monkeypatch, tmp_path, capsys, operator_alerts):
        responses = iter([_cp(0, "", ""), _cp(128, "", "fatal: corrupt head")])
        monkeypatch.setattr(awl.subprocess, "run", lambda *_a, **_kw: next(responses))
        with pytest.raises(SystemExit) as exc:
            awl.stage_archived(tmp_path, 42)
        assert exc.value.code == 1
        assert "exit 128" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_145_own_lineage_psutil_error_logs_alerts_and_reraises(self, monkeypatch, capsys, operator_alerts):
        class _BadProc:
            pid = 100

            def parents(self):
                raise psutil.AccessDenied(pid=100)

        monkeypatch.setattr(psutil, "Process", _BadProc)
        with pytest.raises(psutil.AccessDenied):
            awl._own_lineage()
        assert "ERROR: parent-process enumeration failed" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_189_evict_venv_missing_pyproject_errors_alerts_and_exits(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ):
        monkeypatch.setattr(awl, "require_linked_worktree", lambda _p: None)
        with pytest.raises(SystemExit) as exc:
            awl.evict_poetry_venv(tmp_path)
        assert "ERROR:" in str(exc.value)
        assert "pyproject.toml" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_197_evict_venv_running_process_prefixes_error_and_alerts(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ):
        (tmp_path / "pyproject.toml").write_text("[tool.poetry]\n", encoding="utf-8")
        monkeypatch.setattr(awl, "require_linked_worktree", lambda _p: None)
        monkeypatch.setattr(awl, "processes_using", lambda _p: [(777, "pytest")])
        with pytest.raises(SystemExit) as exc:
            awl.evict_poetry_venv(tmp_path)
        assert str(exc.value).startswith("ERROR: Refusing to evict")
        assert "PID 777" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_222_poetry_env_remove_nonzero_errors_alerts_and_exits_1(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ):
        (tmp_path / "pyproject.toml").write_text("[tool.poetry]\n", encoding="utf-8")
        monkeypatch.setattr(awl, "require_linked_worktree", lambda _p: None)
        monkeypatch.setattr(awl, "processes_using", lambda _p: [])
        monkeypatch.setattr(awl.subprocess, "run", lambda *_a, **_kw: _cp(1, "", "permission denied"))
        with pytest.raises(SystemExit) as exc:
            awl.evict_poetry_venv(tmp_path)
        assert exc.value.code == 1
        assert "permission denied" in capsys.readouterr().err
        assert len(operator_alerts) == 1


# ---------------------------------------------------------------------------
# #4644: tools/assemblyzero-generate.py (6 sites)
# ---------------------------------------------------------------------------


class TestAssemblyZeroGenerateLoudFailure:
    """Loud-failure regression tests for tools/assemblyzero-generate.py (#4644)."""

    def test_27_missing_project_json_stderr_alerts_and_exits_1(self, tmp_path, capsys, operator_alerts):
        with pytest.raises(SystemExit) as exc:
            gen_mod.load_project_config(tmp_path)
        assert exc.value.code == 1
        assert "ERROR: No project.json found" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_132_unsubstituted_placeholder_raises_before_writing(self, tmp_path):
        project = tmp_path / "proj"
        templates = tmp_path / "templates"
        project.mkdir()
        templates.mkdir()
        (templates / "sample.md.template").write_text("Hello {{MISSING_VAR}}\n", encoding="utf-8")
        with pytest.raises(ValueError, match="unsubstituted placeholders"):
            gen_mod.generate_configs(project, templates, {"PROJECT_NAME": "proj"})
        assert not (project / ".claude" / "sample.md").exists()

    def test_190_missing_project_dir_stderr_alerts_and_exits_1(self, monkeypatch, tmp_path, capsys, operator_alerts):
        missing = tmp_path / "no-such-project"
        monkeypatch.setattr(sys, "argv", ["assemblyzero-generate.py", "--project", str(missing)])
        with pytest.raises(SystemExit) as exc:
            gen_mod.main()
        assert exc.value.code == 1
        assert "ERROR: Project directory not found" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_215_missing_templates_dir_stderr_alerts_and_exits_1(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ):
        proj = tmp_path / "proj"
        (proj / ".claude").mkdir(parents=True)
        (proj / ".claude" / "project.json").write_text(json.dumps({"variables": {}}), encoding="utf-8")
        missing_tpl = tmp_path / "no-templates"
        monkeypatch.setattr(
            sys,
            "argv",
            ["assemblyzero-generate.py", "--project", str(proj), "--templates", str(missing_tpl)],
        )
        with pytest.raises(SystemExit) as exc:
            gen_mod.main()
        assert exc.value.code == 1
        assert "ERROR: Templates directory not found" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_245_zero_templates_generated_exits_1_and_alerts(self, monkeypatch, tmp_path, capsys, operator_alerts):
        proj = tmp_path / "proj"
        tpl = tmp_path / "empty-templates"
        (proj / ".claude").mkdir(parents=True)
        tpl.mkdir()
        (proj / ".claude" / "project.json").write_text(json.dumps({"variables": {}}), encoding="utf-8")
        monkeypatch.setattr(
            sys,
            "argv",
            ["assemblyzero-generate.py", "--project", str(proj), "--templates", str(tpl)],
        )
        with pytest.raises(SystemExit) as exc:
            gen_mod.main()
        assert exc.value.code == 1
        assert "nothing generated" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_249_unhandled_exception_in_main_alerts_and_exits_1(self, monkeypatch, tmp_path, capsys, operator_alerts):
        proj = tmp_path / "proj"
        (proj / ".claude").mkdir(parents=True)
        (proj / ".claude" / "project.json").write_text("{broken json", encoding="utf-8")
        monkeypatch.setattr(sys, "argv", ["assemblyzero-generate.py", "--project", str(proj)])
        with pytest.raises(SystemExit) as exc:
            gen_mod.main()
        assert exc.value.code == 1
        assert "JSONDecodeError" in capsys.readouterr().err
        assert len(operator_alerts) == 1


# ---------------------------------------------------------------------------
# #4645: tools/assemblyzero-harvest.py (12 sites)
# ---------------------------------------------------------------------------


class TestAssemblyZeroHarvestLoudFailure:
    """Loud-failure regression tests for tools/assemblyzero-harvest.py (#4645)."""

    def test_27_config_import_has_no_silent_fallback(self):
        source = (TOOLS_DIR / "assemblyzero-harvest.py").read_text(encoding="utf-8")
        assert "except ImportError" not in source

    def test_63_missing_registry_alerts_and_exits_1(self, monkeypatch, tmp_path, capsys, operator_alerts):
        monkeypatch.setattr(harvest_mod, "REGISTRY_PATH", tmp_path / "missing.json")
        with pytest.raises(SystemExit) as exc:
            harvest_mod.load_registry()
        assert exc.value.code == 1
        assert "ERROR: Project registry not found" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_68_invalid_registry_json_alerts_and_exits_1(self, monkeypatch, tmp_path, capsys, operator_alerts):
        reg = tmp_path / "project-registry.json"
        reg.write_text("{bad json", encoding="utf-8")
        monkeypatch.setattr(harvest_mod, "REGISTRY_PATH", reg)
        with pytest.raises(SystemExit) as exc:
            harvest_mod.load_registry()
        assert exc.value.code == 1
        assert str(reg) in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_75_missing_commands_baseline_dir_raises(self, monkeypatch, tmp_path):
        monkeypatch.setattr(harvest_mod, "ASSEMBLYZERO_ROOT", tmp_path)
        with pytest.raises(FileNotFoundError, match="commands baseline"):
            harvest_mod.get_assemblyzero_commands()

    def test_83_missing_tools_baseline_dir_raises(self, monkeypatch, tmp_path):
        monkeypatch.setattr(harvest_mod, "ASSEMBLYZERO_ROOT", tmp_path)
        with pytest.raises(FileNotFoundError, match="tools baseline"):
            harvest_mod.get_assemblyzero_tools()

    def test_95_missing_templates_baseline_dir_raises(self, monkeypatch, tmp_path):
        monkeypatch.setattr(harvest_mod, "ASSEMBLYZERO_ROOT", tmp_path)
        with pytest.raises(FileNotFoundError, match="templates baseline"):
            harvest_mod.get_assemblyzero_templates()

    def test_136_undecodable_tool_file_raises_with_path(self, tmp_path):
        tools_dir = tmp_path / ".claude" / "tools"
        tools_dir.mkdir(parents=True)
        bad = tools_dir / "binary.sh"
        bad.write_bytes(b"\xff\xfe\xfd")
        with pytest.raises(ValueError, match="binary.sh"):
            harvest_mod.scan_project_tools(tmp_path, "proj-a", set())

    def test_199_unreadable_project_settings_alerts_and_raises(self, tmp_path, capsys, operator_alerts):
        settings = tmp_path / ".claude" / "settings.local.json"
        settings.parent.mkdir(parents=True)
        settings.write_text("{corrupt", encoding="utf-8")
        with pytest.raises(RuntimeError, match="proj-a"):
            harvest_mod.scan_project_permissions(tmp_path, "proj-a")
        assert "ERROR: proj-a:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_213_unreadable_assemblyzero_baseline_settings_raises(self, monkeypatch, tmp_path):
        proj = tmp_path / "proj-a"
        az = tmp_path / "az"
        (proj / ".claude").mkdir(parents=True)
        (az / ".claude").mkdir(parents=True)
        (proj / ".claude" / "settings.local.json").write_text('{"permissions": {"allow": ["Bash(git:*)"]}}', encoding="utf-8")
        (az / ".claude" / "settings.local.json").write_text("{corrupt", encoding="utf-8")
        monkeypatch.setattr(harvest_mod, "ASSEMBLYZERO_ROOT", az)
        with pytest.raises(RuntimeError, match="baseline settings"):
            harvest_mod.scan_project_permissions(proj, "proj-a")

    def test_255_unreadable_claude_md_logs_error_and_raises(self, monkeypatch, tmp_path, capsys):
        proj = tmp_path / "proj-a"
        az = tmp_path / "az"
        proj.mkdir()
        az.mkdir()
        (proj / "CLAUDE.md").write_bytes(b"\xff\xfe")
        (az / "CLAUDE.md").write_text("# AZ\n", encoding="utf-8")
        monkeypatch.setattr(harvest_mod, "ASSEMBLYZERO_ROOT", az)
        with pytest.raises(RuntimeError, match="CLAUDE.md"):
            harvest_mod.scan_claude_md(proj, "proj-a")
        assert "ERROR: proj-a:" in capsys.readouterr().err

    def test_308_missing_active_project_path_alerts_and_raises(self, monkeypatch, tmp_path, capsys, operator_alerts):
        monkeypatch.setattr(harvest_mod, "ASSEMBLYZERO_ROOT", tmp_path)
        with pytest.raises(RuntimeError, match="does not exist"):
            harvest_mod.harvest_project({"name": "ghost", "path": "missing-dir", "status": "active"})
        assert "ERROR: registered active project ghost" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_446_empty_registry_children_alerts_and_exits_1(self, monkeypatch, tmp_path, capsys, operator_alerts):
        reg = tmp_path / "project-registry.json"
        reg.write_text(json.dumps({"children": []}), encoding="utf-8")
        monkeypatch.setattr(harvest_mod, "REGISTRY_PATH", reg)
        monkeypatch.setattr(sys, "argv", ["assemblyzero-harvest.py"])
        with pytest.raises(SystemExit) as exc:
            harvest_mod.main()
        assert exc.value.code == 1
        assert "ERROR: No projects registered" in capsys.readouterr().err
        assert len(operator_alerts) == 1


# ---------------------------------------------------------------------------
# #4646: tools/assemblyzero-permissions.py (12 sites)
# ---------------------------------------------------------------------------


class TestAssemblyZeroPermissionsLoudFailure:
    """Loud-failure regression tests for tools/assemblyzero-permissions.py (#4646)."""

    def test_40_config_import_has_no_silent_fallback(self):
        source = (TOOLS_DIR / "assemblyzero-permissions.py").read_text(encoding="utf-8")
        assert "except ImportError" not in source

    def test_102_invalid_settings_json_logs_stderr_alerts_and_raises(self, tmp_path, capsys, operator_alerts):
        bad = tmp_path / "settings.local.json"
        bad.write_text("{invalid", encoding="utf-8")
        with pytest.raises(ValueError, match="Invalid or unreadable JSON"):
            perms_mod.load_settings(bad)
        assert str(bad) in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_215_master_and_backup_both_invalid_stderr_and_alerts(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ):
        master = tmp_path / "settings.local.json"
        master.write_text("{bad", encoding="utf-8")
        backup = master.with_suffix(".local.json.bak")
        backup.write_text("{also-bad", encoding="utf-8")
        monkeypatch.setattr(perms_mod, "get_master_settings_path", lambda: master)
        monkeypatch.setattr(perms_mod, "get_projects_level_settings_path", lambda: tmp_path / "nope.json")
        monkeypatch.setattr(perms_mod, "find_all_projects", list)
        res = perms_mod.repair_settings(dry_run=False)
        assert str(master) in res["failed"]
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_219_master_invalid_no_backup_stderr_and_alerts(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ):
        master = tmp_path / "settings.local.json"
        master.write_text("{bad", encoding="utf-8")
        monkeypatch.setattr(perms_mod, "get_master_settings_path", lambda: master)
        monkeypatch.setattr(perms_mod, "get_projects_level_settings_path", lambda: tmp_path / "nope.json")
        monkeypatch.setattr(perms_mod, "find_all_projects", list)
        res = perms_mod.repair_settings(dry_run=False)
        assert str(master) in res["failed"]
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_276_unserializable_settings_chains_cause_and_main_alerts(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ):
        target = tmp_path / "settings.local.json"
        with pytest.raises(ValueError, match="Cannot serialize") as exc_info:
            perms_mod.save_settings(target, {"bad": object()})
        assert isinstance(exc_info.value.__cause__, TypeError)

        monkeypatch.setattr(perms_mod, "clean_project", lambda *_a, **_kw: perms_mod.save_settings(target, {"x": object()}))
        monkeypatch.setattr(sys, "argv", ["assemblyzero-permissions.py", "--clean", "--project", "repo-a"])
        with pytest.raises(SystemExit) as exit_exc:
            perms_mod.main()
        assert exit_exc.value.code == 1
        assert "Cannot serialize" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_292_written_temp_validation_failure_chains_and_main_alerts(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ):
        target = tmp_path / "settings.local.json"
        orig_loads = json.loads
        calls = {"n": 0}

        def flaky_loads(text):
            calls["n"] += 1
            if calls["n"] == 2:
                raise json.JSONDecodeError("corrupt on disk", text, 0)
            return orig_loads(text)

        monkeypatch.setattr(perms_mod.json, "loads", flaky_loads)
        with pytest.raises(ValueError, match="Written file failed validation") as exc_info:
            perms_mod.save_settings(target, {"ok": True})
        assert isinstance(exc_info.value.__cause__, json.JSONDecodeError)

        calls["n"] = 0
        monkeypatch.setattr(perms_mod, "clean_project", lambda *_a, **_kw: perms_mod.save_settings(target, {"ok": True}))
        monkeypatch.setattr(sys, "argv", ["assemblyzero-permissions.py", "--clean", "--project", "repo-a"])
        with pytest.raises(SystemExit) as exit_exc:
            perms_mod.main()
        assert exit_exc.value.code == 1
        assert "Written file failed validation" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_492_audit_missing_settings_stderr_alerts_and_exits_1(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ):
        monkeypatch.setattr(perms_mod, "get_projects_roots", lambda: [tmp_path])
        monkeypatch.setattr(sys, "argv", ["assemblyzero-permissions.py", "--audit", "--project", "missing-proj"])
        with pytest.raises(SystemExit) as exc:
            perms_mod.main()
        assert exc.value.code == 1
        assert "ERROR: Could not load settings" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_578_clean_and_merge_up_check_clean_project_error_and_exit_1(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ):
        monkeypatch.setattr(perms_mod, "get_projects_roots", lambda: [tmp_path])
        monkeypatch.setattr(sys, "argv", ["assemblyzero-permissions.py", "--clean", "--project", "missing-proj"])
        with pytest.raises(SystemExit) as exc1:
            perms_mod.main()
        assert exc1.value.code == 1
        assert "ERROR: Could not load settings" in capsys.readouterr().err
        assert len(operator_alerts) == 1

        monkeypatch.setattr(sys, "argv", ["assemblyzero-permissions.py", "--merge-up", "--project", "missing-proj"])
        with pytest.raises(SystemExit) as exc2:
            perms_mod.main()
        assert exc2.value.code == 1
        assert len(operator_alerts) == 2

    def test_641_quick_check_error_stderr_alerts_and_returns_2(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ):
        monkeypatch.setattr(perms_mod, "get_projects_roots", lambda: [tmp_path])
        rc = perms_mod.quick_check("missing-proj")
        assert rc == 2
        assert "ERROR: Could not load settings" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_685_merge_up_missing_project_settings_stops_with_alert(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ):
        master = tmp_path / "master.json"
        master.write_text(json.dumps({"permissions": {"allow": [], "deny": []}}), encoding="utf-8")
        monkeypatch.setattr(perms_mod, "get_master_settings_path", lambda: master)
        monkeypatch.setattr(perms_mod, "get_projects_roots", lambda: [tmp_path])
        res = perms_mod.merge_up(["missing-proj"], dry_run=True)
        assert "error" in res
        assert "stopping merge-up" in res["error"]
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_937_merge_up_master_unloadable_stderr_alerts_and_exits_1(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ):
        proj_settings = tmp_path / "repo-a" / ".claude" / "settings.local.json"
        proj_settings.parent.mkdir(parents=True)
        proj_settings.write_text(json.dumps({"permissions": {"allow": [], "deny": []}}), encoding="utf-8")
        monkeypatch.setattr(perms_mod, "get_projects_roots", lambda: [tmp_path])
        monkeypatch.setattr(perms_mod, "get_master_settings_path", lambda: tmp_path / "missing-master.json")
        monkeypatch.setattr(sys, "argv", ["assemblyzero-permissions.py", "--merge-up", "--project", "repo-a", "--dry-run"])
        with pytest.raises(SystemExit) as exc:
            perms_mod.main()
        assert exc.value.code == 1
        assert "ERROR: Could not load master settings" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_946_restore_missing_backup_stderr_alerts_and_exits_1(
        self, monkeypatch, tmp_path, capsys, operator_alerts
    ):
        monkeypatch.setattr(perms_mod, "get_projects_roots", lambda: [tmp_path])
        monkeypatch.setattr(sys, "argv", ["assemblyzero-permissions.py", "--restore", "--project", "repo-a"])
        with pytest.raises(SystemExit) as exc:
            perms_mod.main()
        assert exc.value.code == 1
        assert "ERROR: No backup found" in capsys.readouterr().err
        assert len(operator_alerts) == 1
