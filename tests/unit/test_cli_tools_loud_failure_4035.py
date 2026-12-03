"""Regression tests for Standard 0034 loud-failure fixes on CLI tools.

Covers all 27 sweep-ledger sites across four issues:
- #4035: tools/compare_profiles.py (7 sites)
- #4047: tools/enable_wikis.py (5 sites)
- #4081: tools/model_scorecard.py (9 sites)
- #4112: tools/test-gate.py (6 sites)
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import requests

import tools.compare_profiles as cmp_mod
import tools.enable_wikis as wiki_mod
import tools.model_scorecard as score_mod

TOOLS_DIR = Path(__file__).resolve().parents[2] / "tools"


def _load_test_gate():
    spec = importlib.util.spec_from_file_location("test_gate_4035_mod", TOOLS_DIR / "test-gate.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["test_gate_4035_mod"] = mod
    spec.loader.exec_module(mod)
    return mod


gate_mod = _load_test_gate()


# ---------------------------------------------------------------------------
# #4035: tools/compare_profiles.py (7 sites)
# ---------------------------------------------------------------------------


class TestCompareProfilesLoudFailure:
    """Loud-failure regression tests for tools/compare_profiles.py (#4035)."""

    def test_94_unreadable_or_missing_records_file_raises(self, tmp_path):
        with pytest.raises(RuntimeError, match="cannot read JSONL file"):
            cmp_mod._read_jsonl(tmp_path / "missing.jsonl")

    def test_102_malformed_jsonl_line_raises_with_file_and_line(self, tmp_path):
        p = tmp_path / "run-records.jsonl"
        p.write_text('{"ok": true}\n{bad-json\n', encoding="utf-8")
        with pytest.raises(ValueError, match="run-records.jsonl:2"):
            cmp_mod._read_jsonl(p)

    def test_103_no_withdrawn_fail_open_comment_in_source(self):
        source = Path(cmp_mod.__file__).read_text(encoding="utf-8")
        assert "fail-open" not in source.lower()

    def test_114_unparseable_timestamp_raises_with_value(self):
        with pytest.raises(ValueError, match="not-a-ts"):
            cmp_mod._ts("not-a-ts")

    def test_121_non_json_review_response_logs_error_naming_row(self, capsys):
        v = cmp_mod._verdict("not json", context="calls.jsonl:row 3 seat=spec.review")
        assert v == ""
        err = capsys.readouterr().err
        assert "ERROR:" in err
        assert "calls.jsonl:row 3" in err

    def test_131_unreadable_answer_key_audit_raises(self, tmp_path):
        with pytest.raises(RuntimeError, match="cannot read answer-key audit"):
            cmp_mod.answer_key_issues(tmp_path / "missing-key.md")

    def test_279_main_exits_1_and_alerts_on_degraded_read(self, tmp_path, capsys, operator_alerts):
        rc = cmp_mod.main(["--repo", str(tmp_path)])
        assert rc == 1
        assert "ERROR: compare_profiles failed" in capsys.readouterr().err
        assert len(operator_alerts) == 1


# ---------------------------------------------------------------------------
# #4047: tools/enable_wikis.py (5 sites)
# ---------------------------------------------------------------------------


class TestEnableWikisLoudFailure:
    """Loud-failure regression tests for tools/enable_wikis.py (#4047)."""

    def test_57_gh_repo_list_failure_logs_stderr_alerts_and_reraises(
        self, monkeypatch, capsys, operator_alerts
    ):
        def boom(*_a, **_kw):
            raise subprocess.CalledProcessError(1, ["gh", "repo", "list"], stderr="token expired")

        monkeypatch.setattr(wiki_mod.subprocess, "run", boom)
        with pytest.raises(subprocess.CalledProcessError):
            wiki_mod.get_all_repos()
        assert "token expired" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_63_unexpected_gh_output_line_raises_with_line(self, monkeypatch):
        monkeypatch.setattr(
            wiki_mod.subprocess,
            "run",
            lambda *_a, **_kw: subprocess.CompletedProcess(
                args=["gh"], returncode=0, stdout="malformed-line-without-tab\n", stderr=""
            ),
        )
        with pytest.raises(ValueError, match="malformed-line-without-tab"):
            wiki_mod.get_all_repos()

    def test_70_network_exception_caught_per_repo_alerts_and_exits_1(
        self, monkeypatch, capsys, operator_alerts
    ):
        monkeypatch.setattr(wiki_mod, "get_all_repos", lambda: [("repo-a", False), ("repo-b", False)])
        monkeypatch.setattr(wiki_mod, "classic_pat_session", lambda: contextlib.nullcontext("fake-pat"))

        def fake_patch(url, **_kw):
            if url.endswith("/repo-a"):
                raise requests.ConnectionError("dns failure")
            return SimpleNamespace(status_code=200, text="ok")

        monkeypatch.setattr(wiki_mod.requests, "patch", fake_patch)
        rc = wiki_mod.main(["--apply"])
        out = capsys.readouterr()
        assert rc == 1
        assert "dns failure" in out.err
        assert "Done: 1/2 wikis enabled" in out.out
        assert len(operator_alerts) == 1

    def test_78_patch_non_200_logs_stderr_and_alerts(self, monkeypatch, capsys, operator_alerts):
        monkeypatch.setattr(wiki_mod, "get_all_repos", lambda: [("repo-a", False)])
        monkeypatch.setattr(wiki_mod, "classic_pat_session", lambda: contextlib.nullcontext("fake-pat"))
        monkeypatch.setattr(
            wiki_mod.requests,
            "patch",
            lambda *_a, **_kw: SimpleNamespace(status_code=403, text="forbidden"),
        )
        rc = wiki_mod.main(["--apply"])
        err = capsys.readouterr().err
        assert rc == 1
        assert "ERROR:" in err
        assert "HTTP 403" in err
        assert len(operator_alerts) == 1

    def test_119_any_repo_failure_alerts_and_exits_1(self, monkeypatch, operator_alerts):
        monkeypatch.setattr(wiki_mod, "get_all_repos", lambda: [("repo-a", False)])
        monkeypatch.setattr(wiki_mod, "classic_pat_session", lambda: contextlib.nullcontext("fake-pat"))
        monkeypatch.setattr(wiki_mod, "enable_wiki", lambda *_a: (False, "HTTP 500"))
        rc = wiki_mod.main(["--apply"])
        assert rc == 1
        assert len(operator_alerts) == 1
        assert "repo-a" in operator_alerts[0]["cause"]


# ---------------------------------------------------------------------------
# #4081: tools/model_scorecard.py (9 sites)
# ---------------------------------------------------------------------------


class TestModelScorecardLoudFailure:
    """Loud-failure regression tests for tools/model_scorecard.py (#4081)."""

    def test_45_unknown_model_raises(self):
        with pytest.raises(ValueError, match="unknown model"):
            score_mod.estimate_cost("no-such-model", 1000, 1000)

    def test_56_raw_response_without_tokens_marked_unmeasured(self):
        tokens = score_mod.extract_tokens_from_raw("plain text without usage fields")
        assert tokens["measured"] is False
        measured = score_mod.extract_tokens_from_raw('"input_tokens": 10, "output_tokens": 5')
        assert measured["measured"] is True

    def test_98_missing_logs_dir_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError, match="review logs directory not found"):
            score_mod.parse_review_logs(tmp_path / "missing-logs")

    def test_105_malformed_review_log_line_raises_with_file_and_line(self, tmp_path):
        logs = tmp_path / "logs"
        logs.mkdir()
        (logs / "session.jsonl").write_text("{corrupt\n", encoding="utf-8")
        with pytest.raises(ValueError, match="session.jsonl:1"):
            score_mod.parse_review_logs(logs)

    def test_108_missing_timestamp_in_review_log_raises(self, tmp_path):
        logs = tmp_path / "logs"
        logs.mkdir()
        (logs / "session.jsonl").write_text(
            json.dumps({"model": "claude:sonnet", "verdict": "APPROVED"}) + "\n",
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="missing timestamp"):
            score_mod.parse_review_logs(logs)

    def test_146_missing_audit_file_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError, match="workflow audit file not found"):
            score_mod.parse_workflow_audit(tmp_path / "missing-audit.jsonl")

    def test_155_malformed_audit_line_raises_with_file_and_line(self, tmp_path):
        audit = tmp_path / "workflow-audit.jsonl"
        audit.write_text("{broken\n", encoding="utf-8")
        with pytest.raises(ValueError, match="workflow-audit.jsonl:1"):
            score_mod.parse_workflow_audit(audit)

    def test_238_no_data_exits_1_and_alerts(self, tmp_path, capsys, operator_alerts):
        logs = tmp_path / "logs"
        logs.mkdir()
        audit = tmp_path / "workflow-audit.jsonl"
        audit.write_text("", encoding="utf-8")
        rc = score_mod.main(["--logs-dir", str(logs), "--audit-path", str(audit)])
        assert rc == 1
        assert "ERROR: No review log entries found" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_309_unhandled_exception_alerts_and_returns_1(self, tmp_path, capsys, operator_alerts):
        rc = score_mod.main(["--logs-dir", str(tmp_path / "nope"), "--audit-path", str(tmp_path / "nope.jsonl")])
        assert rc == 1
        assert "ERROR: model_scorecard failed" in capsys.readouterr().err
        assert len(operator_alerts) == 1


