"""Regression tests for testing-sweep follow-up batch 1 (#4301, #4304, #4305, #4306, #4307).

Covers every requirement and test case specified across the five issues:
- #4301: N0's framework-resolution halt and every ERROR print in load_lld.py
  write to sys.stderr.
- #4304: JestRunner.parse_results raises RunnerError naming any missing count
  key (numFailedTests, numPendingTests) instead of defaulting to 0.
- #4305: runbook template heading lookups share one rule matching unnumbered,
  multi-digit, and dotted subsection headings across all three lookups.
- #4306: run_implement_from_lld reads the canonical audit.WORKFLOW_AUDIT_FILE
  and reports missing or unreadable audit logs at ERROR without an empty timeline.
- #4307: dead wrapper removed from verify_phases with zero references in tree.
"""

from __future__ import annotations

import ast
import json
import subprocess
from pathlib import Path

import pytest

from assemblyzero.workflows.testing import audit as testing_audit
from assemblyzero.workflows.testing.framework_detector import TestFramework
from assemblyzero.workflows.testing.nodes import verify_phases
from assemblyzero.workflows.testing.nodes.load_lld import _framework_resolution_failed
from assemblyzero.workflows.testing.runner_registry import get_framework_config
from assemblyzero.workflows.testing.runners import jest_runner
from assemblyzero.workflows.testing.runners.base_runner import RunnerError
from assemblyzero.workflows.testing.templates import runbook
from tools.run_implement_from_lld import RunFailed, _write_status_file

REPO_ROOT = Path(__file__).resolve().parents[2]


# =============================================================================
# #4301: N0 ERROR prints write to sys.stderr
# =============================================================================


