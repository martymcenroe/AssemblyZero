"""Regression tests for Standard 0034 loud-failure compliance in checkpoint & death workflows.

Covers:
- #4578: assemblyzero/workflows/checkpoint.py (2 sites)
- #4579: assemblyzero/workflows/death/age_meter.py (1 site)
- #4580: assemblyzero/workflows/death/drift_scorer.py (4 sites)
- #4581: assemblyzero/workflows/death/hourglass.py (12 sites)
- #4582: assemblyzero/workflows/death/reconciler.py (6 sites)
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from assemblyzero.workflows import checkpoint as checkpoint_mod
from assemblyzero.workflows.death import age_meter as age_meter_mod
from assemblyzero.workflows.death import drift_scorer as drift_mod
from assemblyzero.workflows.death import hourglass as hourglass_mod
from assemblyzero.workflows.death import reconciler as reconciler_mod
from assemblyzero.workflows.death.models import DriftReport, HourglassState


def _base_state(codebase_root: str = "/tmp/test", **overrides) -> HourglassState:
    state: HourglassState = {
        "trigger": "summon",
        "mode": "report",
        "codebase_root": codebase_root,
        "age_meter": {
            "current_score": 25,
            "threshold": 50,
            "last_death_visit": None,
            "last_computed": "2026-02-17T12:30:00+00:00",
            "weighted_issues": [],
            "age_number": 3,
        },
        "drift_report": None,
        "reconciliation_report": None,
        "step": "init",
        "errors": [],
        "halt_reason": None,
        "confirmed": True,
    }
    state.update(overrides)
    return state


def _sample_drift_report() -> DriftReport:
    return {
        "findings": [
            {
                "id": "DRIFT-001",
                "severity": "major",
                "doc_file": "README.md",
                "doc_claim": "old claim",
                "code_reality": "new reality",
                "category": "count_mismatch",
                "confidence": 0.95,
                "evidence": "test",
            }
        ],
        "total_score": 5.0,
        "critical_count": 0,
        "major_count": 1,
        "minor_count": 0,
        "scanned_docs": ["README.md"],
        "scanned_code_paths": ["/tmp/test"],
        "timestamp": "2026-02-17T12:45:00+00:00",
    }


class TestCheckpointLoudFailure4578:
    """Issue #4578: assemblyzero/workflows/checkpoint.py."""

    def test_32_missing_git_binary_logs_error_and_raises(self, capsys) -> None:
        with (
            patch(
                "assemblyzero.workflows.checkpoint.run_command",
                side_effect=FileNotFoundError("git not found"),
            ),
            pytest.raises(FileNotFoundError),
        ):
            checkpoint_mod.get_repo_root()
        assert "ERROR:" in capsys.readouterr().err

    def test_31_nonzero_rev_parse_still_returns_none(self) -> None:
        proc = subprocess.CompletedProcess(["git"], 128, stdout="", stderr="not a git repo")
        with patch("assemblyzero.workflows.checkpoint.run_command", return_value=proc):
            assert checkpoint_mod.get_repo_root() is None

    def test_77_unresolvable_db_path_alerts_and_exits_1(
        self, monkeypatch, capsys
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.delenv("ASSEMBLYZERO_WORKFLOW_DB", raising=False)
        monkeypatch.setattr(checkpoint_mod, "get_repo_root", lambda: None)
        monkeypatch.setattr(checkpoint_mod, "alert_operator", lambda **kw: alerts.append(kw))

        with pytest.raises(SystemExit) as exc_info:
            checkpoint_mod.get_checkpoint_db_path()

        assert exc_info.value.code == 1
        assert "ERROR:" in capsys.readouterr().err
        assert len(alerts) == 1


class TestAgeMeterLoudFailure4579:
    """Issue #4579: assemblyzero/workflows/death/age_meter.py."""

    def test_166_corrupt_state_file_alerts_and_raises(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(age_meter_mod, "alert_operator", lambda **kw: alerts.append(kw))

        missing = tmp_path / "missing.json"
        assert age_meter_mod.load_age_meter_state(str(missing)) is None

        corrupt = tmp_path / "age_meter.json"
        corrupt.write_text("{not json", encoding="utf-8")
        with pytest.raises(json.JSONDecodeError):
            age_meter_mod.load_age_meter_state(str(corrupt))
        assert "ERROR:" in capsys.readouterr().err
        assert len(alerts) == 1


class TestDriftScorerLoudFailure4580:
    """Issue #4580: assemblyzero/workflows/death/drift_scorer.py."""

    def test_67_missing_readme_raises_file_not_found(self, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError, match="README"):
            drift_mod.scan_readme_claims(str(tmp_path / "README.md"), str(tmp_path))

    def test_123_missing_inventory_raises_file_not_found(self, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError, match="Inventory"):
            drift_mod.scan_inventory_accuracy(str(tmp_path / "INVENTORY.md"), str(tmp_path))

    def test_165_missing_docs_dir_raises_file_not_found(self, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError, match="Docs directory"):
            drift_mod.scan_architecture_docs(str(tmp_path / "docs"), str(tmp_path))

    def test_249_docs_to_scan_scans_requested_doc_and_raises_when_missing(
        self, tmp_path: Path
    ) -> None:
        with pytest.raises(FileNotFoundError, match="missing.md"):
            drift_mod.build_drift_report(str(tmp_path), docs_to_scan=["missing.md"])

        extra = tmp_path / "EXTRA.md"
        extra.write_text("This repo has 99 agents.\n", encoding="utf-8")
        report = drift_mod.build_drift_report(str(tmp_path), docs_to_scan=["EXTRA.md"])
        assert "EXTRA.md" in report["scanned_docs"]
        assert any(f["doc_file"] == "EXTRA.md" for f in report["findings"])


class TestHourglassLoudFailure4581:
    """Issue #4581: assemblyzero/workflows/death/hourglass.py."""

    def test_77_and_239_walk_field_failure_routes_graph_to_halt(
        self, monkeypatch, capsys
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(hourglass_mod, "alert_operator", lambda **kw: alerts.append(kw))
        monkeypatch.setattr(hourglass_mod, "load_age_meter_state", lambda: None)
        monkeypatch.setattr(
            hourglass_mod,
            "build_drift_report",
            lambda _root: (_ for _ in ()).throw(RuntimeError("drift boom")),
        )

        compiled = hourglass_mod.create_hourglass_graph().compile()
        out = compiled.invoke(_base_state())
        assert out["step"] == "halt"
        assert "drift boom" in (out.get("halt_reason") or "")
        assert out.get("drift_report") is None
        assert "ERROR:" in capsys.readouterr().err
        assert any("_node_halt" in a["where"] for a in alerts)

    def test_101_and_119_harvest_missing_report_or_error_routes_to_halt(
        self, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(hourglass_mod, "alert_operator", lambda **kw: alerts.append(kw))

        out_missing = hourglass_mod._node_harvest(_base_state(drift_report=None))
        assert out_missing["step"] == "halt"
        assert out_missing.get("halt_reason")
        assert hourglass_mod._route_after_harvest(
            _base_state(halt_reason=out_missing["halt_reason"])
        ) == "HALT"

        monkeypatch.setattr(
            hourglass_mod,
            "walk_the_field",
            lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("harvest boom")),
        )
        out_err = hourglass_mod._node_harvest(_base_state(drift_report=_sample_drift_report()))
        assert out_err["step"] == "halt"
        assert "harvest boom" in out_err["halt_reason"]
        assert len(alerts) == 2

    def test_147_and_165_archive_and_chronicle_failures_halt(self, monkeypatch) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(hourglass_mod, "alert_operator", lambda **kw: alerts.append(kw))
        report = reconciler_mod.build_reconciliation_report(
            trigger="summon",
            trigger_details="test",
            drift_report=_sample_drift_report(),
            actions=[
                {
                    "target_file": "README.md",
                    "action_type": "update_count",
                    "description": "update",
                    "old_content": "old",
                    "new_content": "new",
                    "drift_finding_id": "DRIFT-001",
                }
            ],
            mode="reaper",
            age_number=1,
        )
        state = _base_state(mode="reaper", reconciliation_report=report)

        monkeypatch.setattr(
            hourglass_mod,
            "archive_old_age",
            lambda *_a, **_k: (_ for _ in ()).throw(OSError("archive boom")),
        )
        out_arch = hourglass_mod._node_archive(state)
        assert out_arch["step"] == "halt"
        assert "archive boom" in out_arch["halt_reason"]

        monkeypatch.setattr(
            hourglass_mod,
            "chronicle",
            lambda *_a, **_k: (_ for _ in ()).throw(OSError("chronicle boom")),
        )
        out_chr = hourglass_mod._node_chronicle(state)
        assert out_chr["step"] == "halt"
        assert "chronicle boom" in out_chr["halt_reason"]
        assert len(alerts) == 2

    def test_186_and_212_rest_save_and_history_failures_halt(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(hourglass_mod, "alert_operator", lambda **kw: alerts.append(kw))

        monkeypatch.setattr(
            hourglass_mod,
            "save_age_meter_state",
            lambda _s: (_ for _ in ()).throw(OSError("disk full")),
        )
        out_save = hourglass_mod._node_rest(_base_state())
        assert out_save["step"] == "halt"
        assert "disk full" in out_save["halt_reason"]

        monkeypatch.setattr(hourglass_mod, "save_age_meter_state", lambda _s: None)
        bad_hist = tmp_path / "history.json"
        bad_hist.write_text("{corrupt", encoding="utf-8")
        monkeypatch.setattr(hourglass_mod, "HISTORY_PATH", str(bad_hist))
        out_hist = hourglass_mod._node_rest(_base_state())
        assert out_hist["step"] == "halt"
        assert "history" in out_hist["halt_reason"].lower()
        assert len(alerts) == 2

    def test_266_and_302_should_death_arrive_alerts_and_raises_on_trigger_errors(
        self, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(hourglass_mod, "alert_operator", lambda **kw: alerts.append(kw))

        monkeypatch.setattr(
            hourglass_mod,
            "build_drift_report",
            lambda _r: (_ for _ in ()).throw(RuntimeError("drift crash")),
        )
        with pytest.raises(RuntimeError, match="drift crash"):
            hourglass_mod.should_death_arrive("/root", "owner/repo", "tok")

        monkeypatch.setattr(
            hourglass_mod,
            "build_drift_report",
            lambda _r: {**_sample_drift_report(), "total_score": 0.0},
        )
        monkeypatch.setattr(
            hourglass_mod,
            "load_age_meter_state",
            lambda: (_ for _ in ()).throw(OSError("meter crash")),
        )
        with pytest.raises(OSError, match="meter crash"):
            hourglass_mod.should_death_arrive("/root", "owner/repo", "tok")
        assert len(alerts) == 2

    def test_340_and_343_run_death_raises_on_errors_or_missing_report(
        self, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(hourglass_mod, "alert_operator", lambda **kw: alerts.append(kw))
        monkeypatch.setattr(hourglass_mod, "load_age_meter_state", lambda: None)
        monkeypatch.setattr(
            hourglass_mod,
            "build_drift_report",
            lambda _r: (_ for _ in ()).throw(RuntimeError("walk crash")),
        )
        with pytest.raises(RuntimeError, match="walk crash"):
            hourglass_mod.run_death("report", "summon", "/root", "owner/repo")

        class _FakeCompiled:
            def invoke(self, _state):
                return {"errors": [], "halt_reason": None, "reconciliation_report": None}

        class _FakeGraph:
            def compile(self):
                return _FakeCompiled()

        monkeypatch.setattr(hourglass_mod, "create_hourglass_graph", lambda: _FakeGraph())
        with pytest.raises(RuntimeError, match="reconciliation report"):
            hourglass_mod.run_death("report", "summon", "/root", "owner/repo")
        assert alerts


class TestReconcilerLoudFailure4582:
    """Issue #4582: assemblyzero/workflows/death/reconciler.py."""

    def test_41_unknown_drift_category_raises_key_error(self) -> None:
        bad_report = _sample_drift_report()
        bad_report["findings"][0]["category"] = "invented_category"  # type: ignore[typeddict-item]
        with pytest.raises(KeyError, match="invented_category"):
            reconciler_mod.walk_the_field("/tmp/test", bad_report)

    def test_78_harvest_write_failure_alerts_and_raises(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(reconciler_mod, "alert_operator", lambda **kw: alerts.append(kw))
        # Point target_file at an existing directory so open(..., "w") raises OSError
        dir_target = tmp_path / "blocked_adr"
        dir_target.mkdir()
        actions = [
            {
                "target_file": "blocked_adr",
                "action_type": "create_adr",
                "description": "write adr",
                "old_content": None,
                "new_content": "# ADR",
                "drift_finding_id": "DRIFT-001",
            }
        ]
        with pytest.raises(OSError):
            reconciler_mod.harvest(actions, str(tmp_path), dry_run=False)
        assert len(alerts) == 1

    def test_101_and_104_archive_missing_source_or_move_error_raises(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(reconciler_mod, "alert_operator", lambda **kw: alerts.append(kw))
        actions = [
            {
                "target_file": "missing.md",
                "action_type": "archive",
                "description": "archive",
                "old_content": None,
                "new_content": None,
                "drift_finding_id": "DRIFT-001",
            }
        ]
        with pytest.raises(FileNotFoundError, match="missing.md"):
            reconciler_mod.archive_old_age(actions, str(tmp_path), dry_run=False)

        src = tmp_path / "old.md"
        src.write_text("old", encoding="utf-8")
        actions[0]["target_file"] = "old.md"
        monkeypatch.setattr(
            reconciler_mod.shutil,
            "move",
            lambda *_a: (_ for _ in ()).throw(OSError("move refused")),
        )
        with pytest.raises(OSError, match="move refused"):
            reconciler_mod.archive_old_age(actions, str(tmp_path), dry_run=False)
        assert len(alerts) == 1

    def test_128_and_132_chronicle_missing_target_unmatched_content_or_oserror_raises(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        alerts: list[dict] = []
        monkeypatch.setattr(reconciler_mod, "alert_operator", lambda **kw: alerts.append(kw))
        action = {
            "target_file": "README.md",
            "action_type": "update_count",
            "description": "update",
            "old_content": "12 agents",
            "new_content": "36 agents",
            "drift_finding_id": "DRIFT-001",
        }
        with pytest.raises(FileNotFoundError, match="README.md"):
            reconciler_mod.chronicle([action], str(tmp_path), dry_run=False)

        readme = tmp_path / "README.md"
        readme.write_text("unrelated content", encoding="utf-8")
        with pytest.raises(ValueError, match="12 agents"):
            reconciler_mod.chronicle([action], str(tmp_path), dry_run=False)

        readme.write_text("12 agents", encoding="utf-8")
        real_open = open

        def failing_write(path, mode="r", *args, **kwargs):
            if "w" in mode:
                raise OSError("readonly readme")
            return real_open(path, mode, *args, **kwargs)

        with patch("builtins.open", side_effect=failing_write), pytest.raises(
            OSError, match="readonly readme"
        ):
            reconciler_mod.chronicle([action], str(tmp_path), dry_run=False)
        assert len(alerts) == 1
