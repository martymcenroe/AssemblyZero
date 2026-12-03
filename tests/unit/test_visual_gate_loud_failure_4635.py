"""Loud-failure regression tests for assemblyzero.visual_gate (#4635, #4636)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from assemblyzero.core.alert import AlertDeliveryError
from assemblyzero.core.operator_notify import NotifyConfig
from assemblyzero.visual_gate import bundle as bundle_mod
from assemblyzero.visual_gate import gate as gate_mod
from assemblyzero.visual_gate import server as server_mod
from assemblyzero.visual_gate.config import GateConfig

PNG_1PX = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0"
    b"\x00\x00\x00\x03\x00\x01\x9d\xc0\x0e\xf5\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _config() -> GateConfig:
    return GateConfig(
        issues=(331,),
        renderer_cmd=("python", "tools/fake_render.py"),
        contract="docs/design/contract.md",
        separation_floor=85.0,
        ruled={},
    )


def _seed_approved_round(tmp_path: Path, *, deltas: dict | None = None) -> tuple[Path, Path]:
    repo = tmp_path / "target"
    round_dir = repo / "data" / "visual-gate" / "331" / "round-001"
    round_dir.mkdir(parents=True)
    (round_dir / "render-face.png").write_bytes(PNG_1PX)
    (round_dir / "manifest.json").write_text(
        json.dumps({"values": {"band_inner": {"value": 0.88, "source": "contract"}}}),
        encoding="utf-8",
    )
    (round_dir / "overrides.json").write_text(
        json.dumps(deltas if deltas is not None else {"band_inner": 0.90}),
        encoding="utf-8",
    )
    bundle_mod.write_feedback(round_dir, "approve", "looks right")
    return repo, round_dir


class TestVisualGateLoudFailure4635:
    """Issue #4635: gate.py loud-failure and resume-safety contracts."""

    def test_open_review_page_declined_and_raising_both_emit_error_and_alert(
        self, monkeypatch, capsys
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(gate_mod, "alert_operator", lambda **kw: alerts.append(kw) or kw)
        cfg = _config()

        gate_mod._open_review_page(
            "http://127.0.0.1:4123/", cfg, log=lambda _m: None, opener=lambda _u: False
        )
        assert "ERROR:" in capsys.readouterr().err
        assert len(alerts) == 1
        assert "declined" in alerts[0]["what"]

        alerts.clear()

        def boom(_u: str) -> bool:
            raise RuntimeError("no DISPLAY")

        gate_mod._open_review_page(
            "http://127.0.0.1:4123/", cfg, log=lambda _m: None, opener=boom
        )
        assert "ERROR:" in capsys.readouterr().err
        assert len(alerts) == 1
        assert "no DISPLAY" in alerts[0]["cause"]

    def test_failed_codification_does_not_stamp_approved_and_preserves_feedback_for_resume(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        """Sites :369 and :446: failed codification leaves approved.json absent
        and feedback.json unconsumed, so resume retries codification cleanly."""
        repo, round_dir = _seed_approved_round(tmp_path)
        alerts: list[dict] = []
        monkeypatch.setattr(gate_mod, "alert_operator", lambda **kw: alerts.append(kw) or kw)

        def fail_git(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="git push rejected")

        halted = gate_mod.run_gate(
            repo, 331, _config(), mock=False, runner=fail_git, log=lambda _m: None
        )
        assert halted.status == "halted"
        assert "git push rejected" in halted.error
        assert "ERROR:" in capsys.readouterr().err
        assert alerts
        root = bundle_mod.gate_root(repo, 331)
        assert not (root / "approved" / "approved.json").exists(), (
            "failed codification must never write approved.json"
        )
        assert (round_dir / "feedback.json").is_file(), (
            "failed codification must leave feedback.json unconsumed for resume"
        )
        assert not (round_dir / "feedback-consumed.json").exists()

        # Resume with working git/gh: re-dispatches preserved feedback, succeeds, stamps & consumes.
        def ok_runner(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 0, stdout="https://example/pr/1\n", stderr="")

        resumed = gate_mod.run_gate(
            repo, 331, _config(), mock=False, runner=ok_runner, log=lambda _m: None
        )
        assert resumed.status == "approved"
        assert (root / "approved" / "approved.json").is_file()
        assert (round_dir / "feedback-consumed.json").is_file()
        assert not (round_dir / "feedback.json").exists()

    def test_modify_model_pass_crash_emits_error_and_alerts_while_preserving_feedback(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        """Sites :485/:486: Modify crash logs ERROR + alerts operator and halts resumably."""
        repo = tmp_path / "target"
        round_dir = repo / "data" / "visual-gate" / "331" / "round-001"
        round_dir.mkdir(parents=True)
        (round_dir / "render-face.png").write_bytes(PNG_1PX)
        (round_dir / "manifest.json").write_text(
            json.dumps({"values": {"band_inner": {"value": 0.88, "source": "contract"}}}),
            encoding="utf-8",
        )
        (round_dir / "overrides.json").write_text("{}", encoding="utf-8")
        bundle_mod.write_feedback(round_dir, "modify", "make the band thinner")

        alerts: list[dict] = []
        monkeypatch.setattr(gate_mod, "alert_operator", lambda **kw: alerts.append(kw) or kw)

        def broken_transport(*_):
            raise RuntimeError("provider unreachable")

        outcome = gate_mod.run_gate(
            repo, 331, _config(), mock=True, transport=broken_transport, log=lambda _m: None
        )
        assert outcome.status == "halted"
        assert "ERROR:" in capsys.readouterr().err
        assert len(alerts) == 1
        assert "RuntimeError: provider unreachable" in alerts[0]["cause"]
        assert (round_dir / "feedback.json").is_file()
        assert not (round_dir / "feedback-consumed.json").exists()


class TestVisualGateServerLoudFailure4636:
    """Issue #4636: server.py HTTP error logging, escalation failures, and pending_url."""

    def test_http_handler_keeps_access_log_quiet_but_emits_log_error(
        self, capsys
    ) -> None:
        handler = object.__new__(server_mod._Handler)
        handler.log_message("GET %s %d", "/", 200)
        assert capsys.readouterr().err == ""

        handler.log_error("request %s failed (%d)", "/feedback", 500)
        err = capsys.readouterr().err
        assert "ERROR:" in err
        assert "/feedback" in err
        assert "500" in err

    def test_toast_failure_logs_error_and_escalates_via_alert_operator(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        round_dir = tmp_path / "round-001"
        round_dir.mkdir()
        bundle_mod.write_pending(round_dir, "http://127.0.0.1:9999/")
        cfg = NotifyConfig(
            toast_backoff_seconds=(60.0,),
            email_after_seconds=3600.0,
            email_from="gate@example.com",
            email_to="op@example.com",
        )
        alerts: list[dict] = []
        monkeypatch.setattr(server_mod, "alert_operator", lambda **kw: alerts.append(kw) or kw)

        # String-returning failure seam
        server_mod._escalate(
            "toast", round_dir, cfg, {"repo": "demo", "issue": 12},
            elapsed=60.0, log=lambda _m: None,
            toaster=lambda *_a: "toast failed: no shell",
            emailer=lambda **_k: None,
        )
        assert "ERROR:" in capsys.readouterr().err
        assert len(alerts) == 1

        # Raising AlertDeliveryError (real show_toast contract)
        alerts.clear()

        def raising_toast(*_a):
            raise AlertDeliveryError("powershell missing")

        server_mod._escalate(
            "toast", round_dir, cfg, {"repo": "demo", "issue": 12},
            elapsed=60.0, log=lambda _m: None,
            toaster=raising_toast,
            emailer=lambda **_k: None,
        )
        assert "ERROR:" in capsys.readouterr().err
        assert len(alerts) == 1
        assert "powershell missing" in alerts[0]["cause"]

    def test_backstop_email_failure_raises_alert_delivery_error_without_sentinel(
        self, tmp_path: Path, capsys
    ) -> None:
        round_dir = tmp_path / "round-001"
        round_dir.mkdir()
        bundle_mod.write_pending(round_dir, "http://127.0.0.1:9999/")
        cfg = NotifyConfig(
            toast_backoff_seconds=(60.0,),
            email_after_seconds=120.0,
            email_from="gate@example.com",
            email_to="op@example.com",
        )

        # String-returning failure seam
        with pytest.raises(AlertDeliveryError, match="SES rejected"):
            server_mod._escalate(
                "email", round_dir, cfg, {"repo": "demo", "issue": 12},
                elapsed=120.0, log=lambda _m: None,
                toaster=lambda *_a: None,
                emailer=lambda **_k: "SES rejected",
            )
        assert "ERROR:" in capsys.readouterr().err
        assert not (round_dir / server_mod.EMAIL_SENT_NAME).exists()

        # Raising AlertDeliveryError (real send_email contract)
        def raising_email(**_k):
            raise AlertDeliveryError("SES credentials expired")

        with pytest.raises(AlertDeliveryError, match="SES credentials expired"):
            server_mod._escalate(
                "email", round_dir, cfg, {"repo": "demo", "issue": 12},
                elapsed=120.0, log=lambda _m: None,
                toaster=lambda *_a: None,
                emailer=raising_email,
            )
        assert "ERROR:" in capsys.readouterr().err
        assert not (round_dir / server_mod.EMAIL_SENT_NAME).exists()

    def test_pending_url_absent_is_quiet_but_corrupt_sentinel_emits_error(
        self, tmp_path: Path, capsys, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(
            server_mod, "alert_operator", lambda **kw: alerts.append(kw)
        )
        round_dir = tmp_path / "round-001"
        round_dir.mkdir()
        assert server_mod.pending_url(round_dir) == ""
        assert capsys.readouterr().err == ""
        assert not alerts

        sentinel = round_dir / "feedback-pending.json"
        sentinel.write_text("{corrupt", encoding="utf-8")
        assert server_mod.pending_url(round_dir) == ""
        err = capsys.readouterr().err
        assert "ERROR:" in err
        assert "feedback-pending.json" in err
        assert len(alerts) == 1
        assert "feedback-pending.json" in alerts[0]["what"]
