"""Multi-root Projects conversion tests for #4774 (R3 of #4773).

Covers all three test pillars in #4774:
- T1 (R1): Repository-wide AST scan over `tools/` and `assemblyzero/` listing
  every importer of `assemblyzero.core.projects_root`, every caller of
  `projects_root()` / `projects_root_unix()`, and every `Path.home() / "Projects"`
  expression. Fails if any file is neither converted to the multi-root API nor
  named in the explicit exemption table with its reason.
- T2 (R1, R2): Two-root walker tests for every converted walker (visits repos
  under both roots, reports and refuses to judge/modify duplicate repo names,
  and stops naming any missing root).
- T3 (R3): Two-root locator tests for every converted locator (finds a repo
  only under the second root, and refuses a repo name held under both roots).
"""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from assemblyzero.core import projects_root as pr

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
PKG_DIR = REPO_ROOT / "assemblyzero"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX bash script test")


def _load_tool(module_name: str, filename: str):
    spec = importlib.util.spec_from_file_location(module_name, TOOLS_DIR / filename)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# Helpers for building two-root test fixtures
# ---------------------------------------------------------------------------


def _make_git_dir(root: Path, name: str, *, real_git: bool = False) -> Path:
    repo = root / name
    repo.mkdir(parents=True, exist_ok=True)
    if real_git:
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
    else:
        (repo / ".git").mkdir(exist_ok=True)
    return repo


