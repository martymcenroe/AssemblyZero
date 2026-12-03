"""Regression tests for #4248, #4250, and #4251.

- #4248: tools/view_audit.py imports valid names from assemblyzero.core.audit
  and reads a fixture ReviewAuditLog; an import guard verifies every tools/*.py
  defining a top-level main() imports cleanly and catches broken imports.
- #4250: assemblyzero.core.gate_registry.scan_halt_sites raises HaltScanError
  naming the scope subdirectory and root when the scope does not exist, and
  returns an empty list with a single-line log message when an existing scope
  contains no Python files.
- #4251: the dead files_unparseable field is removed from fail_open_audit,
  gate_registry, and both audit CLI tools; no module under assemblyzero/ or
  tools/ names files_unparseable; both audit tools pass --check and
  --check --strict.
"""

from __future__ import annotations

import ast
import importlib
import importlib.util
import logging
import sys
from pathlib import Path

import pytest

from assemblyzero.core.audit import ReviewAuditLog, create_log_entry
from assemblyzero.core.fail_open_audit import Coverage, scan
from assemblyzero.core.gate_registry import HaltScanError, WalkCoverage, scan_halt_sites

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"


def _discover_tools_with_main(tools_dir: Path) -> list[Path]:
    """Return every *.py under tools_dir defining a top-level main()."""
    found: list[Path] = []
    for path in sorted(tools_dir.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
        if any(
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == "main"
            for node in tree.body
        ):
            found.append(path)
    return found


def _check_tool_imports(tools_dir: Path) -> list[tuple[str, str]]:
    """Import every *.py under tools_dir with a top-level main().

    Returns a list of (filename, error_description) pairs for every module
    that fails to import cleanly.
    """
    failures: list[tuple[str, str]] = []
    original_path = list(sys.path)
    tools_str = str(tools_dir)
    repo_str = str(REPO_ROOT)
    for entry in (tools_str, repo_str):
        if entry not in sys.path:
            sys.path.insert(0, entry)
    try:
        for index, path in enumerate(_discover_tools_with_main(tools_dir)):
            mod_name = f"_tool_import_guard_{index}_{path.stem.replace('-', '_')}"
            spec = importlib.util.spec_from_file_location(mod_name, path)
            if spec is None or spec.loader is None:
                failures.append((path.name, "spec_from_file_location returned None"))
                continue
            mod = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = mod
            try:
                spec.loader.exec_module(mod)
            except Exception as exc:  # noqa: BLE001
                failures.append((path.name, f"{type(exc).__name__}: {exc}"))
            finally:
                sys.modules.pop(mod_name, None)
    finally:
        sys.path[:] = original_path
    return failures


def _load_tool(name: str):
    spec = importlib.util.spec_from_file_location(
        f"_hygiene_tool_{name}", TOOLS_DIR / f"{name}.py",
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# #4248: tools/view_audit.py and tools/* import guard
# ---------------------------------------------------------------------------


class TestViewAuditAndToolImportGuard4248:
    def test_t1_import_tools_view_audit_and_reads_fixture_log(self, tmp_path, capsys):
        repo_str = str(REPO_ROOT)
        added = repo_str not in sys.path
        if added:
            sys.path.insert(0, repo_str)
        try:
            view_audit = importlib.import_module("tools.view_audit")
        finally:
            if added and repo_str in sys.path:
                sys.path.remove(repo_str)

        fixture_log = tmp_path / "logs" / "review_history.jsonl"
        audit_log = ReviewAuditLog(log_path=fixture_log)
        audit_log.log(
            create_log_entry(
                node="review_lld",
                model="test-model",
                model_verified="test-model",
                issue_id=4248,
                verdict="APPROVED",
                critique="Looks solid.",
                tier_1_issues=[],
                raw_response='{"verdict": "APPROVED"}',
                duration_ms=125,
                credential_used="cred-a",
                rotation_occurred=False,
                attempts=1,
            )
        )
        audit_log.log(
            create_log_entry(
                node="review_lld",
                model="test-model",
                model_verified="test-model",
                issue_id=4249,
                verdict="BLOCK",
                critique="Missing edge-case test.",
                tier_1_issues=["Add regression test"],
                raw_response='{"verdict": "BLOCK"}',
                duration_ms=250,
                credential_used="cred-b",
                rotation_occurred=True,
                attempts=2,
            )
        )

        rc = view_audit.main(["--log-path", str(fixture_log), "--tail", "10", "--verbose"])
        out = capsys.readouterr().out
        assert rc == 0
        assert "#4248" in out
        assert "APPROVED" in out
        assert "#4249" in out
        assert "BLOCKED" in out
        assert "Missing edge-case test." in out
        assert "Add regression test" in out
        assert "Total: 2 entries" in out

    def test_r2_every_tool_with_main_imports_cleanly(self):
        discovered = _discover_tools_with_main(TOOLS_DIR)
        assert (TOOLS_DIR / "view_audit.py") in discovered
        assert len(discovered) > 20

        failures = _check_tool_imports(TOOLS_DIR)
        assert failures == [], (
            "tools/*.py module(s) with main() failed to import:\n  "
            + "\n  ".join(f"{name}: {err}" for name, err in failures)
        )

    def test_t2_import_guard_fails_on_fixture_tool_with_missing_import(self, tmp_path):
        broken = tmp_path / "broken_tool.py"
        broken.write_text(
            "from assemblyzero.core.audit import NonExistentAuditSymbol\n\n"
            "def main() -> int:\n"
            "    return 0\n",
            encoding="utf-8",
        )
        healthy = tmp_path / "healthy_tool.py"
        healthy.write_text(
            "from assemblyzero.core.audit import ReviewAuditLog\n\n"
            "def main() -> int:\n"
            "    return 0\n",
            encoding="utf-8",
        )
        helper_without_main = tmp_path / "helper_no_main.py"
        helper_without_main.write_text(
            "from assemblyzero.core.audit import IgnoredWithoutMain\n",
            encoding="utf-8",
        )

        failures = _check_tool_imports(tmp_path)
        assert len(failures) == 1
        filename, error = failures[0]
        assert filename == "broken_tool.py"
        assert "ImportError" in error
        assert "NonExistentAuditSymbol" in error


# ---------------------------------------------------------------------------
# #4250: scan_halt_sites missing and empty scope handling
# ---------------------------------------------------------------------------


class TestScanHaltSitesScopeValidation4250:
    def test_t1_missing_scope_raises_naming_scope_and_root(self, tmp_path):
        missing = Path("nonexistent/scope_dir")
        with pytest.raises(HaltScanError) as raised:
            scan_halt_sites(tmp_path, missing)
        msg = str(raised.value)
        assert "nonexistent/scope_dir" in msg or "scope_dir" in msg
        assert str(tmp_path) in msg

    def test_t1_default_missing_scope_raises_naming_workflows_and_root(self, tmp_path):
        with pytest.raises(HaltScanError) as raised:
            scan_halt_sites(tmp_path)
        msg = str(raised.value)
        assert "workflows" in msg
        assert str(tmp_path) in msg

    def test_t2_empty_existing_scope_returns_empty_and_logs_one_line(
        self, tmp_path, caplog,
    ):
        empty_scope = tmp_path / "empty_scope"
        empty_scope.mkdir()
        (empty_scope / "README.md").write_text("not python\n", encoding="utf-8")

        with caplog.at_level(logging.INFO, logger="assemblyzero.core.gate_registry"):
            sites, coverage = scan_halt_sites(tmp_path, Path("empty_scope"))

        assert sites == []
        assert coverage.files_scanned == 0
        assert coverage.functions_scanned == 0
        assert len(caplog.records) == 1
        logged = caplog.records[0].getMessage()
        assert "\n" not in logged
        assert "empty_scope" in logged
        assert "0 Python files" in logged


# ---------------------------------------------------------------------------
# #4251: files_unparseable removed with all readers
# ---------------------------------------------------------------------------


def _find_files_unparseable_in_ast(root: Path) -> list[str]:
    """AST scan over assemblyzero/ and tools/ for any files_unparseable name."""
    hits: list[str] = []
    for subdir in ("assemblyzero", "tools"):
        base = root / subdir
        for path in sorted(base.rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            rel = str(path.relative_to(root)).replace("\\", "/")
            tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and node.attr == "files_unparseable":
                    hits.append(f"{rel}:{node.lineno} attr")
                elif isinstance(node, ast.Name) and node.id == "files_unparseable":
                    hits.append(f"{rel}:{node.lineno} name")
                elif isinstance(node, ast.arg) and node.arg == "files_unparseable":
                    hits.append(f"{rel}:{node.lineno} arg")
                elif isinstance(node, ast.keyword) and node.arg == "files_unparseable":
                    hits.append(f"{rel}:{node.lineno} kwarg")
                elif (
                    isinstance(node, ast.Constant)
                    and isinstance(node.value, str)
                    and "files_unparseable" in node.value
                ):
                    hits.append(f"{rel}:{node.lineno} str")
    return hits


class TestFilesUnparseableRemoved4251:
    def test_t1_no_module_under_assemblyzero_or_tools_names_files_unparseable(self):
        assert _find_files_unparseable_in_ast(REPO_ROOT) == []
        assert not hasattr(Coverage(), "files_unparseable")
        assert not hasattr(WalkCoverage(), "files_unparseable")

        audit_fail_open = _load_tool("audit_fail_open")
        audit_halt_sites = _load_tool("audit_halt_sites")
        assert "Files that would NOT parse" not in audit_fail_open.render_report(
            [], Coverage(),
        )
        assert "Files that would NOT parse" not in audit_halt_sites.render_report(
            [], WalkCoverage(),
        )

    def test_t2_both_audit_tools_pass_check_and_strict(self, tmp_path, monkeypatch, capsys):
        audit_fail_open = _load_tool("audit_fail_open")
        audit_halt_sites = _load_tool("audit_halt_sites")

        rc_fo = audit_fail_open.main(["--check"])
        out_fo = capsys.readouterr().out
        assert rc_fo == 0
        assert "PASS" in out_fo

        rc_hs = audit_halt_sites.main(["--check"])
        out_hs = capsys.readouterr().out
        assert rc_hs == 0
        assert "PASS" in out_hs

        # Verify --check --strict end-to-end against fresh baselines measured
        # from this tree (without re-introducing #3523/#3527 PR-gate churn).
        fo_baseline = tmp_path / "fail_open_baseline.json"
        findings, fo_cov = scan(REPO_ROOT, audit_fail_open.DEFAULT_SUBDIRS)
        audit_fail_open.write_baseline(findings, fo_cov, fo_baseline)
        monkeypatch.setattr(audit_fail_open, "BASELINE_PATH", fo_baseline)
        rc_fo_strict = audit_fail_open.main(["--check", "--strict"])
        out_fo_strict = capsys.readouterr().out
        assert rc_fo_strict == 0
        assert "denominator matches" in out_fo_strict

        hs_baseline = tmp_path / "gate_registry_baseline.json"
        sites, hs_cov = scan_halt_sites(REPO_ROOT)
        audit_halt_sites.write_baseline(sites, hs_cov, hs_baseline)
        monkeypatch.setattr(audit_halt_sites, "BASELINE_PATH", hs_baseline)
        rc_hs_strict = audit_halt_sites.main(["--check", "--strict"])
        out_hs_strict = capsys.readouterr().out
        assert rc_hs_strict == 0
        assert "denominator matches" in out_hs_strict
