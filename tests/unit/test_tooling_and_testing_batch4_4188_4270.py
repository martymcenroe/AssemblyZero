"""Regression tests for Batch 4 (#4188, #4220, #4267, #4270).

Covers every requirement and test case across all four issues:
- #4188: tools/_pat_session.py distinguishes gpg-agent Timeout from missing
  pinentry; reports timeout with "run this step again" advice, never mentions
  pinentry-program, and never claims "nothing was asked of you".
- #4220: tools/compare_profiles.py accepts repeatable --issue N and --since
  <date>, counts only matching runs and calls, and reports the issues and dates
  counted.
- #4267: Playwright's scenario coverage denominator counts only Playwright's
  own scenarios under framework_ownership.py, so a Playwright + pytest run
  reaches 100% when every Playwright scenario passes.
- #4270: extract_paths_from_lld parses both implementation spec Section 2
  (## 2. Files to Implement) and LLD Section 2.1, and raises
  FilesTableNotFoundError naming the headings it looked for when absent.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

REPO = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import _pat_session
import compare_profiles

from assemblyzero.utils.lld_path_enforcer import (
    FilesTableNotFoundError,
    extract_paths_from_lld,
)
from assemblyzero.workflows.testing.framework_detector import (
    CoverageType,
)
from assemblyzero.workflows.testing.framework_detector import (
    TestFramework as _TestFramework,
)
from assemblyzero.workflows.testing.framework_ownership import (
    run_frameworks,
    scenarios_for_framework,
)
from assemblyzero.workflows.testing.nodes import verify_phases
from assemblyzero.workflows.testing.nodes.load_lld import (
    scenarios_from_spec_typescript_tests,
)

# =============================================================================
# #4188: _pat_session distinguishes gpg-agent Timeout from missing pinentry
# =============================================================================


class TestPatSessionAgentTimeout4188:
    _TIMEOUT_STDERR = (
        "gpg: problem with the agent: Timeout\n"
        "gpg: decryption failed: Bad session key\n"
    )

    def test_timeout_stderr_reports_timeout_not_missing_pinentry(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operator_alerts
    ) -> None:
        secret = tmp_path / "cerberus-pem.gpg"
        secret.write_bytes(b"fake gpg blob")
        monkeypatch.setattr(_pat_session, "_ask_passphrase", lambda *_a: b"typed")
        run_mock = mock.Mock(
            return_value=subprocess.CompletedProcess(
                args=[], returncode=2, stdout="", stderr=self._TIMEOUT_STDERR
            )
        )
        monkeypatch.setattr(_pat_session.subprocess, "run", run_mock)

        with pytest.raises(_pat_session.GpgAgentTimeout) as excinfo, (
            _pat_session.cerberus_pem_session(secret)
        ):
            pass

        assert not isinstance(excinfo.value, _pat_session.PinentryUnavailable)
        assert isinstance(excinfo.value, RuntimeError)
        assert run_mock.call_count == 1
        msg = str(excinfo.value)
        assert "timed out" in msg.lower()
        assert "Timeout" in msg
        assert "run this step again" in msg.lower()
        assert "pinentry-program" not in msg
        assert "nothing was asked of you" not in msg.lower()
        assert len(operator_alerts) == 1

    def test_agent_err_timeout_line_reports_timeout_not_pinentry_program(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operator_alerts
    ) -> None:
        secret = tmp_path / "classic-pat.gpg"
        secret.write_bytes(b"fake gpg blob")
        run_mock = mock.Mock(
            return_value=subprocess.CompletedProcess(
                args=[], returncode=0,
                stdout="ERR 83886142 Timeout <Pinentry>\n",
                stderr="",
            )
        )
        monkeypatch.setattr(_pat_session.subprocess, "run", run_mock)

        with pytest.raises(_pat_session.GpgAgentTimeout) as excinfo, (
            _pat_session.classic_pat_session(secret)
        ):
            pass

        msg = str(excinfo.value)
        assert "timed out" in msg.lower()
        assert "pinentry-program" not in msg
        assert "nothing was asked of you" not in msg.lower()
        assert run_mock.call_count == 1
        assert len(operator_alerts) == 1

    def test_non_timeout_agent_problem_still_raises_pinentry_unavailable(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("GPG_TTY", "/dev/pts/4")
        with pytest.raises(_pat_session.PinentryUnavailable) as excinfo:
            _pat_session._stop_if_no_prompt(
                "gpg: problem with the agent: Inappropriate ioctl for device",
                _pat_session.SECRET_CLASSIC_PAT,
            )
        msg = str(excinfo.value)
        assert "nothing was asked of you" in msg
        assert "pinentry-program" in msg


# =============================================================================
# #4220: compare_profiles.py --issue and --since filters + scope reporting
# =============================================================================


def _write_bench_records(repo: Path) -> None:
    records = repo / "data" / "speedrun" / "telemetry" / "run-records.jsonl"
    records.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        # Issue 2 on 2026-10-20 (gemini, passed)
        {"ts": "2026-10-20T10:00:00Z", "run_tag": "run-issue2-old", "profile": "gemini",
         "event": "stage.enter", "stage": "spec"},
        {"ts": "2026-10-20T10:02:00Z", "run_tag": "run-issue2-old", "profile": "gemini",
         "event": "run.terminal", "outcome": "passed"},
        # Issue 4 on 2026-10-28 (gemini, passed)
        {"ts": "2026-10-28T10:00:00Z", "run_tag": "run-issue4-new", "profile": "gemini",
         "event": "stage.enter", "stage": "spec"},
        {"ts": "2026-10-28T10:03:00Z", "run_tag": "run-issue4-new", "profile": "gemini",
         "event": "run.terminal", "outcome": "passed"},
        # Issue 9 on 2026-10-29 (gemini, failed)
        {"ts": "2026-10-29T10:00:00Z", "run_tag": "run-issue9-new", "profile": "gemini",
         "event": "stage.enter", "stage": "spec"},
        {"ts": "2026-10-29T10:04:00Z", "run_tag": "run-issue9-new", "profile": "gemini",
         "event": "run.terminal", "outcome": "failed", "furthest_node": "N5"},
    ]
    records.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")

    approved = json.dumps({"verdict": "APPROVED"})
    blocked = json.dumps({"verdict": "BLOCKED"})
    for issue, tag, ts, verdict in (
        (2, "run-issue2-old", "2026-10-20T10:01:00Z", approved),
        (4, "run-issue4-new", "2026-10-28T10:01:00Z", approved),
        (9, "run-issue9-new", "2026-10-29T10:01:00Z", blocked),
    ):
        call_file = repo / "docs" / "lineage" / "active" / f"{issue}-spec" / "calls.jsonl"
        call_file.parent.mkdir(parents=True, exist_ok=True)
        call_file.write_text(
            json.dumps({
                "seq": 1, "ts": ts, "run_tag": tag, "profile": "gemini",
                "seat": "spec.review", "response": verdict,
            }) + "\n",
            encoding="utf-8",
        )


class TestCompareProfilesFilters4220:
    def test_t1_issue_filter_counts_only_selected_issues_and_reports_scope(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        repo = tmp_path / "bench"
        _write_bench_records(repo)
        out = tmp_path / "report.md"

        rc = compare_profiles.main([
            "--repo", str(repo),
            "--issue", "2",
            "--issue", "4",
            "--out", str(out),
        ])
        assert rc == 0

        report = out.read_text(encoding="utf-8")
        assert "#2, #4" in report
        assert "#9" not in report
        assert "Dates counted:" in report
        assert "2026-10-20T10:00:00Z" in report
        assert "2026-10-28T10:03:00Z" in report

        table_rows = [
            line for line in report.splitlines()
            if line.startswith("| gemini ")
        ]
        assert len(table_rows) == 1
        cells = [c.strip() for c in table_rows[0].strip("|").split("|")]
        assert cells[1] == "2"  # runs: issue 2 and issue 4 only
        assert cells[2] == "2"  # issues rolled: 2 and 4
        assert cells[3] == "2"  # issues landed: 2 and 4
        assert "APPROVED 2 / BLOCKED 0" in cells[4]
        assert cells[8] == "-"  # issue 9's failure excluded

    def test_since_filter_excludes_earlier_runs_and_calls(
        self, tmp_path: Path
    ) -> None:
        repo = tmp_path / "bench"
        _write_bench_records(repo)
        out = tmp_path / "since-report.md"

        rc = compare_profiles.main([
            "--repo", str(repo),
            "--since", "2026-10-28",
            "--out", str(out),
        ])
        assert rc == 0

        report = out.read_text(encoding="utf-8")
        assert "since 2026-10-28" in report
        assert "#4, #9" in report
        assert "#2" not in report

        table_rows = [
            line for line in report.splitlines()
            if line.startswith("| gemini ")
        ]
        cells = [c.strip() for c in table_rows[0].strip("|").split("|")]
        assert cells[1] == "2"  # issue 4 and issue 9 only
        assert "APPROVED 1 / BLOCKED 1" in cells[4]

    def test_invalid_since_exits_1_and_alerts(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], operator_alerts
    ) -> None:
        repo = tmp_path / "bench"
        _write_bench_records(repo)

        rc = compare_profiles.main([
            "--repo", str(repo),
            "--since", "not-a-date",
        ])
        assert rc == 1
        assert "ERROR: compare_profiles failed" in capsys.readouterr().err
        assert len(operator_alerts) == 1


# =============================================================================
# #4267: Playwright scenario coverage counts only Playwright's own scenarios
# =============================================================================


class TestPlaywrightScenarioCoverageOwnership4267:
    def test_t1_playwright_plus_pytest_gives_playwright_100_percent_over_own_scenarios(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        pytest_cfg = {
            "framework": "pytest",
            "working_directory": ".",
            "coverage_target_percent": 90,
        }
        pw_cfg = {
            "framework": "playwright",
            "working_directory": ".",
            "coverage_type": CoverageType.SCENARIO,
            "coverage_target_percent": 100,
        }
        scenarios = [
            {"name": "test_api_a", "test_type": "unit", "test_file": "tests/test_api.py"},
            {"name": "test_api_b", "test_type": "unit", "test_file": "tests/test_api.py"},
            {"name": "test_api_c", "test_type": "integration", "test_file": "tests/test_api.py"},
            {"name": "login flow", "test_type": "e2e", "test_file": "e2e/login.spec.ts"},
            {"name": "dashboard flow", "test_type": "e2e", "test_file": "e2e/login.spec.ts"},
        ]

        runner = mock.MagicMock()
        runner.require_dependencies.return_value = None
        runner.run_tests.return_value = {
            "raw_output": "2 passed",
            "passed": 2,
            "failed": 0,
            "errors": 0,
            "total": 2,
            "exit_code": 0,
        }
        runner.compute_scenario_coverage.side_effect = (
            lambda res, total: res["passed"] / total
        )
        runner.run_lint.return_value = None
        monkeypatch.setattr(verify_phases, "get_runner", lambda *_a, **_k: runner)
        monkeypatch.setattr(verify_phases, "_save_phase_output", lambda *_a, **_k: 1)
        monkeypatch.setattr(verify_phases, "log_workflow_execution", lambda *_a, **_k: None)

        state = {
            "issue_number": 4267,
            "repo_root": str(tmp_path),
            "framework_config": pw_cfg,
            "framework_configs": [pytest_cfg, pw_cfg],
            "test_files": [str(tmp_path / "e2e" / "login.spec.ts")],
            "test_scenarios": scenarios,
            "total_scenarios": len(scenarios),  # 5 across both frameworks
            "full_suite_validated": True,
            "skip_e2e": True,
        }

        result = verify_phases._verify_green_non_pytest(
            state, pw_cfg, _TestFramework.PLAYWRIGHT,
        )
        assert result["error_message"] == ""
        assert result["coverage_achieved"] == pytest.approx(100.0)
        assert result["next_node"] == "N7_finalize"
        runner.compute_scenario_coverage.assert_called_once()
        _res_arg, denom_arg = runner.compute_scenario_coverage.call_args.args
        assert denom_arg == 2

    def test_e2e_vs_unit_test_type_ownership_without_file_paths(
        self, tmp_path: Path
    ) -> None:
        state = {
            "framework_configs": [
                {"framework": "pytest", "working_directory": "."},
                {"framework": "playwright", "working_directory": "."},
            ],
        }
        frameworks = run_frameworks(state)
        scenarios = [
            {"name": "test_unit_1", "test_type": "unit"},
            {"name": "test_unit_2", "test_type": "unit"},
            {"name": "test_browser_1", "test_type": "e2e"},
        ]

        py_owned = scenarios_for_framework(scenarios, frameworks[0], frameworks, str(tmp_path))
        pw_owned = scenarios_for_framework(scenarios, frameworks[1], frameworks, str(tmp_path))
        assert [s["name"] for s in py_owned] == ["test_unit_1", "test_unit_2"]
        assert [s["name"] for s in pw_owned] == ["test_browser_1"]

    def test_spec_typescript_tests_preserve_fence_file_path_for_ownership(self) -> None:
        spec = """# Implementation Spec

