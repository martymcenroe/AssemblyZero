"""Regression tests for #4254, #4261, #4295, #4290, and #4291.

- #4254: validate_completeness._resolve_stdlib_class never imports model-named
  stdlib modules (e.g. antigravity), reports non-allow-listed stdlib bases as
  unresolvable loudly under ADR 0236, and resolves allow-listed stdlib bases
  such as collections.abc.Mapping.
- #4261: orchestrator stages.run_lld_stage reads the LLD verdict from the
  requirements state's actual key ('lld_status'), pins that key against
  RequirementsWorkflowState, and raises when missing.
- #4295: testing/checkpoints.py::record_measurement reports a non-directory
  worktree_path loudly with an ERROR line on stderr and raises CheckpointError,
  matching git-failure outcomes.
- #4290: halt_node.classify_error classifies missing-agy preflight failures as
  transport_missing and other preflight transport failures as transport_error
  (never quota_exhausted), keeps genuine 429/quota halts as quota_exhausted,
  and recovery_plan gives accurate non-quota advice naming agy's locations.
- #4291: recovery_plan never recommends claude: / --reviewer claude /
  --drafter claude for any error type, while keeping wait-and-retry advice for
  capacity_exhausted and quota_exhausted.
"""

from __future__ import annotations

import importlib
import subprocess
import sys
import webbrowser
from unittest.mock import MagicMock, patch

import pytest

from assemblyzero.core.halt_node import classify_error
from assemblyzero.core.preflight import check_gemini_transport
from assemblyzero.core.recovery_plan import generate_recovery_plan
from assemblyzero.workflows.orchestrator import config as orch_config
from assemblyzero.workflows.orchestrator import stages
from assemblyzero.workflows.orchestrator.state import create_initial_state
from assemblyzero.workflows.requirements.state import RequirementsWorkflowState
from assemblyzero.workflows.testing import checkpoints

vc = importlib.import_module(
    "assemblyzero.workflows.implementation_spec.nodes.validate_completeness"
)


# ---------------------------------------------------------------------------
# #4254: _resolve_stdlib_class never executes imports on model-supplied names
# ---------------------------------------------------------------------------


class TestResolveStdlibNoImport4254:
    def test_t1_antigravity_base_is_never_imported_and_reported_unresolvable(
        self, monkeypatch, capsys,
    ):
        # Ensure antigravity is not loaded before checking
        monkeypatch.delitem(sys.modules, "antigravity", raising=False)
        opened: list[str] = []
        monkeypatch.setattr(webbrowser, "open", lambda url, *a, **k: opened.append(url))

        resolved = vc._resolve_stdlib_class("antigravity.Something")
        assert isinstance(resolved, vc._BaseResolutionFailure)
        assert "antigravity" not in sys.modules
        assert opened == []

        spec = (
            "```python\n"
            "import antigravity\n\n"
            "class Exploit(antigravity.Something):\n"
            "    x = 1\n"
            "```\n"
        )
        check = vc.check_api_symbols_exist(spec, ["unrelated"], "")
        assert "antigravity" not in sys.modules
        assert opened == []
        assert "antigravity.Something" in check["details"]
        assert "ERROR [N3]" in capsys.readouterr().err

    def test_t2_allowlisted_stdlib_base_resolves_members(self, capsys):
        resolved = vc._resolve_stdlib_class("collections.abc.Mapping")
        assert isinstance(resolved, type)
        assert {"keys", "items", "values", "get"} <= set(dir(resolved))

        spec = (
            "```python\n"
            "import collections.abc\n\n"
            "class ReadOnlyMap(collections.abc.Mapping):\n"
            "    def has_key_x(self):\n"
            "        return self.get('x')\n"
            "```\n"
        )
        check = vc.check_api_symbols_exist(spec, ["unrelated"], "")
        assert check["passed"], check["details"]
        assert "ERROR" not in capsys.readouterr().err


# ---------------------------------------------------------------------------
# #4261: orchestrator reads LLD verdict from RequirementsWorkflowState's key
# ---------------------------------------------------------------------------


