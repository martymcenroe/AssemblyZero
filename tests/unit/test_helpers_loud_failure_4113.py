"""Standard 0034 loud-failure regression tests for tools helpers batch.

Covers all 23 sweep sites across eight issues:
- #4113 tools/test_gate/auditor.py (3 sites)
- #4114 tools/test_gate/parser.py (2 sites)
- #4116 tools/update-doc-refs.py (4 sites)
- #4123 tools/verdict_analyzer/database.py (2 sites)
- #4124 tools/verdict_analyzer/parser.py (3 sites)
- #4125 tools/verdict_analyzer/patterns.py (1 site)
- #4126 tools/verdict_analyzer/scanner.py (5 sites)
- #4129 tools/wait_for_pr.py (3 sites)
"""

from __future__ import annotations

import importlib.util
import json
import sqlite3
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import wait_for_pr

from tools.test_gate.auditor import find_audit_block, parse_audit_block
from tools.test_gate.parser import run_pytest
from tools.verdict_analyzer.database import SCHEMA_VERSION, VerdictDatabase
from tools.verdict_analyzer.parser import (
    PARSER_VERSION,
    BlockingIssue,
    VerdictRecord,
    parse_verdict,
)
from tools.verdict_analyzer.patterns import map_category_to_section
from tools.verdict_analyzer.scanner import (
    _scan_directory,
    discover_verdicts,
    load_registry,
    scan_repos,
)


def _load_update_doc_refs():
    spec = importlib.util.spec_from_file_location(
        "update_doc_refs_mod", TOOLS_DIR / "update-doc-refs.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ---------------------------------------------------------------------------
# #4113 tools/test_gate/auditor.py (3 sites)
# ---------------------------------------------------------------------------


class TestTestGateAuditorLoudFailure:
    def test_auditor_38_missing_explicit_audit_file_raises_and_alerts(
        self, tmp_path, capsys, operator_alerts
    ) -> None:
        with pytest.raises(FileNotFoundError):
            find_audit_block("<!-- SKIPPED TEST AUDIT -->\n<!-- END SKIPPED TEST AUDIT -->", audit_file=tmp_path / "missing.md")
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_auditor_71_unclosed_audit_block_logs_error_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.chdir(tmp_path)
        result = find_audit_block("<!-- SKIPPED TEST AUDIT -->\n| Test | Status |\nno end")
        assert result is None
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_auditor_118_malformed_table_row_raises_and_alerts(
        self, capsys, operator_alerts
    ) -> None:
        raw = (
            "<!-- SKIPPED TEST AUDIT -->\n"
            "| Test | Status | Justification | Owner | Expires |\n"
            "|------|--------|---------------|-------|---------|\n"
            "| broken_row_with_only_two_cols | VERIFIED |\n"
            "<!-- END SKIPPED TEST AUDIT -->"
        )
        with pytest.raises(ValueError, match="broken_row_with_only_two_cols"):
            parse_audit_block(raw, source="file")
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts


# ---------------------------------------------------------------------------
# #4114 tools/test_gate/parser.py (2 sites)
# ---------------------------------------------------------------------------


class TestTestGateParserLoudFailure:
    def test_parser_62_pytest_timeout_logs_error_and_alerts(
        self, monkeypatch, operator_alerts
    ) -> None:
        mock_proc = mock.MagicMock()
        mock_proc.communicate.side_effect = [
            subprocess.TimeoutExpired(cmd="pytest", timeout=5, output="tests/a.py::test_x "),
            ("", ""),
        ]
        mock_proc.poll.return_value = None
        monkeypatch.setattr("tools.test_gate.parser.subprocess.Popen", mock.Mock(return_value=mock_proc))

        rc, _out, err = run_pytest(["tests/"], timeout=5)
        assert rc == 1
        assert "ERROR:" in err
        assert "timed out" in err
        assert operator_alerts

    def test_parser_72_pytest_not_found_logs_error_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            "tools.test_gate.parser.subprocess.Popen",
            mock.Mock(side_effect=FileNotFoundError("python missing")),
        )
        rc, _out, err = run_pytest(["tests/"])
        assert rc == 1
        assert "ERROR:" in err
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts


# ---------------------------------------------------------------------------
# #4116 tools/update-doc-refs.py (4 sites)
# ---------------------------------------------------------------------------