# ---------------------------------------------------------------------------
# #4112: tools/test-gate.py (6 sites)
# ---------------------------------------------------------------------------


_PYTEST_SKIP_OUT = """\
tests/test_a.py::test_one PASSED
tests/test_security.py::test_auth SKIPPED (deferred)
===== 1 passed, 1 skipped in 0.2s =====
"""


class TestTestGateLoudFailure:
    """Loud-failure regression tests for tools/test-gate.py (#4112)."""

    def test_57_bad_argument_alerts_and_exits_2(self, capsys, operator_alerts):
        with pytest.raises(SystemExit) as exc:
            gate_mod.main(["--audit-file"])
        assert exc.value.code == 2
        assert "ERROR: --audit-file requires a path argument" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_116_missing_pytest_summary_refuses_pass_and_alerts(self, capsys, operator_alerts):
        with patch.object(gate_mod, "run_pytest", return_value=(0, "weird unformatted output\n", "")):
            rc = gate_mod.main(["tests/"])
        assert rc == 1
        assert "without a recognizable summary line" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_123_skip_gate_bypass_logs_error_and_alerts(self, capsys, operator_alerts):
        with patch.object(gate_mod, "run_pytest", return_value=(0, _PYTEST_SKIP_OUT, "")):
            rc = gate_mod.main(["tests/", "--skip-gate-bypass", "urgent fix"])
        assert rc == 0
        err = capsys.readouterr().err
        assert "ERROR: Test gate bypassed" in err
        assert len(operator_alerts) == 1

    def test_141_no_audit_block_alerts_and_returns_1(self, tmp_path, monkeypatch, capsys, operator_alerts):
        monkeypatch.chdir(tmp_path)
        with patch.object(gate_mod, "run_pytest", return_value=(0, _PYTEST_SKIP_OUT, "")):
            rc = gate_mod.main(["tests/"])
        assert rc == 1
        assert "No SKIPPED TEST AUDIT block found" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_178_unaudited_skips_alerts_and_returns_1(self, tmp_path, monkeypatch, capsys, operator_alerts):
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".skip-audit.md").write_text(
            "<!-- SKIPPED TEST AUDIT -->\n"
            "| Test | Status | Justification | Owner | Expires |\n"
            "|------|--------|---------------|-------|---------|\n"
            "| tests/other.py::test_other | VERIFIED | ok | dev | |\n"
            "<!-- END SKIPPED TEST AUDIT -->\n",
            encoding="utf-8",
        )
        with patch.object(gate_mod, "run_pytest", return_value=(0, _PYTEST_SKIP_OUT, "")):
            rc = gate_mod.main(["tests/"])
        assert rc == 1
        assert "Unaudited skipped tests" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_200_unverified_critical_skips_alerts_and_returns_1(self, tmp_path, monkeypatch, capsys, operator_alerts):
        monkeypatch.chdir(tmp_path)
        (tmp_path / ".skip-audit.md").write_text(
            "<!-- SKIPPED TEST AUDIT -->\n"
            "| Test | Status | Justification | Owner | Expires |\n"
            "|------|--------|---------------|-------|---------|\n"
            "| tests/test_security.py::test_auth | UNVERIFIED | needs review | dev | |\n"
            "<!-- END SKIPPED TEST AUDIT -->\n",
            encoding="utf-8",
        )
        with patch.object(gate_mod, "run_pytest", return_value=(0, _PYTEST_SKIP_OUT, "")):
            rc = gate_mod.main(["tests/"])
        assert rc == 1
        assert "Unverified critical skipped tests" in capsys.readouterr().err
        assert len(operator_alerts) == 1
