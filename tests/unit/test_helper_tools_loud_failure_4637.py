"""Standard 0034 loud-failure tests for helper and report tools (#4637-#4642, #4059, #4061, #4111).

One test per ledger 0908 sweep site:
- #4637 tools/_gate.py: sites :73, :89, :92
- #4638 tools/_gh_retry.py: site :101
- #4639 tools/_npm_manifest.py: sites :68, :70
- #4641 tools/answer_key_audit.py: sites :50, :53, :60
- #4642 tools/append_session_log.py: sites :172, :194
- #4059 tools/golden_disasters.py: site :66
- #4061 tools/heal_report.py: site :156
- #4111 tools/stash_audit.py: site :236
(#4027 tools/check_requirements.py:99 is already covered by test_precheck_loud_failure.py;
 #4648's retired Cerberus health audit was deleted in PR #4727.)
"""

from __future__ import annotations

import importlib.util
import io
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
import requests

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"


def _load_tool(name: str):
    spec = importlib.util.spec_from_file_location(f"tool_4637_{name}", TOOLS_DIR / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


gate_mod = _load_tool("_gate")
gh_retry_mod = _load_tool("_gh_retry")
npm_mod = _load_tool("_npm_manifest")
answer_key_mod = _load_tool("answer_key_audit")
session_log_mod = _load_tool("append_session_log")
golden_mod = _load_tool("golden_disasters")
heal_report_mod = _load_tool("heal_report")
stash_audit_mod = _load_tool("stash_audit")


# ---------------------------------------------------------------------------
# #4637: tools/_gate.py (3 sites)
# ---------------------------------------------------------------------------


class TestGateLoudFailure4637:
    def test_73_eof_writes_error_stderr_and_alerts(
        self, tmp_path, monkeypatch, operator_alerts, capsys,
    ):
        monkeypatch.setattr(gate_mod, "GATE_REFUSAL_LOG", tmp_path / "refusals.jsonl")
        with pytest.raises(SystemExit) as exc:
            gate_mod.require_confirmation("delete-protection", "org/repo", stream=io.StringIO(""))
        assert exc.value.code == 2
        err = capsys.readouterr().err
        assert "ERROR" in err
        assert "EOF" in err
        assert len(operator_alerts) == 1
        assert "EOF" in operator_alerts[0]["cause"]

    def test_89_refusal_log_oserror_logs_error_alerts_and_exits_2(
        self, tmp_path, monkeypatch, operator_alerts, capsys,
    ):
        bad_log = tmp_path / "log_is_dir"
        bad_log.mkdir()
        monkeypatch.setattr(gate_mod, "GATE_REFUSAL_LOG", bad_log)
        with pytest.raises(SystemExit) as exc:
            gate_mod.require_confirmation(
                "force-push", "org/repo", stream=io.StringIO("wrong\n"),
            )
        assert exc.value.code == 2
        err = capsys.readouterr().err
        assert "ERROR" in err
        assert str(bad_log) in err
        assert len(operator_alerts) == 1
        assert str(bad_log) in operator_alerts[0]["cause"]

    def test_92_phrase_mismatch_writes_error_stderr_and_alerts(
        self, tmp_path, monkeypatch, operator_alerts, capsys,
    ):
        monkeypatch.setattr(gate_mod, "GATE_REFUSAL_LOG", tmp_path / "refusals.jsonl")
        with pytest.raises(SystemExit) as exc:
            gate_mod.require_confirmation(
                "rewrite-history", "org/repo", stream=io.StringIO("nope\n"),
            )
        assert exc.value.code == 2
        err = capsys.readouterr().err
        assert "ERROR" in err
        assert "Confirmation failed" in err
        assert len(operator_alerts) == 1
        assert "nope" in operator_alerts[0]["cause"]


# ---------------------------------------------------------------------------
# #4638: tools/_gh_retry.py (1 site)
# ---------------------------------------------------------------------------


class TestGhRetryLoudFailure4638:
    def test_101_non_integer_retry_after_raises_http_error_and_alerts(
        self, operator_alerts, capsys,
    ):
        resp = requests.Response()
        resp.status_code = 429
        # see #3092: an HTTP-date now parses; a value of neither form is refused.
        resp.headers["Retry-After"] = "soon"

        with (
            patch("requests.request", return_value=resp),
            pytest.raises(requests.HTTPError, match="soon"),
        ):
            gh_retry_mod.request_with_retry("GET", "https://api.github.com/test", "pat")

        assert "ERROR" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "soon" in operator_alerts[0]["cause"]


# ---------------------------------------------------------------------------
# #4639: tools/_npm_manifest.py (2 sites)
# ---------------------------------------------------------------------------


class TestNpmManifestLoudFailure4639:
    def test_68_unreadable_or_corrupt_manifest_raises_and_alerts(
        self, tmp_path, operator_alerts, capsys,
    ):
        pkg_dir = tmp_path / "corrupt"
        pkg_dir.mkdir()
        (pkg_dir / "package.json").write_text("{invalid json", encoding="utf-8")

        with pytest.raises(ValueError, match="package.json"):
            npm_mod.npm_test_script(pkg_dir)

        assert "ERROR" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "package.json" in operator_alerts[0]["cause"]

        unreadable_dir = tmp_path / "unreadable"
        unreadable_dir.mkdir()
        (unreadable_dir / "package.json").mkdir()
        with pytest.raises(OSError, match="package.json"):
            npm_mod.npm_test_script(unreadable_dir)
        assert len(operator_alerts) == 2

    def test_70_non_object_manifest_raises_value_error_and_alerts(
        self, tmp_path, operator_alerts, capsys,
    ):
        pkg_dir = tmp_path / "array_pkg"
        pkg_dir.mkdir()
        (pkg_dir / "package.json").write_text('["not", "an", "object"]', encoding="utf-8")

        with pytest.raises(ValueError, match="package.json"):
            npm_mod.npm_test_script(pkg_dir)

        assert "ERROR" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "not a JSON object" in operator_alerts[0]["cause"]


# ---------------------------------------------------------------------------
# #4641: tools/answer_key_audit.py (3 sites)
# ---------------------------------------------------------------------------


class TestAnswerKeyAuditLoudFailure4641:
    def test_50_missing_repo_writes_error_stderr_alerts_and_exits_2(
        self, tmp_path, operator_alerts, capsys,
    ):
        missing = tmp_path / "no-such-repo"
        rc = answer_key_mod.main(["--repo", str(missing)])
        assert rc == 2
        err = capsys.readouterr().err
        assert "ERROR" in err
        assert str(missing) in err
        assert len(operator_alerts) == 1
        assert str(missing) in operator_alerts[0]["cause"]

    def test_53_audit_exception_alerts_and_exits_1(
        self, tmp_path, operator_alerts, capsys,
    ):
        with patch.object(answer_key_mod, "audit", side_effect=RuntimeError("audit boom")):
            rc = answer_key_mod.main(["--repo", str(tmp_path)])
        assert rc == 1
        assert "audit boom" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "audit boom" in operator_alerts[0]["cause"]

    def test_60_save_write_oserror_alerts_and_exits_1(
        self, tmp_path, operator_alerts, capsys,
    ):
        bad_save = tmp_path / "save_is_dir"
        bad_save.mkdir()
        with (
            patch.object(answer_key_mod, "audit", return_value=([], object())),
            patch.object(answer_key_mod, "render", return_value="report"),
        ):
            rc = answer_key_mod.main(["--repo", str(tmp_path), "--save-path", str(bad_save)])
        assert rc == 1
        assert "ERROR" in capsys.readouterr().err
        assert len(operator_alerts) == 1


# ---------------------------------------------------------------------------
# #4642: tools/append_session_log.py (2 sites)
# ---------------------------------------------------------------------------


class TestAppendSessionLogLoudFailure4642:
    def test_172_missing_args_alerts_and_exits_1(self, operator_alerts, capsys):
        with pytest.raises(SystemExit) as exc:
            session_log_mod.main([])
        assert exc.value.code == 1
        assert "ERROR" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "--template" in operator_alerts[0]["cause"]

    def test_194_log_write_oserror_alerts_and_reraises(
        self, tmp_path, monkeypatch, operator_alerts, capsys,
    ):
        blocker = tmp_path / "not_a_dir"
        blocker.write_text("file blocking mkdir", encoding="utf-8")
        monkeypatch.setattr(session_log_mod, "SESSION_LOGS_DIR", blocker)
        with pytest.raises(OSError):
            session_log_mod.main(["--summary", "test summary"])
        assert "ERROR" in capsys.readouterr().err
        assert len(operator_alerts) == 1


# ---------------------------------------------------------------------------
# #4059: tools/golden_disasters.py (1 site)
# ---------------------------------------------------------------------------


class TestGoldenDisastersLoudFailure4059:
    def test_66_list_with_missing_fixture_logs_error_alerts_and_exits_1(
        self, tmp_path, monkeypatch, operator_alerts, capsys,
    ):
        monkeypatch.setattr(golden_mod, "REPO_ROOT", tmp_path)
        rc = golden_mod.main(["--list"])
        assert rc == 1
        assert "ERROR" in capsys.readouterr().err
        assert len(operator_alerts) == 1


# ---------------------------------------------------------------------------
# #4061: tools/heal_report.py (1 site)
# ---------------------------------------------------------------------------


class TestHealReportLoudFailure4061:
    def test_156_missing_repo_or_missing_ledger_alerts_and_exits_nonzero(
        self, tmp_path, operator_alerts, capsys,
    ):
        missing_repo = tmp_path / "does-not-exist"
        rc_repo = heal_report_mod.main(["--repo", str(missing_repo)])
        assert rc_repo == 2
        assert "ERROR" in capsys.readouterr().err
        assert len(operator_alerts) == 1

        rc_ledger = heal_report_mod.main(["--repo", str(tmp_path)])
        assert rc_ledger == 1
        assert "healing ledger missing" in capsys.readouterr().err
        assert len(operator_alerts) == 2

        bad_ledger = tmp_path / "data" / "speedrun" / "telemetry" / "heals.jsonl"
        bad_ledger.mkdir(parents=True)
        rc_unreadable = heal_report_mod.main(["--repo", str(tmp_path)])
        assert rc_unreadable == 1
        assert "cannot read healing ledger" in capsys.readouterr().err
        assert len(operator_alerts) == 3


# ---------------------------------------------------------------------------
# #4111: tools/stash_audit.py (1 site)
# ---------------------------------------------------------------------------


class TestStashAuditLoudFailure4111:
    def test_236_audit_error_alerts_and_exits_2(
        self, tmp_path, operator_alerts, capsys,
    ):
        rc = stash_audit_mod.main(["--repo", str(tmp_path)])
        assert rc == stash_audit_mod.EXIT_ERROR
        assert "ERROR" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "AuditError" in operator_alerts[0]["cause"]