## 10. Test Specifications

```ts
// e2e/checkout.spec.ts
import { test, expect } from "@playwright/test";

test("REQ-1 checkout completes", async () => {
  expect(1).toBe(1);
});
```
"""
        scenarios = scenarios_from_spec_typescript_tests(spec)
        assert len(scenarios) == 1
        assert scenarios[0]["test_file"] == "e2e/checkout.spec.ts"


# =============================================================================
# #4270: extract_paths_from_lld parses spec Section 2 and raises when absent
# =============================================================================


class TestExtractPathsFromSpecAndLoudMissing4270:
    _REAL_SPEC = """# Implementation Spec: Issue #4270

## 1. Overview

Summary of work.

## 2. Files to Implement

| Order | File | Change Type | Description |
|-------|------|-------------|-------------|
| 1 | `assemblyzero/utils/lld_path_enforcer.py` | Modify | Parse spec files table |
| 2 | `tests/unit/test_lld_path_enforcer.py` | Modify | Add spec table tests |
| 3 | `pyproject.toml` | Modify | Config entry |

## 3. Current State

Details.
"""

    def test_t1_real_implementation_spec_yields_all_paths(self) -> None:
        spec = extract_paths_from_lld(self._REAL_SPEC)

        assert spec["implementation_files"] == ["assemblyzero/utils/lld_path_enforcer.py"]
        assert spec["test_files"] == ["tests/unit/test_lld_path_enforcer.py"]
        assert spec["config_files"] == ["pyproject.toml"]
        assert spec["all_allowed_paths"] == {
            "assemblyzero/utils/lld_path_enforcer.py",
            "tests/unit/test_lld_path_enforcer.py",
            "pyproject.toml",
        }

    def test_t2_document_without_files_table_raises_naming_headings(self) -> None:
        doc = "# Design Document\n\n## 1. Goal\n\nNo files section here.\n"
        with pytest.raises(FilesTableNotFoundError) as excinfo:
            extract_paths_from_lld(doc)

        msg = str(excinfo.value)
        assert "## 2. Files to Implement" in msg
        assert "### 2.1 Files Changed" in msg

    def test_fenced_example_heading_is_not_mistaken_for_real_files_table(self) -> None:
        doc = (
            "# Document\n\n"
            "```markdown\n"
            "## 2. Files to Implement\n"
            "| Order | File | Change Type | Description |\n"
            "| 1 | `fake/example.py` | Add | Example only |\n"
            "```\n"
        )
        with pytest.raises(FilesTableNotFoundError):
            extract_paths_from_lld(doc)
