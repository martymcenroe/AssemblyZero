"""Loud-failure regression tests for assemblyzero.spelunking (#4627, #4628, #4629, #4630)."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from assemblyzero.spelunking import engine as engine_mod
from assemblyzero.spelunking.extractors import extract_claims_from_markdown
from assemblyzero.spelunking.models import (
    Claim,
    ClaimType,
    DriftReport,
    VerificationResult,
    VerificationStatus,
)
from assemblyzero.spelunking.report import (
    _format_drift_score_badge,
    generate_drift_report,
)
from assemblyzero.spelunking.verifiers import (
    verify_claim,
    verify_file_count,
    verify_no_contradiction,
    verify_timestamp_freshness,
    verify_unique_prefix,
)


class TestEngineLoudFailure4627:
    """Issue #4627: crashed probes log at ERROR, alert in run_all_probes, and raise."""

    def test_run_probe_logs_error_and_reraises_on_crash(
        self, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        def exploding_probe(_root: Path):
            raise RuntimeError("probe boom")

        monkeypatch.setattr(
            engine_mod,
            "_get_probe_registry",
            lambda: {"exploding": exploding_probe},
        )
        with (
            caplog.at_level(logging.ERROR, logger="assemblyzero.spelunking.engine"),
            pytest.raises(RuntimeError, match="probe boom"),
        ):
            engine_mod.run_probe("exploding", tmp_path)

        assert any("exploding" in rec.message for rec in caplog.records)

    def test_run_all_probes_logs_error_alerts_and_reraises_on_crash(
        self, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        alerts: list[dict] = []
        called: list[str] = []

        def bad_probe(_root: Path):
            called.append("bad")
            raise RuntimeError("sweep boom")

        def later_probe(_root: Path):
            called.append("later")
            raise AssertionError("sweep should have stopped on first crash")

        monkeypatch.setattr(
            engine_mod,
            "_get_probe_registry",
            lambda: {"bad": bad_probe, "later": later_probe},
        )
        monkeypatch.setattr(
            engine_mod,
            "alert_operator",
            lambda **kw: alerts.append(kw) or kw,
        )

        with (
            caplog.at_level(logging.ERROR, logger="assemblyzero.spelunking.engine"),
            pytest.raises(RuntimeError, match="sweep boom"),
        ):
            engine_mod.run_all_probes(tmp_path)

        assert called == ["bad"]
        assert len(alerts) == 1
        assert "bad" in alerts[0]["what"]
        assert any("bad" in rec.message for rec in caplog.records)


class TestExtractorsLoudFailure4628:
    """Issue #4628: missing target document raises FileNotFoundError naming path."""

    def test_missing_target_document_raises_file_not_found(
        self, tmp_path: Path, caplog
    ) -> None:
        missing = tmp_path / "missing-doc.md"
        with (
            caplog.at_level(logging.ERROR, logger="assemblyzero.spelunking.extractors"),
            pytest.raises(FileNotFoundError, match="missing-doc.md"),
        ):
            extract_claims_from_markdown(missing)
        assert any("missing-doc.md" in rec.message for rec in caplog.records)


class TestModelsLoudFailure4629:
    """Issue #4629: zero verifiable claims returns None (never 100.0) and renders CANNOT-CHECK."""

    def test_drift_score_is_none_for_empty_and_unverifiable_reports(self) -> None:
        empty = DriftReport(target_document=Path("empty.md"), results=[])
        assert empty.drift_score is None
        assert _format_drift_score_badge(empty.drift_score) == "[CANNOT-CHECK] no verifiable claims"

        md = generate_drift_report(empty, output_format="markdown")
        assert "[CANNOT-CHECK]" in md
        assert "[PASS]" not in md

        payload = json.loads(generate_drift_report(empty, output_format="json"))
        assert payload["drift_score"] is None

        unverifiable = DriftReport(
            target_document=Path("only-unverifiable.md"),
            results=[
                VerificationResult(
                    claim=Claim(
                        claim_type=ClaimType.TECHNICAL_FACT,
                        source_file=Path("only-unverifiable.md"),
                        source_line=1,
                        claim_text="not ab",
                        expected_value="ab",
                        verification_command="grep_absent ab",
                    ),
                    status=VerificationStatus.UNVERIFIABLE,
                )
            ],
        )
        assert unverifiable.drift_score is None


class TestVerifiersLoudFailure4630:
    """Issue #4630: all 6 verifier sites fail loudly or log at ERROR."""

    def test_unsupported_claim_type_raises_value_error(
        self, tmp_path: Path, caplog
    ) -> None:
        claim = Claim(
            claim_type=ClaimType.STATUS_MARKER,
            source_file=Path("doc.md"),
            source_line=12,
            claim_text="Status: Active",
            expected_value="Active",
            verification_command="check_status Active",
        )
        with (
            caplog.at_level(logging.ERROR, logger="assemblyzero.spelunking.verifiers"),
            pytest.raises(ValueError, match="status_marker"),
        ):
            verify_claim(claim, tmp_path)
        assert any("status_marker" in rec.message for rec in caplog.records)

    def test_verifier_crash_logs_error_and_reraises(
        self, tmp_path: Path, caplog
    ) -> None:
        claim = Claim(
            claim_type=ClaimType.FILE_COUNT,
            source_file=Path("doc.md"),
            source_line=5,
            claim_text="not-an-int files in tools/",
            expected_value="not-an-int",
            verification_command="glob tools/*.py | count",
        )
        with (
            caplog.at_level(logging.ERROR, logger="assemblyzero.spelunking.verifiers"),
            pytest.raises(ValueError),
        ):
            verify_claim(claim, tmp_path)
        assert any("Verifier crashed" in rec.message for rec in caplog.records)

    def test_missing_directory_for_count_and_unique_prefix_logs_error(
        self, tmp_path: Path, caplog
    ) -> None:
        missing_count = tmp_path / "no-such-count-dir"
        missing_prefix = tmp_path / "no-such-prefix-dir"
        with caplog.at_level(logging.ERROR, logger="assemblyzero.spelunking.verifiers"):
            res_count = verify_file_count(missing_count, 3)
            res_prefix = verify_unique_prefix(missing_prefix)

        assert res_count.status == VerificationStatus.ERROR
        assert res_prefix.status == VerificationStatus.ERROR
        assert any("no-such-count-dir" in rec.message for rec in caplog.records)
        assert any("no-such-prefix-dir" in rec.message for rec in caplog.records)

    def test_unreadable_source_file_during_absence_grep_raises(
        self, tmp_path: Path, monkeypatch, caplog
    ) -> None:
        src = tmp_path / "pkg"
        src.mkdir()
        target = src / "broken.py"
        target.write_text("x = 1\n", encoding="utf-8")

        real_read_text = Path.read_text

        def fail_target(self: Path, *args, **kwargs):
            if self == target:
                raise PermissionError("access denied")
            return real_read_text(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", fail_target)

        with (
            caplog.at_level(logging.ERROR, logger="assemblyzero.spelunking.verifiers"),
            pytest.raises(OSError, match="broken.py"),
        ):
            verify_no_contradiction("chromadb", tmp_path)
        assert any("broken.py" in rec.message for rec in caplog.records)

    def test_unparseable_date_logs_error_naming_date_and_source_line(
        self, caplog
    ) -> None:
        claim = Claim(
            claim_type=ClaimType.TIMESTAMP,
            source_file=Path("docs/audit.md"),
            source_line=42,
            claim_text="Date: 2026-99-99",
            expected_value="2026-99-99",
            verification_command="check_freshness 2026-99-99",
        )
        with caplog.at_level(logging.ERROR, logger="assemblyzero.spelunking.verifiers"):
            res = verify_timestamp_freshness("2026-99-99", claim=claim)

        assert res.status == VerificationStatus.ERROR
        assert "2026-99-99" in (res.error_message or "")
        assert "docs/audit.md:42" in (res.error_message or "")
        assert any(
            "2026-99-99" in rec.message and "docs/audit.md:42" in rec.message
            for rec in caplog.records
        )