class TestUpdateDocRefsLoudFailure:
    def test_update_doc_refs_158_unreadable_markdown_raises_and_alerts(
        self, tmp_path, capsys, operator_alerts
    ) -> None:
        mod = _load_update_doc_refs()
        md = tmp_path / "doc.md"
        md.write_bytes(b"\xff\xfe\xfd")
        with pytest.raises(UnicodeDecodeError):
            mod.scan_project(tmp_path)
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_update_doc_refs_219_apply_fixes_failure_raises_and_alerts(
        self, tmp_path, capsys, operator_alerts
    ) -> None:
        mod = _load_update_doc_refs()
        missing = tmp_path / "missing.md"
        with pytest.raises(FileNotFoundError):
            mod.apply_fixes(missing, tmp_path)
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_update_doc_refs_261_bad_project_path_exits_1_and_alerts(
        self, tmp_path, capsys, operator_alerts
    ) -> None:
        mod = _load_update_doc_refs()
        rc = mod.main(["--project", str(tmp_path / "nope")])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_update_doc_refs_278_report_write_failure_exits_1_and_alerts(
        self, tmp_path, capsys, operator_alerts
    ) -> None:
        mod = _load_update_doc_refs()
        (tmp_path / "doc.md").write_text("See docs/0002-coding-standards.md\n", encoding="utf-8")
        # Pass an existing directory as --report so write_text raises IsADirectoryError
        bad_report = tmp_path / "dir_as_report"
        bad_report.mkdir()
        rc = mod.main(["--project", str(tmp_path), "--report", str(bad_report)])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts


# ---------------------------------------------------------------------------
# #4123 tools/verdict_analyzer/database.py (2 sites)
# ---------------------------------------------------------------------------


class TestVerdictDatabaseLoudFailure:
    def test_database_53_newer_schema_version_raises_and_alerts(
        self, tmp_path, capsys, operator_alerts
    ) -> None:
        db_path = tmp_path / "future.db"
        conn = sqlite3.connect(str(db_path))
        conn.execute("CREATE TABLE schema_version (version INTEGER PRIMARY KEY)")
        conn.execute("INSERT INTO schema_version (version) VALUES (?)", (SCHEMA_VERSION + 5,))
        conn.commit()
        conn.close()

        with pytest.raises(RuntimeError, match="newer than supported"):
            VerdictDatabase(db_path)
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_database_278_foreign_keys_enabled_cascades_blocking_issues(
        self, tmp_path
    ) -> None:
        db_path = tmp_path / "cascade.db"
        verdict_file = str(tmp_path / "example_verdict.md")
        with VerdictDatabase(db_path) as db:
            db.upsert_verdict(
                VerdictRecord(
                    filepath=verdict_file,
                    verdict_type="lld",
                    decision="BLOCKED",
                    content_hash="hash1",
                    parser_version=PARSER_VERSION,
                    blocking_issues=[
                        BlockingIssue(tier=1, category="security", description="SQLi"),
                    ],
                )
            )
            db.delete_verdict(verdict_file)
            count = db.conn.execute("SELECT COUNT(*) FROM blocking_issues").fetchone()[0]
            assert count == 0


# ---------------------------------------------------------------------------
# #4124 tools/verdict_analyzer/parser.py (3 sites)
# ---------------------------------------------------------------------------


class TestVerdictParserLoudFailure:
    def test_parser_58_undeterminable_verdict_type_raises_and_alerts(
        self, tmp_path, capsys, operator_alerts
    ) -> None:
        path = tmp_path / "mystery.md"
        path.write_text("# Mystery Document\n**Verdict: APPROVED**\n", encoding="utf-8")
        with pytest.raises(ValueError, match="verdict type"):
            parse_verdict(path)
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_parser_79_unparseable_decision_raises_and_alerts(
        self, tmp_path, capsys, operator_alerts
    ) -> None:
        path = tmp_path / "lld_missing_decision.md"
        path.write_text("# LLD Review: #42\nNo verdict marker here.\n", encoding="utf-8")
        with pytest.raises(ValueError, match="decision"):
            parse_verdict(path)
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_parser_168_unparsed_blocking_section_raises_and_alerts(
        self, tmp_path, capsys, operator_alerts
    ) -> None:
        path = tmp_path / "lld_bad_issues.md"
        path.write_text(
            "# Governance Verdict: BLOCKED\n\n"
            "## Blocking Issues\n"
            "Prose describing a serious security flaw without any Tier bullets.\n",
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="neither verdict format"):
            parse_verdict(path)
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts


# ---------------------------------------------------------------------------
# #4125 tools/verdict_analyzer/patterns.py (1 site)
# ---------------------------------------------------------------------------