class TestOrchestratorLLDVerdictKey4261:
    def test_r2_key_is_pinned_to_requirements_workflow_state(self):
        assert stages.LLD_VERDICT_STATE_KEY in RequirementsWorkflowState.__annotations__
        assert stages.LLD_VERDICT_STATE_KEY == "lld_status"

    def test_t1_approved_requirements_result_passes_even_with_lld_gate_enabled(
        self, tmp_path,
    ):
        lld = tmp_path / "docs" / "lld" / "active" / "LLD-042.md"
        lld.parent.mkdir(parents=True)
        lld.write_text("# LLD\n", encoding="utf-8")

        cfg = orch_config.get_default_config()
        cfg["gates"]["lld"] = True
        cfg["skip_existing_lld"] = False
        state = create_initial_state(42, cfg, target_repo=str(tmp_path))

        fake_graph = MagicMock()
        fake_graph.compile.return_value = MagicMock()
        with (
            patch.object(stages, "detect_existing_artifacts", return_value={}),
            patch(
                "assemblyzero.workflows.requirements.graph.create_requirements_graph",
                return_value=fake_graph,
            ),
            patch(
                "assemblyzero.workflows.requirements.step_budget.invoke_with_budget",
                return_value={
                    "final_lld_path": str(lld),
                    "lld_status": "APPROVED",
                    "error_message": "",
                },
            ),
            patch.object(stages, "settle_stage") as mock_settle,
        ):
            out = stages.run_lld_stage(state)

        assert out["stage_results"]["lld"]["status"] == "passed"
        mock_settle.assert_called_once()

    def test_t2_missing_verdict_raises_naming_key(self, tmp_path, operator_alerts, capsys):
        lld = tmp_path / "docs" / "lld" / "active" / "LLD-042.md"
        lld.parent.mkdir(parents=True)
        lld.write_text("# LLD\n", encoding="utf-8")

        cfg = orch_config.get_default_config()
        cfg["gates"]["lld"] = True
        cfg["skip_existing_lld"] = False
        state = create_initial_state(42, cfg, target_repo=str(tmp_path))

        fake_graph = MagicMock()
        fake_graph.compile.return_value = MagicMock()
        with (
            patch.object(stages, "detect_existing_artifacts", return_value={}),
            patch(
                "assemblyzero.workflows.requirements.graph.create_requirements_graph",
                return_value=fake_graph,
            ),
            patch(
                "assemblyzero.workflows.requirements.step_budget.invoke_with_budget",
                return_value={"final_lld_path": str(lld), "error_message": ""},
            ),
            pytest.raises(stages.MissingLLDVerdictError, match="lld_status"),
        ):
            stages.run_lld_stage(state)

        assert "ERROR:" in capsys.readouterr().err
        assert len(operator_alerts) == 1


# ---------------------------------------------------------------------------
# #4295: record_measurement reports non-directory worktree_path loudly
# ---------------------------------------------------------------------------


class TestRecordMeasurementNotADirectory4295:
    def test_t1_missing_dir_writes_error_naming_path_and_measurement(
        self, tmp_path, capsys,
    ):
        missing = tmp_path / "missing"
        with pytest.raises(checkpoints.CheckpointError) as exc_info:
            checkpoints.record_measurement(missing, 1, 1, 100.0)
        err = capsys.readouterr().err
        assert "ERROR [N5]" in err
        assert "missing" in err
        assert "passed=1 total=1 coverage=100.0" in err
        assert "missing" in str(exc_info.value)

    def test_t2_missing_dir_matches_git_failure_outcome(self, tmp_path, capsys):
        # Case 1: missing directory
        with pytest.raises(checkpoints.CheckpointError) as missing_exc:
            checkpoints.record_measurement(tmp_path / "missing", 3, 5, 60.0)
        missing_err = capsys.readouterr().err

        # Case 2: git failure on an existing directory
        existing = tmp_path / "existing"
        existing.mkdir()
        failed_git = subprocess.CompletedProcess(
            args=["git"], returncode=128, stdout="", stderr="fatal: not a git repo",
        )
        with (
            patch.object(checkpoints, "_run", return_value=failed_git),
            pytest.raises(checkpoints.CheckpointError) as git_exc,
        ):
            checkpoints.record_measurement(existing, 3, 5, 60.0)
        git_err = capsys.readouterr().err

        assert type(missing_exc.value) is type(git_exc.value)
        assert "ERROR [N5]" in missing_err
        assert "ERROR [N5]" in git_err


# ---------------------------------------------------------------------------
# #4290: missing agy and transport preflight classification & advice
# ---------------------------------------------------------------------------