def _configure_roots(monkeypatch, tmp_path: Path, roots: list[Path]) -> Path:
    roots_file = tmp_path / "projects-roots.json"
    roots_file.write_text(
        json.dumps({"roots": [r.as_posix() for r in roots]}),
        encoding="utf-8",
    )
    cfg = tmp_path / "config.json"
    cfg.write_text(
        json.dumps({"version": "1.0", "paths": {"projects_roots_file": {"unix": str(roots_file)}}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(pr, "CONFIG_PATH", cfg)
    monkeypatch.setattr(pr, "_windows", lambda: False)
    return cfg


# ---------------------------------------------------------------------------
# T1 (R1): Repo-wide AST inventory of every projects_root user
# ---------------------------------------------------------------------------

#: Multi-root API symbols provided by `assemblyzero.core.projects_root`.
MULTI_ROOT_SYMBOLS = frozenset({
    "projects_roots",
    "repositories",
    "locate_repo",
    "missing_roots",
    "read_roots_setting",
    "projects_roots_file",
    "roots_source",
})

#: Files converted to (or defining) the multi-root API from #4773 / #4774.
CONVERTED_MULTI_ROOT: frozenset[str] = frozenset({
    "assemblyzero/core/projects_root.py",
    "tools/assemblyzero-generate.py",
    "tools/assemblyzero-harvest.py",
    "tools/assemblyzero-permissions.py",
    "tools/audit_fully_landed.py",
    "tools/audit_gitignore_drift.py",
    "tools/backfill_assemblyzero_flag.py",
    "tools/backfill_telemetry.py",
    "tools/banned_command_sweep.py",
    "tools/batch_cleanup_quality_hooks.py",
    "tools/batch_cleanup_security_hooks.py",
    "tools/batch_deploy_hooks.py",
    "tools/dependabot_review.py",
    "tools/github_protection_audit.py",
    "tools/land_staged_workflow.py",
    "tools/lint_per_repo_claude_md.py",
    "tools/new_repo.py",
    "tools/repo_drift_check.py",
    "tools/set_projects_roots_file.py",
    "tools/transcript_filters.py",
})

#: Single-root or non-walker files explicitly exempted with documented reasons.
EXEMPTIONS: dict[str, str] = {
    "assemblyzero/workflows/testing/nodes/review_test_plan.py": (
        "Imports only REPO_ROOT for this AssemblyZero checkout itself; never locates sibling repos."
    ),
    "tools/assemblyzero_config.py": (
        "Legacy config provider defining projects_root() / projects_root_unix() / projects_roots_file()."
    ),
    "tools/readonly_attribute_audit.py": (
        "Windows-only NTFS/Drive ReadOnly attribute audit of one tree (--root, defaults to PROJECTS); "
        "exits on Ubuntu/Linux because ext4 has no st_file_attributes."
    ),
}


def inspect_module_root_usage(source: str, filename: str = "<memory>") -> dict[str, object]:
    """AST-inspect Python source for projects_root imports, legacy calls, and Path.home()/'Projects'."""
    tree = ast.parse(source, filename=filename)
    imports_projects_root = False
    imported_names: set[str] = set()
    used_multi_root: set[str] = set()
    legacy_calls: list[str] = []
    home_projects_lines: list[int] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if mod == "assemblyzero.core.projects_root":
                imports_projects_root = True
                for alias in node.names:
                    imported_names.add(alias.name)
                    if alias.name in MULTI_ROOT_SYMBOLS:
                        used_multi_root.add(alias.name)
            elif mod == "assemblyzero.core":
                for alias in node.names:
                    if alias.name == "projects_root":
                        imports_projects_root = True
                        imported_names.add("projects_root")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "assemblyzero.core.projects_root":
                    imports_projects_root = True
                    imported_names.add(alias.name)
        elif isinstance(node, ast.Attribute):
            if node.attr in MULTI_ROOT_SYMBOLS:
                used_multi_root.add(node.attr)
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute) and node.func.attr in (
                "projects_root",
                "projects_root_unix",
            ):
                legacy_calls.append(f"{filename}:{node.lineno}:{node.func.attr}()")
            elif isinstance(node.func, ast.Name) and node.func.id in (
                "projects_root",
                "projects_root_unix",
            ):
                legacy_calls.append(f"{filename}:{node.lineno}:{node.func.id}()")
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            # Matches Path.home() / "Projects"
            left = node.left
            right = node.right
            if (
                isinstance(left, ast.Call)
                and isinstance(left.func, ast.Attribute)
                and left.func.attr == "home"
                and isinstance(left.func.value, ast.Name)
                and left.func.value.id == "Path"
                and isinstance(right, ast.Constant)
                and right.value == "Projects"
            ):
                home_projects_lines.append(node.lineno)

    return {
        "imports_projects_root": imports_projects_root,
        "imported_names": imported_names,
        "used_multi_root": used_multi_root,
        "legacy_calls": legacy_calls,
        "home_projects_lines": home_projects_lines,
    }


class TestT1RepoWideRootInventory:
    def test_t1_every_projects_root_user_is_converted_or_explicitly_exempt(self):
        """#4774 T1: no unconverted projects_root importer, legacy call, or Path.home()/'Projects'."""
        discovered: dict[str, dict[str, object]] = {}
        for root in (TOOLS_DIR, PKG_DIR):
            for path in sorted(root.rglob("*.py")):
                rel = path.relative_to(REPO_ROOT).as_posix()
                info = inspect_module_root_usage(path.read_text(encoding="utf-8-sig"), rel)
                if (
                    info["imports_projects_root"]
                    or info["legacy_calls"]
                    or info["home_projects_lines"]
                ):
                    discovered[rel] = info

        unclassified: list[str] = []
        broken_converted: list[str] = []

        for rel, info in sorted(discovered.items()):
            if rel in CONVERTED_MULTI_ROOT:
                if info["legacy_calls"]:
                    broken_converted.append(f"{rel}: still calls legacy {info['legacy_calls']}")
                if info["home_projects_lines"]:
                    broken_converted.append(
                        f"{rel}: still uses Path.home() / 'Projects' at lines {info['home_projects_lines']}"
                    )
                if "PROJECTS" in info["imported_names"]:
                    broken_converted.append(f"{rel}: still imports single-root PROJECTS constant")
                if rel != "assemblyzero/core/projects_root.py" and not info["used_multi_root"]:
                    broken_converted.append(f"{rel}: imports projects_root without multi-root helper")
            elif rel in EXEMPTIONS:
                assert EXEMPTIONS[rel].strip(), f"Exemption for {rel} lacks a reason"
            else:
                unclassified.append(f"{rel}: {info}")

        # Verify no phantom entries in CONVERTED_MULTI_ROOT or EXEMPTIONS
        for rel in sorted(CONVERTED_MULTI_ROOT | set(EXEMPTIONS)):
            assert (REPO_ROOT / rel).is_file(), f"Phantom entry in T1 registry: {rel}"

        # Also confirm secret-inventory.sh no longer defaults to $HOME/Projects
        secret_sh = (TOOLS_DIR / "secret-inventory.sh").read_text(encoding="utf-8")
        assert "$HOME/Projects" not in secret_sh
        assert "assemblyzero.core.projects_root" in secret_sh

        assert not unclassified, "Unclassified projects_root user(s):\n" + "\n".join(unclassified)
        assert not broken_converted, "Incomplete multi-root conversion(s):\n" + "\n".join(
            broken_converted
        )

    def test_t1_scanner_catches_synthetic_single_root_violations(self):
        """Self-test: prove T1 fails fast on unexempted legacy calls and Path.home()/'Projects'."""
        bad_home = 'from pathlib import Path\np = Path.home() / "Projects" / "demo"\n'
        bad_cfg = "root = config.projects_root()\nunix = config.projects_root_unix()\n"
        bad_const = "from assemblyzero.core.projects_root import PROJECTS\n"

        assert inspect_module_root_usage(bad_home, "a.py")["home_projects_lines"] == [2]
        assert len(inspect_module_root_usage(bad_cfg, "b.py")["legacy_calls"]) == 2
        info_c = inspect_module_root_usage(bad_const, "c.py")
        assert info_c["imports_projects_root"] is True
        assert "PROJECTS" in info_c["imported_names"]
        assert not info_c["used_multi_root"]


# ---------------------------------------------------------------------------
# T2 (R1, R2): Two-root walker tests
# ---------------------------------------------------------------------------


class TestT2ConvertedWalkers:
    def test_t2_lint_per_repo_claude_md_walks_both_roots_flags_dup_stops_missing(
        self, tmp_path: Path, monkeypatch, capsys, operator_alerts
    ):
        mod = _load_tool("lint_claude_4774", "lint_per_repo_claude_md.py")
        r1 = tmp_path / "root1"
        r2 = tmp_path / "root2"
        r1.mkdir()
        r2.mkdir()
        a = _make_git_dir(r1, "alpha")
        b = _make_git_dir(r2, "beta")
        d1 = _make_git_dir(r1, "dup-repo")
        d2 = _make_git_dir(r2, "dup-repo")
        for p in (a, b, d1, d2):
            (p / "CLAUDE.md").write_text("# Tiny\n", encoding="utf-8")

        _configure_roots(monkeypatch, tmp_path, [r1, r2])
        results = mod.scan_fleet(pr.projects_roots(), set())
        by_name = {r.repo_name: r for r in results}
        assert set(by_name) == {"alpha", "beta", "dup-repo"}
        assert by_name["alpha"].status == "STUB"
        assert by_name["beta"].status == "STUB"
        assert by_name["dup-repo"].status == "DUPLICATE"

        # Missing root stops before scanning and names the missing root
        missing = tmp_path / "missing-root"
        _configure_roots(monkeypatch, tmp_path, [r1, missing])
        rc = mod.main(["--source", "working-tree"])
        assert rc == 1
        assert str(missing) in capsys.readouterr().err
        assert operator_alerts

    def test_t2_audit_gitignore_drift_walks_both_roots_applies_safely_stops_missing(
        self, tmp_path: Path, monkeypatch, capsys, operator_alerts
    ):
        mod = _load_tool("gitignore_drift_4774", "audit_gitignore_drift.py")
        r1 = tmp_path / "root1"
        r2 = tmp_path / "root2"
        r1.mkdir()
        r2.mkdir()
        a = _make_git_dir(r1, "alpha", real_git=True)
        b = _make_git_dir(r2, "beta", real_git=True)
        d1 = _make_git_dir(r1, "dup-repo", real_git=True)
        d2 = _make_git_dir(r2, "dup-repo", real_git=True)
        for p in (a, b, d1, d2):
            (p / ".gitignore").write_text("*.log\n", encoding="utf-8")
            subprocess.run(["git", "add", ".gitignore"], cwd=p, check=True)
            subprocess.run(["git", "commit", "-qm", "init"], cwd=p, check=True)

        _configure_roots(monkeypatch, tmp_path, [r1, r2])
        rc = mod.main(["--apply"])
        captured = capsys.readouterr()
        # Exit 2 because dup-repo is duplicated (not judged/modified)
        assert rc == 2
        assert "APPLIED alpha" in captured.out
        assert "APPLIED beta" in captured.out
        assert "dup-repo" in captured.err
        # Both unique repos got updated on their resolved roots; duplicates untouched!
        assert "backfilled from new_repo.py template" in (a / ".gitignore").read_text(encoding="utf-8")
        assert "backfilled from new_repo.py template" in (b / ".gitignore").read_text(encoding="utf-8")
        assert (d1 / ".gitignore").read_text(encoding="utf-8") == "*.log\n"
        assert (d2 / ".gitignore").read_text(encoding="utf-8") == "*.log\n"

        # Missing root stops naming the missing root
        missing = tmp_path / "missing-root"
        _configure_roots(monkeypatch, tmp_path, [r1, missing])
        rc_missing = mod.main([])
        assert rc_missing == 2
        assert str(missing) in capsys.readouterr().err
        assert operator_alerts

    def test_t2_banned_command_sweep_walks_both_roots_flags_dup_stops_missing(
        self, tmp_path: Path, monkeypatch, capsys, operator_alerts
    ):
        mod = _load_tool("banned_sweep_4774", "banned_command_sweep.py")
        r1 = tmp_path / "root1"
        r2 = tmp_path / "root2"
        for root, name in ((r1, "alpha"), (r2, "beta"), (r1, "dup-repo"), (r2, "dup-repo")):
            cmd_dir = root / name / ".claude" / "commands"
            cmd_dir.mkdir(parents=True)
            (cmd_dir / "bad.md").write_text("Run git branch -D foo\n", encoding="utf-8")

        _configure_roots(monkeypatch, tmp_path, [r1, r2])
        rc = mod.main(["--json"])
        captured = capsys.readouterr()
        assert rc == 1
        data = json.loads(captured.out)
        repos_hit = {h["repo"] for h in data["hits"]}
        assert repos_hit == {"alpha", "beta"}
        assert "dup-repo" in data["duplicates"]
        assert "dup-repo" in captured.err

        missing = tmp_path / "missing-root"
        _configure_roots(monkeypatch, tmp_path, [r1, missing])
        rc_missing = mod.main([])
        assert rc_missing == 2
        assert str(missing) in capsys.readouterr().err
        assert operator_alerts

    def test_t2_audit_fully_landed_walks_both_roots_flags_dup_stops_missing(
        self, tmp_path: Path, monkeypatch, capsys, operator_alerts
    ):
        mod = _load_tool("fully_landed_4774", "audit_fully_landed.py")
        r1 = tmp_path / "root1"
        r2 = tmp_path / "root2"
        _make_git_dir(r1, "alpha")
        _make_git_dir(r2, "beta")
        _make_git_dir(r1, "dup-repo")
        _make_git_dir(r2, "dup-repo")

        audited: list[Path] = []

        def fake_audit(repo_path: Path, *, throttle_s: float = 0.0) -> dict:
            audited.append(repo_path)
            return {
                "repo": repo_path.name,
                "clean": True,
                "dirty_count": 0,
                "dangling_wts": False,
                "wt_count": 1,
                "has_stashes": False,
                "stash_count": 0,
                "open_prs": 0,
                "synced": True,
                "is_fully_landed": True,
            }

        monkeypatch.setattr(mod, "audit_repo", fake_audit)
        _configure_roots(monkeypatch, tmp_path, [r1, r2])
        rc = mod.main(["--no-throttle"])
        captured = capsys.readouterr()
        assert rc == 1
        assert [p.name for p in audited] == ["alpha", "beta"]
        assert "dup-repo" in captured.err

        missing = tmp_path / "missing-root"
        _configure_roots(monkeypatch, tmp_path, [r1, missing])
        rc_missing = mod.main(["--no-throttle"])
        assert rc_missing == 1
        assert str(missing) in capsys.readouterr().err
        assert operator_alerts

    def test_t2_backfill_assemblyzero_flag_walks_both_roots_flags_dup_stops_missing(
        self, tmp_path: Path, monkeypatch, capsys, operator_alerts
    ):
        mod = _load_tool("backfill_flag_4774", "backfill_assemblyzero_flag.py")
        r1 = tmp_path / "root1"
        r2 = tmp_path / "root2"
        for root, name in ((r1, "alpha"), (r2, "beta"), (r1, "dup-repo"), (r2, "dup-repo")):
            repo = _make_git_dir(root, name)
            (repo / ".unleashed.json").write_text('{"profile": "default"}\n', encoding="utf-8")

        _configure_roots(monkeypatch, tmp_path, [r1, r2])
        found, twice = mod.discover_repos_across_roots()
        assert [p.name for p in found] == ["alpha", "beta"]
        assert list(twice.keys()) == ["dup-repo"]

        rc = mod.main([])
        captured = capsys.readouterr()
        assert rc == 2
        assert "--- alpha ---" in captured.out
        assert "--- beta ---" in captured.out
        assert "--- dup-repo ---" not in captured.out
        assert "dup-repo" in captured.err

        missing = tmp_path / "missing-root"
        _configure_roots(monkeypatch, tmp_path, [r1, missing])
        with pytest.raises(FileNotFoundError, match=missing.name):
            mod.discover_repos_across_roots()

    def test_t2_assemblyzero_permissions_walks_both_roots_flags_dup_stops_missing(
        self, tmp_path: Path, monkeypatch, capsys
    ):
        mod = _load_tool("az_perms_4774", "assemblyzero-permissions.py")
        r1 = tmp_path / "root1"
        r2 = tmp_path / "root2"
        for root, name in ((r1, "alpha"), (r2, "beta"), (r1, "dup-repo"), (r2, "dup-repo")):
            repo = _make_git_dir(root, name)
            s = repo / ".claude" / "settings.local.json"
            s.parent.mkdir(parents=True)
            s.write_text('{"permissions": {"allow": []}}', encoding="utf-8")

        _configure_roots(monkeypatch, tmp_path, [r1, r2])
        found = mod.find_all_projects()
        assert found == ["alpha", "beta"]
        assert "dup-repo" in capsys.readouterr().err

        # is_session_vend catches worktree paths on root2 too
        vend, _reason = mod.is_session_vend(f"Bash(git -C {r2.as_posix()}/beta-42 status)")
        assert vend is True

        missing = tmp_path / "missing-root"
        _configure_roots(monkeypatch, tmp_path, [r1, missing])
        with pytest.raises(RuntimeError, match=missing.name):
            mod.find_all_projects()

    @POSIX_ONLY
    def test_t2_secret_inventory_sh_walks_both_roots_and_stops_on_missing_root(
        self, tmp_path: Path
    ):
        r1 = tmp_path / "root1"
        r2 = tmp_path / "root2"
        a = _make_git_dir(r1, "alpha", real_git=True)
        b = _make_git_dir(r2, "beta", real_git=True)
        (a / "one.env").write_text("DUMMY=1\n", encoding="utf-8")
        (b / "two.env").write_text("DUMMY=2\n", encoding="utf-8")

        fake_home = tmp_path / "home"
        cfg_dir = fake_home / ".assemblyzero"
        cfg_dir.mkdir(parents=True)
        roots_file = tmp_path / "roots.json"
        roots_file.write_text(json.dumps({"roots": [str(r1), str(r2)]}), encoding="utf-8")
        (cfg_dir / "config.json").write_text(
            json.dumps({"version": "1.0", "paths": {"projects_roots_file": {"unix": str(roots_file)}}}),
            encoding="utf-8",
        )

        # Fake alert recorder + minimal PATH without poetry so python3 fallback uses our env cleanly
        alert_log = tmp_path / "alerts.log"
        recorder = tmp_path / "record_alert.sh"
        recorder.write_text(f"#!/usr/bin/env bash\necho \"$*\" >> {alert_log}\n", encoding="utf-8")
        recorder.chmod(recorder.stat().st_mode | stat.S_IXUSR)

        env = dict(os.environ)
        env["HOME"] = str(fake_home)
        env["TMPDIR"] = str(tmp_path)
        env["AZ_ALERT_CMD"] = str(recorder)
        env.pop("PROJECTS_DIR", None)

        proc = subprocess.run(
            ["bash", str(TOOLS_DIR / "secret-inventory.sh")],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
        assert "one.env" in proc.stdout
        assert "two.env" in proc.stdout

        # Now point roots.json at a missing second root: must stop before scanning
        missing = tmp_path / "missing-root"
        roots_file.write_text(json.dumps({"roots": [str(r1), str(missing)]}), encoding="utf-8")
        proc_missing = subprocess.run(
            ["bash", str(TOOLS_DIR / "secret-inventory.sh")],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc_missing.returncode == 1
        assert str(missing) in proc_missing.stderr
        assert alert_log.is_file()


# ---------------------------------------------------------------------------
# T3 (R3): Two-root locator tests
# ---------------------------------------------------------------------------


class TestT3ConvertedLocators:
    def test_t3_repo_drift_check_finds_second_root_and_refuses_duplicate(
        self, tmp_path: Path, monkeypatch
    ):
        mod = _load_tool("repo_drift_4774", "repo_drift_check.py")
        r1 = tmp_path / "root1"
        r2 = tmp_path / "root2"
        r1.mkdir()
        r2.mkdir()
        beta = _make_git_dir(r2, "beta")
        _make_git_dir(r1, "dup-repo")
        _make_git_dir(r2, "dup-repo")

        _configure_roots(monkeypatch, tmp_path, [r1, r2])

        # Recognises root2 paths in handoff text
        assert mod.extract_repo_names(f"Edited {r2.as_posix()}/beta/app.py") == ["beta"]

        # Locates beta under root2
        def fake_git(args: list[str], cwd: Path):
            if args[:2] == ["symbolic-ref", "--short"]:
                return 0, "origin/main", ""
            if args[:1] == ["fetch"]:
                return 0, "", ""
            if args[:2] == ["rev-list", "--count"]:
                return 0, "0", ""
            return 0, "", ""

        monkeypatch.setattr(mod, "_run_git", fake_git)
        res = mod.check_repo_drift("beta")
        assert res["status"] == "in_sync"
        assert Path(res["path"]) == beta

        # Refuses duplicate repo name held under both roots
        dup_res = mod.check_repo_drift("dup-repo")
        assert dup_res["status"] == "duplicate"
        assert "more than one Projects root" in dup_res["error"]

    def test_t3_github_protection_audit_finds_second_root_and_refuses_duplicate(
        self, tmp_path: Path
    ):
        mod = _load_tool("gh_prot_4774", "github_protection_audit.py")
        r1 = tmp_path / "root1"
        r2 = tmp_path / "root2"
        r1.mkdir()
        r2.mkdir()

        # Put AssemblyZero only under root2 with settings.json configured
        az = r2 / "AssemblyZero" / ".claude"
        az.mkdir(parents=True)
        (az / "settings.json").write_text(
            '{"hooks": {"PreToolUse": [{"command": "secret-guard.sh bash-gate.sh"}]}}',
            encoding="utf-8",
        )
        checks = mod.run_hook_verification([r1, r2])
        assert any("[AssemblyZero]" in c.setting and c.status == "PASS" for c in checks)

        # Duplicate AssemblyZero under both roots -> refused with RuntimeError
        (r1 / "AssemblyZero").mkdir()
        with pytest.raises(RuntimeError, match="more than one Projects root"):
            mod.run_hook_verification([r1, r2])

    def test_t3_assemblyzero_permissions_locator_finds_second_root_and_refuses_duplicate(
        self, tmp_path: Path, monkeypatch
    ):
        mod = _load_tool("az_perms_loc_4774", "assemblyzero-permissions.py")
        r1 = tmp_path / "root1"
        r2 = tmp_path / "root2"
        beta = _make_git_dir(r2, "beta")
        _make_git_dir(r1, "dup-repo")
        _make_git_dir(r2, "dup-repo")
        _configure_roots(monkeypatch, tmp_path, [r1, r2])

        assert mod.get_project_settings_path("beta") == beta / ".claude" / "settings.local.json"
        with pytest.raises(RuntimeError, match="more than one Projects root"):
            mod.get_project_settings_path("dup-repo")

    def test_t3_batch_cleanup_security_hooks_finds_second_root_and_refuses_duplicate(
        self, tmp_path: Path, monkeypatch
    ):
        mod = _load_tool("sec_hooks_4774", "batch_cleanup_security_hooks.py")
        r1 = tmp_path / "root1"
        r2 = tmp_path / "root2"
        beta = _make_git_dir(r2, "beta")
        hooks = beta / ".claude" / "hooks"
        hooks.mkdir(parents=True)
        (hooks / "secret-guard.sh").write_text("#!/bin/bash\n", encoding="utf-8")
        _make_git_dir(r1, "dup-repo")
        _make_git_dir(r2, "dup-repo")
        _configure_roots(monkeypatch, tmp_path, [r1, r2])

        status = mod.cleanup_repo("owner", "beta", dry_run=True)
        assert status.startswith("WOULD CLEAN")

        with pytest.raises(RuntimeError, match="more than one Projects root"):
            mod.cleanup_repo("owner", "dup-repo", dry_run=True)

    def test_t3_batch_cleanup_quality_hooks_finds_second_root_and_refuses_duplicate(
        self, tmp_path: Path, monkeypatch
    ):
        mod = _load_tool("qual_hooks_4774", "batch_cleanup_quality_hooks.py")
        r1 = tmp_path / "root1"
        r2 = tmp_path / "root2"
        beta = _make_git_dir(r2, "beta")
        hooks = beta / ".claude" / "hooks"
        hooks.mkdir(parents=True)
        (hooks / "post-edit-lint.sh").write_text("#!/bin/bash\n", encoding="utf-8")
        _make_git_dir(r1, "dup-repo")
        _make_git_dir(r2, "dup-repo")
        _configure_roots(monkeypatch, tmp_path, [r1, r2])

        status = mod.cleanup_repo("owner", "beta", dry_run=True)
        assert status.startswith("WOULD CLEAN")

        with pytest.raises(RuntimeError, match="more than one Projects root"):
            mod.cleanup_repo("owner", "dup-repo", dry_run=True)

    def test_t3_batch_deploy_hooks_finds_second_root_and_refuses_duplicate(
        self, tmp_path: Path, monkeypatch
    ):
        mod = _load_tool("deploy_hooks_4774", "batch_deploy_hooks.py")
        r1 = tmp_path / "root1"
        r2 = tmp_path / "root2"
        beta = _make_git_dir(r2, "beta")
        _make_git_dir(r1, "dup-repo")
        _make_git_dir(r2, "dup-repo")
        _configure_roots(monkeypatch, tmp_path, [r1, r2])

        assert mod.ensure_cloned("owner", "beta") == beta
        with pytest.raises(RuntimeError, match="more than one Projects root"):
            mod.ensure_cloned("owner", "dup-repo")

    def test_t3_assemblyzero_harvest_finds_second_root_and_refuses_duplicate(
        self, tmp_path: Path, monkeypatch
    ):
        mod = _load_tool("harvest_4774", "assemblyzero-harvest.py")
        r1 = tmp_path / "root1"
        r2 = tmp_path / "root2"
        beta = _make_git_dir(r2, "beta")
        _make_git_dir(r1, "dup-repo")
        _make_git_dir(r2, "dup-repo")
        _configure_roots(monkeypatch, tmp_path, [r1, r2])

        assert mod.resolve_project_path({"name": "beta", "path": "../beta"}) == beta.resolve()
        with pytest.raises(RuntimeError, match="more than one Projects root"):
            mod.resolve_project_path({"name": "dup-repo", "path": "../dup-repo"})

        # Permission scan recognizes root2 path as repo-specific (not generic)
        az = tmp_path / "az"
        az.mkdir()
        monkeypatch.setattr(mod, "ASSEMBLYZERO_ROOT", az)
        settings = beta / ".claude" / "settings.local.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(
            json.dumps({
                "permissions": {
                    "allow": [
                        f"Bash(git -C {r2.as_posix()}/other status)",
                        "Bash(pytest:*)",
                    ]
                }
            }),
            encoding="utf-8",
        )
        cands = mod.scan_project_permissions(beta, "beta")
        assert [c.name for c in cands] == ["Bash(pytest:*)"]

    def test_t3_backfill_telemetry_finds_second_root_and_refuses_duplicate(
        self, tmp_path: Path, monkeypatch
    ):
        mod = _load_tool("backfill_telem_4774", "backfill_telemetry.py")
        r1 = tmp_path / "root1"
        r2 = tmp_path / "root2"
        az = _make_git_dir(r2, "AssemblyZero")
        beta = _make_git_dir(r2, "beta")
        (beta / "logs").mkdir()
        (beta / "logs" / "friction-2026-12-03.jsonl").write_text("", encoding="utf-8")
        _make_git_dir(r1, "dup-repo")
        _make_git_dir(r2, "dup-repo")
        _configure_roots(monkeypatch, tmp_path, [r1, r2])

        assert mod.resolve_workflow_logs_dir() == az / "logs" / "active"
        assert mod.resolve_friction_logs_dir() == beta / "logs"
        assert mod.resolve_friction_logs_dir(repo_name="beta") == beta / "logs"

        with pytest.raises(RuntimeError, match="more than one Projects root"):
            mod.resolve_friction_logs_dir(repo_name="dup-repo")
        with pytest.raises(RuntimeError, match="more than one Projects root"):
            mod.resolve_workflow_logs_dir(repo_name="dup-repo")

    def test_t3_land_staged_workflow_finds_second_root_and_refuses_duplicate(
        self, tmp_path: Path, monkeypatch
    ):
        mod = _load_tool("land_staged_4774", "land_staged_workflow.py")
        r1 = tmp_path / "root1"
        r2 = tmp_path / "root2"
        beta = _make_git_dir(r2, "beta")
        _make_git_dir(r1, "dup-repo")
        _make_git_dir(r2, "dup-repo")
        _configure_roots(monkeypatch, tmp_path, [r1, r2])

        assert mod.checkout_path("beta") == beta
        with pytest.raises(RuntimeError, match="more than one Projects root"):
            mod.checkout_path("dup-repo")

    def test_t3_transcript_filters_strips_paths_under_both_roots(
        self, tmp_path: Path, monkeypatch
    ):
        mod = _load_tool("transcript_filters_4774", "transcript_filters.py")
        r1 = tmp_path / "root1"
        r2 = tmp_path / "root2"
        r1.mkdir()
        r2.mkdir()
        _configure_roots(monkeypatch, tmp_path, [r1, r2])

        assert mod.is_garbage(f"{r1.as_posix()}/alpha (main)") is True
        assert mod.is_garbage(f"{r2.as_posix()}/beta (main)") is True
        assert mod.is_garbage("Normal assistant prose stays intact.") is False