class TestVerdictPatternsLoudFailure:
    def test_patterns_68_unknown_category_raises_and_alerts(
        self, capsys, operator_alerts
    ) -> None:
        with pytest.raises(ValueError, match="totally_unknown"):
            map_category_to_section("totally_unknown")
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts


# ---------------------------------------------------------------------------
# #4126 tools/verdict_analyzer/scanner.py (5 sites)
# ---------------------------------------------------------------------------


class TestVerdictScannerLoudFailure:
    def test_scanner_60_missing_registered_repo_raises_and_alerts(
        self, tmp_path, capsys, operator_alerts
    ) -> None:
        reg = tmp_path / "project-registry.json"
        reg.write_text(json.dumps([str(tmp_path / "gone")]), encoding="utf-8")
        with pytest.raises(FileNotFoundError, match="gone"):
            load_registry(reg)
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_scanner_113_discover_verdicts_oserror_raises_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        repo = tmp_path / "repo"
        (repo / "docs" / "verdicts").mkdir(parents=True)
        monkeypatch.setattr(
            "tools.verdict_analyzer.scanner._scan_directory",
            mock.Mock(side_effect=OSError("io failure")),
        )
        with pytest.raises(OSError, match="io failure"):
            list(discover_verdicts(repo))
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_scanner_132_resolve_oserror_raises_and_alerts(
        self, tmp_path, capsys, operator_alerts
    ) -> None:
        bad_dir = mock.MagicMock(spec=Path)
        bad_dir.resolve.side_effect = OSError("resolve boom")
        with pytest.raises(OSError, match="resolve boom"):
            list(_scan_directory(bad_dir, set(), tmp_path))
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_scanner_149_iterdir_oserror_raises_and_alerts(
        self, tmp_path, monkeypatch, capsys, operator_alerts
    ) -> None:
        base = tmp_path / "base"
        base.mkdir()
        monkeypatch.setattr(Path, "iterdir", mock.Mock(side_effect=OSError("perm denied")))
        with pytest.raises(OSError, match="perm denied"):
            list(_scan_directory(base, set(), base))
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts

    def test_scanner_191_parse_failure_raises_and_alerts(
        self, tmp_path, capsys, operator_alerts
    ) -> None:
        repo = tmp_path / "repo"
        vdir = repo / "docs" / "lineage" / "active"
        vdir.mkdir(parents=True)
        (vdir / "bad-verdict.md").write_text("not a valid verdict", encoding="utf-8")
        reg = tmp_path / "project-registry.json"
        reg.write_text(json.dumps([str(repo)]), encoding="utf-8")
        with pytest.raises(ValueError):
            scan_repos(reg, tmp_path / "v.db")
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts


# ---------------------------------------------------------------------------
# #4129 tools/wait_for_pr.py (3 sites)
# ---------------------------------------------------------------------------


class TestWaitForPrLoudFailure:
    def test_wait_for_pr_71_gh_api_failure_logs_stderr_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            wait_for_pr.subprocess,
            "run",
            mock.Mock(return_value=subprocess.CompletedProcess([], 1, "", "rate limited")),
        )
        assert wait_for_pr.fetch("o/r", 42) == {}
        err = capsys.readouterr().err
        assert "ERROR:" in err
        assert "rate limited" in err
        assert operator_alerts

    def test_wait_for_pr_74_invalid_json_logs_raw_output_and_alerts(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            wait_for_pr.subprocess,
            "run",
            mock.Mock(return_value=subprocess.CompletedProcess([], 0, "<html>502</html>", "")),
        )
        assert wait_for_pr.fetch("o/r", 42) == {}
        err = capsys.readouterr().err
        assert "ERROR:" in err
        assert "<html>502</html>" in err
        assert operator_alerts

    def test_wait_for_pr_120_timeout_logs_stderr_error_alerts_and_exits_4(
        self, monkeypatch, capsys, operator_alerts
    ) -> None:
        monkeypatch.setattr(
            wait_for_pr,
            "fetch",
            lambda _r, _p, timeout: {"mergeable_state": "blocked", "merged": False, "state": "open"},
        )
        monkeypatch.setattr(wait_for_pr.time, "sleep", lambda _s: None)
        rc = wait_for_pr.main(["--repo", "o/r", "--pr", "42", "--timeout", "0", "--interval", "0"])
        assert rc == wait_for_pr.EXIT_TIMEOUT
        assert "ERROR:" in capsys.readouterr().err
        assert operator_alerts
