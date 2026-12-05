"""Regression tests for Standard 0034 loud failure across 9 fleet/utility tools.

Covers 38 sweep sites across:
- #4050: tools/fix_branch_protections.py (6 sites)
- #4085: tools/pat_smoke_test.py (2 sites)
- #4088: tools/prove_idle_timeout.py (2 sites)
- #4091: tools/remediate_fleet_branch_protection.py (6 sites)
- #4094: tools/repo_drift_check.py (4 sites)
- #4095: tools/require_status_check.py (3 sites)
- #4099: tools/run_janitor_workflow.py (4 sites)
- #4101: tools/run_scout_workflow.py (7 sites)
- #4127: tools/verify_gpg_agent_ttl.py (4 sites)
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
import requests

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_TOOLS_DIR = _PROJECT_ROOT / "tools"


def _load_tool(module_name: str, filename: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(module_name, _TOOLS_DIR / filename)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = mod
    spec.loader.exec_module(mod)
    return mod


def _saved_audit_dir(
    tmp_path: Path, no_protection: list[str], wiki_content: list[str]
) -> Path:
    """A folder holding one saved audit-mode report whose A01 and A10 FAIL
    lines name these repos, for fix_branch_protections to read (#3166)."""
    folder = tmp_path / "audits"
    folder.mkdir()
    lines = [
        "# GitHub Protection Audit Report",
        "",
        "**Date:** 2026-01-01T00:00:00+00:00",
        "**Token type:** classic",
        "**Mode(s):** probe, audit",
        "",
        "### FAIL Items (Require Attention)",
        "",
    ]
    lines += [
        f"- **A01** [martymcenroe/{name}] Branch protection exists: No protection on main branch"
        for name in no_protection
    ]
    lines += [
        f"- **A10** [martymcenroe/{name}] Wiki disabled or no content: Wiki enabled with content"
        for name in wiki_content
    ]
    report = folder / "audit-20260101-000000-classic.md"
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return folder


class TestPatSmokeTest4085:
    """#4085: tools/pat_smoke_test.py (2 sites)."""

    def test_site1_non_json_user_response_reports_parse_failure_and_alerts(
        self, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        mod = _load_tool("pat_smoke_test_4085", "pat_smoke_test.py")
        fake_resp = MagicMock(status_code=200, headers={})
        fake_resp.json.side_effect = ValueError("Expecting value")
        with (
            patch.object(mod, "classic_pat_session") as mock_ctx,
            patch.object(mod.requests, "get", return_value=fake_resp),
        ):
            mock_ctx.return_value.__enter__.return_value = "fake-pat"
            rc = mod.main()
        assert rc == 1
        captured = capsys.readouterr()
        assert "non-JSON body" in captured.out
        assert "ERROR:" in captured.err
        assert len(operator_alerts) == 1
        assert "Expecting value" in operator_alerts[0]["cause"]

    def test_site2_failed_smoke_test_errors_stderr_and_alerts(
        self, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        mod = _load_tool("pat_smoke_test_4085", "pat_smoke_test.py")
        fake_resp = MagicMock(status_code=401, headers={})
        with (
            patch.object(mod, "classic_pat_session") as mock_ctx,
            patch.object(mod.requests, "get", return_value=fake_resp),
        ):
            mock_ctx.return_value.__enter__.return_value = "fake-pat"
            rc = mod.main()
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1


class TestProveIdleTimeout4088:
    """#4088: tools/prove_idle_timeout.py (2 sites)."""

    def test_site1_failed_proof_half_errors_stderr_and_alerts(
        self, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        mod = _load_tool("prove_idle_timeout_4088", "prove_idle_timeout.py")
        bad_outcome = SimpleNamespace(
            timed_out=True,
            returncode=1,
            total_events=0,
            timeout_kind="wall",
            silent_seconds=1.0,
        )
        with (
            patch.object(mod, "_spawn", return_value=MagicMock()),
            patch.object(mod, "_stream_with_idle_timeout", return_value=bad_outcome),
        ):
            rc = mod.main()
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_site2_cli_entry_unhandled_exception_alerts_and_exits_1(
        self, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        mod = _load_tool("prove_idle_timeout_4088", "prove_idle_timeout.py")
        with patch.object(mod, "main", side_effect=OSError("spawn failed")):
            rc = mod._cli_entry()
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "spawn failed" in operator_alerts[0]["cause"]


class TestRemediateFleetBranchProtection4091:
    """#4091: tools/remediate_fleet_branch_protection.py (6 sites)."""

    def test_site1_repo_get_request_exception_raises_and_alerts(
        self, operator_alerts: list[dict]
    ) -> None:
        mod = _load_tool("remediate_4091", "remediate_fleet_branch_protection.py")
        with (
            patch.object(mod.requests, "get", side_effect=requests.ConnectionError("net down")),
            pytest.raises(RuntimeError, match="net down"),
        ):
            mod.get_default_branch("sample-repo", "pat")
        assert len(operator_alerts) == 1

    def test_site2_repo_get_non_2xx_raises_with_status_and_alerts(
        self, operator_alerts: list[dict]
    ) -> None:
        mod = _load_tool("remediate_4091", "remediate_fleet_branch_protection.py")
        resp = MagicMock(status_code=503, text="service unavailable")
        with (
            patch.object(mod.requests, "get", return_value=resp),
            pytest.raises(RuntimeError, match="503"),
        ):
            mod.get_default_branch("sample-repo", "pat")
        assert len(operator_alerts) == 1

    def test_site3_protection_get_request_exception_raises_and_alerts(
        self, operator_alerts: list[dict]
    ) -> None:
        mod = _load_tool("remediate_4091", "remediate_fleet_branch_protection.py")
        with (
            patch.object(mod.requests, "get", side_effect=requests.Timeout("timed out")),
            pytest.raises(RuntimeError, match="timed out"),
        ):
            mod.get_current_protection("sample-repo", "main", "pat")
        assert len(operator_alerts) == 1

    def test_site4_protection_get_403_raises_while_404_returns_none(
        self, operator_alerts: list[dict]
    ) -> None:
        mod = _load_tool("remediate_4091", "remediate_fleet_branch_protection.py")
        resp_403 = MagicMock(status_code=403, text="forbidden")
        with (
            patch.object(mod.requests, "get", return_value=resp_403),
            pytest.raises(RuntimeError, match="403"),
        ):
            mod.get_current_protection("sample-repo", "main", "pat")
        assert len(operator_alerts) == 1

        resp_404 = MagicMock(status_code=404, text="not protected")
        with patch.object(mod.requests, "get", return_value=resp_404):
            assert mod.get_current_protection("sample-repo", "main", "pat") is None

    def test_site5_put_error_writes_stderr_and_alerts(
        self, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        mod = _load_tool("remediate_4091", "remediate_fleet_branch_protection.py")
        with patch.object(mod.requests, "put", side_effect=requests.ConnectionError("put failed")):
            ok = mod.apply_protection("sample-repo", "main", "pat")
        assert ok is False
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_site6_main_failure_summary_errors_stderr_and_alerts(
        self,
        operator_alerts: list[dict],
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        mod = _load_tool("remediate_4091", "remediate_fleet_branch_protection.py")
        monkeypatch.setattr(mod, "TARGET_REPOS", ("sample-repo",))
        with (
            patch.object(mod, "classic_pat_session") as mock_ctx,
            patch.object(mod, "get_default_branch", return_value="main"),
            patch.object(mod, "get_current_protection", return_value=None),
            patch.object(mod, "apply_protection", return_value=False),
        ):
            mock_ctx.return_value.__enter__.return_value = "fake-pat"
            rc = mod.main(["--apply", "--confirm-yes"])
        assert rc == 2
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1


class TestRepoDriftCheck4094:
    """#4094: tools/repo_drift_check.py (4 sites)."""

    def test_site1_unresolvable_default_branch_raises_and_alerts(
        self, tmp_path: Path, operator_alerts: list[dict]
    ) -> None:
        mod = _load_tool("repo_drift_check_4094", "repo_drift_check.py")
        with (
            patch.object(mod, "_run_git", return_value=(128, "", "not a repo")),
            pytest.raises(RuntimeError, match="could not resolve default branch"),
        ):
            mod.detect_default_branch(tmp_path)
        assert len(operator_alerts) == 1

    def test_site2_empty_rev_list_output_raises_and_alerts(
        self, tmp_path: Path, operator_alerts: list[dict], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        mod = _load_tool("repo_drift_check_4094", "repo_drift_check.py")
        fake_root = tmp_path / "Projects"
        (fake_root / "alpha" / ".git").mkdir(parents=True)
        monkeypatch.setattr(mod, "PROJECTS_ROOT", fake_root)
        responses = {
            ("symbolic-ref", "--short", "refs/remotes/origin/HEAD"): (0, "origin/main", ""),
            ("fetch", "origin", "--quiet"): (0, "", ""),
            ("rev-list", "--count", "main..origin/main"): (0, "", ""),
            ("rev-list", "--count", "origin/main..main"): (0, "0", ""),
        }
        monkeypatch.setattr(mod, "_run_git", lambda args, _cwd: responses[tuple(args)])
        with pytest.raises(ValueError, match="empty output"):
            mod.check_repo_drift("alpha")
        assert len(operator_alerts) == 1

    def test_site3_missing_handoff_alerts_and_exits_1(
        self, tmp_path: Path, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        mod = _load_tool("repo_drift_check_4094", "repo_drift_check.py")
        rc = mod.main(["--handoff", str(tmp_path / "missing.md")])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_site4_uncheckable_repos_prefix_error_and_alert(
        self,
        tmp_path: Path,
        operator_alerts: list[dict],
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        mod = _load_tool("repo_drift_check_4094", "repo_drift_check.py")
        fake_root = tmp_path / "Projects"
        (fake_root / "alpha").mkdir(parents=True)
        monkeypatch.setattr(mod, "PROJECTS_ROOT", fake_root)
        handoff = tmp_path / "handoff.md"
        handoff.write_text("Worked in Projects/alpha today.\n", encoding="utf-8")
        rc = mod.main(["--handoff", str(handoff)])
        assert rc == 3
        err = capsys.readouterr().err
        assert "ERROR:" in err
        assert "alpha" in err
        assert len(operator_alerts) == 1


class TestRequireStatusCheck4095:
    """#4095: tools/require_status_check.py (3 sites)."""

    def test_site1_github_api_error_on_read_errors_stderr_and_alerts(
        self, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        mod = _load_tool("require_status_check_4095", "require_status_check.py")
        cfg = mod.parse_args(["--repo", "sample-repo", "--context", "pytest"])
        with patch.object(mod, "read_protection", side_effect=requests.ConnectionError("down")):
            rc = mod.run("fake-pat", cfg)
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) >= 1

    def test_site2_refusal_errors_stderr_and_alerts(
        self, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        mod = _load_tool("require_status_check_4095", "require_status_check.py")
        cfg = mod.parse_args(["--repo", "sample-repo", "--context", "pytest", "--apply"])
        with patch.object(mod, "read_protection", return_value=None):
            rc = mod.run("fake-pat", cfg)
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_site3_add_context_api_error_errors_stderr_and_alerts(
        self, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        mod = _load_tool("require_status_check_4095", "require_status_check.py")
        cfg = mod.parse_args(["--repo", "sample-repo", "--context", "pytest", "--apply"])
        with (
            patch.object(
                mod, "read_protection", return_value={"required_status_checks": {"contexts": []}}
            ),
            patch.object(mod, "add_context", side_effect=requests.HTTPError("422")),
        ):
            rc = mod.run("fake-pat", cfg)
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) >= 1


class TestRunJanitorWorkflow4099:
    """#4099: tools/run_janitor_workflow.py (4 sites)."""

    def test_site1_build_initial_state_checks_git_returncode(
        self, operator_alerts: list[dict]
    ) -> None:
        from tools import run_janitor_workflow as mod

        args = mod.parse_args(["--reporter", "local"])
        with (
            patch.object(
                mod.subprocess,
                "run",
                return_value=MagicMock(returncode=128, stdout="", stderr="fatal: not a git repo"),
            ),
            pytest.raises(RuntimeError, match="rev-parse"),
        ):
            mod.build_initial_state(args)
        assert len(operator_alerts) == 1

    def test_site2_not_a_git_repo_writes_error_and_alerts_even_under_silent(
        self, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        from tools import run_janitor_workflow as mod

        with patch.object(
            mod.subprocess,
            "run",
            return_value=MagicMock(returncode=128, stdout="", stderr="fatal: not a repo"),
        ):
            rc = mod.main(["--silent"])
        assert rc == mod.EXIT_NOT_A_GIT_REPO == 3  # #3234: 2 is a crash
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_site3_missing_exit_code_in_final_state_raises_and_alerts(
        self, operator_alerts: list[dict]
    ) -> None:
        from tools import run_janitor_workflow as mod

        mock_graph = MagicMock()
        mock_graph.invoke.return_value = {"all_findings": []}
        with (
            patch.object(
                mod.subprocess,
                "run",
                return_value=MagicMock(returncode=0, stdout="/repo\n", stderr=""),
            ),
            patch.object(mod, "build_janitor_graph", return_value=mock_graph),
            pytest.raises(KeyError, match="exit_code"),
        ):
            mod.main(["--silent", "--reporter", "local"])
        assert len(operator_alerts) == 1

    def test_site4_graph_exception_writes_error_with_type_and_alerts_even_when_silent(
        self, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        from tools import run_janitor_workflow as mod

        with (
            patch.object(
                mod.subprocess,
                "run",
                return_value=MagicMock(returncode=0, stdout="/repo\n", stderr=""),
            ),
            patch.object(mod, "build_janitor_graph", side_effect=RuntimeError("boom")),
        ):
            rc = mod.main(["--silent", "--reporter", "local"])
        assert rc == 2
        err = capsys.readouterr().err
        assert "ERROR:" in err
        assert "RuntimeError" in err
        assert len(operator_alerts) == 1


class TestRunScoutWorkflow4101:
    """#4101: tools/run_scout_workflow.py (7 sites)."""

    def test_site1_internal_file_load_failure_stderr_and_alert(
        self, tmp_path: Path, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        from tools import run_scout_workflow as mod

        rc = mod.main(
            ["--topic", "async", "--internal", str(tmp_path / "nope.py"), "--yes", "--offline"]
        )
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_site2_confirmation_node_error_stderr_and_alert(
        self, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        from tools import run_scout_workflow as mod

        with patch.object(mod, "confirmation_node", return_value={"errors": ["denied"]}):
            rc = mod.main(["--topic", "async", "--yes", "--offline"])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_site3_explorer_node_errors_stop_and_alert(
        self, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        from tools import run_scout_workflow as mod

        with (
            patch.object(mod, "confirmation_node", return_value={}),
            patch.object(
                mod, "explorer_node", return_value={"found_repos": [], "errors": ["rate limit"]}
            ),
        ):
            rc = mod.main(["--topic", "async", "--yes", "--offline"])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_site4_explorer_search_failure_fails_while_clean_empty_exits_0(
        self, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        from tools import run_scout_workflow as mod

        with (
            patch.object(mod, "confirmation_node", return_value={}),
            patch.object(
                mod,
                "explorer_node",
                return_value={"found_repos": [], "search_failed": True},
            ),
        ):
            rc = mod.main(["--topic", "async", "--yes", "--offline"])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

        with (
            patch.object(mod, "confirmation_node", return_value={}),
            patch.object(mod, "explorer_node", return_value={"found_repos": []}),
        ):
            assert mod.main(["--topic", "async", "--yes", "--offline"]) == 0

    def test_site5_extractor_errors_stop_and_alert(
        self, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        from tools import run_scout_workflow as mod

        repo = {"name": "a/b", "stars": 200}
        with (
            patch.object(mod, "confirmation_node", return_value={}),
            patch.object(mod, "explorer_node", return_value={"found_repos": [repo]}),
            patch.object(mod, "extractor_node", return_value={"errors": ["extract boom"]}),
        ):
            rc = mod.main(["--topic", "async", "--yes", "--offline"])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_site6_gap_analysis_errors_stop_and_alert(
        self, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        from tools import run_scout_workflow as mod

        repo = {"name": "a/b", "stars": 200}
        with (
            patch.object(mod, "confirmation_node", return_value={}),
            patch.object(mod, "explorer_node", return_value={"found_repos": [repo]}),
            patch.object(mod, "extractor_node", return_value={"found_repos": [repo]}),
            patch.object(mod, "gap_analyst_node", return_value={"errors": ["llm error"]}),
        ):
            rc = mod.main(["--topic", "async", "--yes", "--offline"])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_site7_scribe_errors_stop_without_writing_and_alert(
        self, tmp_path: Path, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        from tools import run_scout_workflow as mod

        repo = {"name": "a/b", "stars": 200}
        out_dir = tmp_path / "briefs"
        with (
            patch.object(mod, "confirmation_node", return_value={}),
            patch.object(mod, "explorer_node", return_value={"found_repos": [repo]}),
            patch.object(mod, "extractor_node", return_value={"found_repos": [repo]}),
            patch.object(mod, "gap_analyst_node", return_value={"gap_analysis": "ok"}),
            patch.object(mod, "scribe_node", return_value={"errors": ["scribe failed"]}),
        ):
            rc = mod.main(
                ["--topic", "async", "--yes", "--offline", "--output", str(out_dir)]
            )
        assert rc == 1
        assert not out_dir.exists()
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1


class TestVerifyGpgAgentTtl4127:
    """#4127: tools/verify_gpg_agent_ttl.py (4 sites)."""

    def test_site1_die_alerts_and_exits_2(
        self, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        mod = _load_tool("verify_gpg_agent_ttl_4127", "verify_gpg_agent_ttl.py")
        with pytest.raises(SystemExit) as exc:
            mod.die("gpgconf missing")
        assert exc.value.code == 2
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_site2_gpgconf_list_dirs_failure_dies_with_exit_2_and_alerts(
        self, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        mod = _load_tool("verify_gpg_agent_ttl_4127", "verify_gpg_agent_ttl.py")
        err = subprocess.CalledProcessError(1, ["gpgconf"], stderr="agent broken")
        with (
            patch.object(mod.shutil, "which", return_value="/usr/bin/gpgconf"),
            patch.object(mod.subprocess, "run", side_effect=err),
            pytest.raises(SystemExit) as exc,
        ):
            mod.gpg_homedir()
        assert exc.value.code == 2
        assert "agent broken" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_site3_gpgconf_list_options_failure_dies_with_exit_2_and_alerts(
        self, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        mod = _load_tool("verify_gpg_agent_ttl_4127", "verify_gpg_agent_ttl.py")
        err = subprocess.CalledProcessError(1, ["gpgconf"], stderr="options error")
        with (
            patch.object(mod.subprocess, "run", side_effect=err),
            pytest.raises(SystemExit) as exc,
        ):
            mod.query_running_agent()
        assert exc.value.code == 2
        assert "options error" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_site4_non_compliant_ttl_errors_stderr_alerts_and_exits_1(
        self, tmp_path: Path, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        mod = _load_tool("verify_gpg_agent_ttl_4127", "verify_gpg_agent_ttl.py")
        (tmp_path / "gpg-agent.conf").write_text("default-cache-ttl 600\n", encoding="utf-8")
        with (
            patch.object(mod, "gpg_homedir", return_value=tmp_path),
            patch.object(mod, "query_running_agent", return_value={"default-cache-ttl": "600"}),
        ):
            rc = mod.main()
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1


class TestFixBranchProtections4050:
    """#4050: tools/fix_branch_protections.py (6 sites)."""

    def test_site1_get_default_branch_failure_raises_with_stderr_and_alerts(
        self, operator_alerts: list[dict]
    ) -> None:
        mod = _load_tool("fix_branch_protections_4050", "fix_branch_protections.py")
        with (
            patch.object(
                mod.subprocess,
                "run",
                return_value=MagicMock(returncode=1, stdout="", stderr="HTTP 404 Not Found"),
            ),
            pytest.raises(RuntimeError, match="HTTP 404"),
        ):
            mod.get_default_branch("sample-repo")
        assert len(operator_alerts) == 1

    def test_site2_verify_read_failure_errors_stderr_and_alerts(
        self, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        mod = _load_tool("fix_branch_protections_4050", "fix_branch_protections.py")
        with (
            patch.object(mod, "get_default_branch", return_value="main"),
            patch.object(
                mod.subprocess,
                "run",
                return_value=MagicMock(returncode=1, stdout="", stderr="403 forbidden"),
            ),
        ):
            res = mod.verify_branch_protection("sample-repo", "main")
        assert res.success is False
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_site3_verify_invalid_json_errors_stderr_and_alerts(
        self, operator_alerts: list[dict], capsys: pytest.CaptureFixture[str]
    ) -> None:
        mod = _load_tool("fix_branch_protections_4050", "fix_branch_protections.py")
        with (
            patch.object(mod, "get_default_branch", return_value="main"),
            patch.object(
                mod.subprocess,
                "run",
                return_value=MagicMock(returncode=0, stdout="{bad json", stderr=""),
            ),
        ):
            res = mod.verify_branch_protection("sample-repo", "main")
        assert res.success is False
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_site4_protection_put_failure_errors_stderr_and_alerts(
        self,
        tmp_path: Path,
        operator_alerts: list[dict],
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        mod = _load_tool("fix_branch_protections_4050", "fix_branch_protections.py")
        monkeypatch.setattr(mod, "AUDIT_DIR", _saved_audit_dir(tmp_path, ["repo-a"], []))
        fail_res = mod.FixResult(
            repo="martymcenroe/repo-a",
            action="set_branch_protection",
            success=False,
            detail="forbidden",
            http_status=403,
        )
        with (
            patch.object(mod, "classic_pat_session") as mock_ctx,
            patch.object(mod, "get_default_branch", return_value="main"),
            patch.object(mod, "set_branch_protection", return_value=fail_res),
            patch.object(mod, "write_report", return_value=tmp_path / "r.md"),
        ):
            mock_ctx.return_value.__enter__.return_value = "fake-pat"
            rc = mod.main(["--apply"])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_site5_wiki_patch_failure_errors_stderr_and_alerts(
        self,
        tmp_path: Path,
        operator_alerts: list[dict],
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        mod = _load_tool("fix_branch_protections_4050", "fix_branch_protections.py")
        monkeypatch.setattr(mod, "AUDIT_DIR", _saved_audit_dir(tmp_path, [], ["repo-b"]))
        fail_res = mod.FixResult(
            repo="martymcenroe/repo-b",
            action="disable_wiki",
            success=False,
            detail="server error",
            http_status=500,
        )
        with (
            patch.object(mod, "classic_pat_session") as mock_ctx,
            patch.object(mod, "disable_wiki", return_value=fail_res),
            patch.object(mod, "write_report", return_value=tmp_path / "r.md"),
        ):
            mock_ctx.return_value.__enter__.return_value = "fake-pat"
            rc = mod.main(["--apply"])
        assert rc == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1

    def test_site6_mid_batch_request_exception_writes_partial_report_and_alerts(
        self,
        tmp_path: Path,
        operator_alerts: list[dict],
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        mod = _load_tool("fix_branch_protections_4050", "fix_branch_protections.py")
        monkeypatch.setattr(mod, "AUDIT_DIR", _saved_audit_dir(tmp_path, ["repo-a", "repo-b"], []))
        ok_res = mod.FixResult(
            repo="martymcenroe/repo-a",
            action="set_branch_protection",
            success=True,
            detail="ok",
            http_status=200,
        )
        verify_ok = mod.FixResult(
            repo="martymcenroe/repo-a",
            action="verify_branch_protection",
            success=True,
            detail="ok",
            http_status=200,
        )
        with (
            patch.object(mod, "classic_pat_session") as mock_ctx,
            patch.object(mod, "get_default_branch", return_value="main"),
            patch.object(
                mod,
                "set_branch_protection",
                side_effect=[ok_res, requests.ConnectionError("reset by peer")],
            ),
            patch.object(mod, "verify_branch_protection", return_value=verify_ok),
            patch.object(mod, "write_report", return_value=tmp_path / "partial.md") as mock_report,
        ):
            mock_ctx.return_value.__enter__.return_value = "fake-pat"
            rc = mod.main(["--apply"])
        assert rc == 1
        mock_report.assert_called_once()
        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1
        assert "reset by peer" in operator_alerts[0]["cause"]