def _constant_text(node: ast.AST) -> str:
    """Concatenate string literal fragments from a Constant or f-string."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(
            part.value
            for part in node.values
            if isinstance(part, ast.Constant) and isinstance(part.value, str)
        )
    return ""


def _passes_sys_stderr(call: ast.Call) -> bool:
    for kw in call.keywords:
        if kw.arg != "file":
            continue
        val = kw.value
        if (
            isinstance(val, ast.Attribute)
            and isinstance(val.value, ast.Name)
            and val.value.id == "sys"
            and val.attr == "stderr"
        ):
            return True
    return False


class TestLoadLldErrorStream4301:
    def test_t1_framework_resolution_failed_prints_to_stderr(self, capsys):
        result = _framework_resolution_failed(7, ValueError("x"))

        captured = capsys.readouterr()
        assert "[N0] ERROR" in captured.err
        assert "could not be resolved: x" in captured.err
        assert "ERROR" not in captured.out
        assert "could not be resolved: x" in result["error_message"]

    def test_t2_every_error_print_in_load_lld_targets_stderr(self):
        path = REPO_ROOT / "assemblyzero" / "workflows" / "testing" / "nodes" / "load_lld.py"
        tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))

        error_prints: list[int] = []
        offenders: list[int] = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if not (isinstance(node.func, ast.Name) and node.func.id == "print"):
                continue
            if not node.args:
                continue
            if "ERROR" not in _constant_text(node.args[0]):
                continue
            error_prints.append(node.lineno)
            if not _passes_sys_stderr(node):
                offenders.append(node.lineno)

        assert error_prints, "expected ERROR print calls in load_lld.py"
        assert offenders == [], f"ERROR print(s) missing file=sys.stderr at line(s): {offenders}"


# =============================================================================
# #4304: JestRunner.parse_results refuses missing failure/pending counts
# =============================================================================


class TestJestRunnerMissingCounts4304:
    def _runner(self, monkeypatch, tmp_path: Path) -> jest_runner.JestRunner:
        monkeypatch.setattr(jest_runner.shutil, "which", lambda _name: "/usr/bin/npx")
        return jest_runner.JestRunner(get_framework_config(TestFramework.JEST), str(tmp_path))

    @pytest.mark.parametrize("missing_key", ["numFailedTests", "numPendingTests"])
    def test_t1_missing_count_key_raises_runner_error(
        self, monkeypatch, tmp_path, capsys, missing_key,
    ):
        runner = self._runner(monkeypatch, tmp_path)
        payload = {
            "numPassedTests": 4,
            "numFailedTests": 0,
            "numPendingTests": 0,
        }
        del payload[missing_key]

        with pytest.raises(RunnerError, match=missing_key):
            runner.parse_results(json.dumps(payload), exit_code=0)

        err = capsys.readouterr().err
        assert "ERROR" in err
        assert missing_key in err

    @pytest.mark.parametrize("null_key", ["numFailedTests", "numPendingTests"])
    def test_t1_null_count_value_raises_runner_error(
        self, monkeypatch, tmp_path, null_key,
    ):
        runner = self._runner(monkeypatch, tmp_path)
        payload = {
            "numPassedTests": 4,
            "numFailedTests": 0,
            "numPendingTests": 0,
        }
        payload[null_key] = None

        with pytest.raises(RunnerError, match=null_key):
            runner.parse_results(json.dumps(payload), exit_code=0)

    def test_t2_complete_report_counts_unchanged(self, monkeypatch, tmp_path):
        runner = self._runner(monkeypatch, tmp_path)
        payload = {
            "numPassedTests": 7,
            "numFailedTests": 2,
            "numPendingTests": 1,
            "numTotalTests": 10,
        }

        result = runner.parse_results(json.dumps(payload), exit_code=1)
        assert result["passed"] == 7
        assert result["failed"] == 2
        assert result["skipped"] == 1
        assert result["total"] == 10


# =============================================================================
# #4305: Runbook template heading patterns accept multi-digit & dotted numbers
# =============================================================================


class TestRunbookHeadingNumbers4305:
    def test_t1_multi_digit_dotted_and_unnumbered_headings_found(self, tmp_path):
        lld_multi = (
            "# Feature\n\n"
            "## 2.2 Dependencies\n\n"
            "- Python 3.11+\n\n"
            "### 3.1.4 Steps\n\n"
            "1. Run the migration\n"
            "2. Restart the worker\n\n"
            "## 10. Verification\n\n"
            "- Health check returns 200\n"
        )
        assert runbook.extract_prerequisites_from_lld(lld_multi) == ["Python 3.11+"]
        assert runbook.extract_procedure_from_lld(lld_multi) == [
            "Run the migration",
            "Restart the worker",
        ]
        assert runbook.extract_verification_from_lld(lld_multi) == [
            "Health check returns 200",
        ]

        lld_unnumbered = "## Verification\n\n- Output matches schema\n"
        assert runbook.extract_verification_from_lld(lld_unnumbered) == [
            "Output matches schema",
        ]

        written = runbook.generate_runbook(
            feature_name="Numbered LLD Feature",
            lld_content=lld_multi,
            issue_number=4305,
            repo_root=tmp_path,
        )
        assert written.exists()
        text = written.read_text(encoding="utf-8")
        assert "Python 3.11+" in text
        assert "Run the migration" in text
        assert "Health check returns 200" in text

    @pytest.mark.parametrize(
        "heading_prefix",
        [
            "## ",
            "## 2. ",
            "## 10. ",
            "## 2.2 ",
            "### 3.1.4 ",
            "## 10.2.3. ",
        ],
    )
    def test_t2_all_three_lookups_share_one_heading_rule(self, heading_prefix):
        doc = (
            f"{heading_prefix}Dependencies\n\n"
            "- Prereq alpha\n\n"
            f"{heading_prefix}Steps\n\n"
            "1. Procedure beta\n\n"
            f"{heading_prefix}Verification\n\n"
            "- Verify gamma\n"
        )
        assert runbook.extract_prerequisites_from_lld(doc) == ["Prereq alpha"]
        assert runbook.extract_procedure_from_lld(doc) == ["Procedure beta"]
        assert runbook.extract_verification_from_lld(doc) == ["Verify gamma"]


# =============================================================================
# #4306: run_implement_from_lld reads canonical WORKFLOW_AUDIT_FILE
# =============================================================================


class TestImplementEventTimeline4306:
    def test_t1_timeline_reads_canonical_workflow_audit_file(self, tmp_path):
        # Write via audit.py's own writer; no docs/lineage/workflow-audit.jsonl exists.
        testing_audit.log_workflow_execution(
            tmp_path, 4306, "testing", "start", {"phase": "N0"},
        )
        testing_audit.log_workflow_execution(
            tmp_path, 4306, "testing", "green_passed", {"passed": 5},
        )
        assert not (tmp_path / "docs" / "lineage" / "workflow-audit.jsonl").exists()

        _write_status_file(tmp_path, 4306, "SUCCESS", state={"iteration_count": 1})

        status_path = tmp_path / ".implement-status-4306.json"
        data = json.loads(status_path.read_text(encoding="utf-8"))
        assert [e["event"] for e in data["events"]] == ["start", "green_passed"]
        assert data["events"][1]["details"] == {"passed": 5}

    def test_t1_stale_relative_audit_path_removed_from_launcher(self):
        source = (REPO_ROOT / "tools" / "run_implement_from_lld.py").read_text(encoding="utf-8")
        assert "docs/lineage/workflow-audit.jsonl" not in source

    def test_t2_missing_audit_log_prints_error_and_omits_events(self, tmp_path, capsys):
        assert not Path(testing_audit.WORKFLOW_AUDIT_FILE).exists()

        _write_status_file(tmp_path, 4306, "SUCCESS", state={"iteration_count": 1})

        err = capsys.readouterr().err
        assert "ERROR" in err
        assert str(testing_audit.WORKFLOW_AUDIT_FILE) in err

        status_path = tmp_path / ".implement-status-4306.json"
        data = json.loads(status_path.read_text(encoding="utf-8"))
        assert "events" not in data

    def test_t2_unreadable_audit_log_prints_error_and_raises(
        self, tmp_path, monkeypatch, capsys,
    ):
        unreadable = tmp_path / "audit-is-a-dir"
        unreadable.mkdir()
        monkeypatch.setattr(testing_audit, "WORKFLOW_AUDIT_FILE", unreadable)

        with pytest.raises(RunFailed, match="audit-is-a-dir"):
            _write_status_file(tmp_path, 4306, "SUCCESS", state={"iteration_count": 1})

        err = capsys.readouterr().err
        assert "ERROR" in err
        assert str(unreadable) in err
        assert not (tmp_path / ".implement-status-4306.json").exists()


# =============================================================================
# #4307: dead wrapper removed from verify_phases with zero references in tree
# =============================================================================


class TestDeadFrameworkWrapperRemoved4307:
    def test_t1_dead_wrapper_absent_from_tree(self):
        dead_name = "_resolve_framework" + "_enum"
        assert not hasattr(verify_phases, dead_name)

        result = subprocess.run(
            ["git", "grep", "-n", dead_name, "--", "assemblyzero", "tools", "tests"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 1, f"unexpected references remain:\n{result.stdout}"
        assert result.stdout == ""