class TestPreflightTransportClassification4290:
    def test_t1_missing_agy_is_transport_missing_not_quota(self):
        msg = (
            "[PREFLIGHT] Gemini unavailable: transport: the agy CLI was not found "
            "(on Windows, inside WSL: `which agy` or ~/.local/bin/agy; "
            "elsewhere, PATH). agy.exe is never used (#3623)"
        )
        error_type = classify_error(msg)
        assert error_type == "transport_missing"
        assert error_type != "quota_exhausted"

    def test_t2_transport_missing_plan_names_agy_locations_and_no_quota(self):
        plan = generate_recovery_plan(
            issue_number=42,
            workflow="requirements",
            stage="N0_load_input",
            error_type="transport_missing",
            error_message="transport: the agy CLI was not found",
            state={},
        )
        assert plan.is_transient is False
        rec = plan.recommendation
        assert "~/.local/bin/agy" in rec
        assert "PATH" in rec
        assert "WSL" in rec
        assert "waiting" in rec.lower()
        assert "quota" not in rec.lower()

    @pytest.mark.parametrize(
        "msg",
        [
            "[PREFLIGHT] Gemini unavailable: transport: the probe call through agy failed: 429 Too Many Requests",
            "[PREFLIGHT] Gemini unavailable: transport: the probe call through agy failed: quota exhausted",
            "[PREFLIGHT] Gemini unavailable: All credentials exhausted",
        ],
    )
    def test_t3_real_quota_preflight_remains_quota_exhausted(self, msg):
        assert classify_error(msg) == "quota_exhausted"

    def test_t4_other_check_gemini_transport_failures_are_transport_not_quota(self):
        # 1. Refused model (ValueError from GeminiClient)
        with patch(
            "assemblyzero.core.gemini_client.GeminiClient",
            side_effect=ValueError("model forbidden"),
        ):
            r1 = check_gemini_transport(client=None, model="bad-model")
        assert classify_error(f"[PREFLIGHT] Gemini unavailable: {r1.warnings[0]}") == "transport_error"

        # 2. Probe call raises transport error
        client_raises = MagicMock()
        client_raises._find_agy_cli.return_value = "/usr/local/bin/agy"
        client_raises.invoke.side_effect = TimeoutError("probe timed out")
        r2 = check_gemini_transport(client=client_raises)
        assert classify_error(f"[PREFLIGHT] Gemini unavailable: {r2.warnings[0]}") == "transport_error"

        # 3. Probe call returns empty/failed response (e.g. logged out)
        client_empty = MagicMock()
        client_empty._find_agy_cli.return_value = "/usr/local/bin/agy"
        client_empty.invoke.return_value = MagicMock(success=False, response="", error_message="not signed in")
        r3 = check_gemini_transport(client=client_empty)
        assert classify_error(f"[PREFLIGHT] Gemini unavailable: {r3.warnings[0]}") == "transport_error"


# ---------------------------------------------------------------------------
# #4291: recovery_plan never recommends seating Claude
# ---------------------------------------------------------------------------


ALL_RECOVERY_ERROR_TYPES = (
    "capacity_exhausted",
    "quota_exhausted",
    "transport_missing",
    "transport_error",
    "stagnation",
    "budget",
    "auth",
    "requirements_unverified",
    "edit_script_rejected",
    "requirements_conflict",
    "iterations_exhausted",
    "completeness_recurrence_under_pinning",
    "framework_unresolved",
    "preflight",
    "unknown",
)


class TestRecoveryPlanNoClaudeSeats4291:
    @pytest.mark.parametrize("error_type", ALL_RECOVERY_ERROR_TYPES)
    def test_t1_no_error_type_recommends_a_claude_seat(self, error_type):
        plan = generate_recovery_plan(
            issue_number=42,
            workflow="requirements",
            stage="N3_review",
            error_type=error_type,
            error_message="sample halt reason",
            state={},
        )
        lowered = plan.recommendation.lower()
        assert "claude:" not in lowered
        assert "--reviewer claude" not in lowered
        assert "--drafter claude" not in lowered

    def test_t2_capacity_and_quota_keep_wait_and_retry_advice(self):
        cap = generate_recovery_plan(
            issue_number=42,
            workflow="requirements",
            stage="N3_review",
            error_type="capacity_exhausted",
            error_message="503 overloaded",
            state={},
        )
        quota = generate_recovery_plan(
            issue_number=42,
            workflow="requirements",
            stage="N3_review",
            error_type="quota_exhausted",
            error_message="429 quota",
            state={},
        )
        assert "wait" in cap.recommendation.lower() and "retry" in cap.recommendation.lower()
        assert "wait" in quota.recommendation.lower() and "retry" in quota.recommendation.lower()
