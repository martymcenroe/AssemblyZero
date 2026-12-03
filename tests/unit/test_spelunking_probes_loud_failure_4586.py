"""Regression tests for Standard 0034 / ADR 0236 loud failure in spelunking probes.

Covers issues #4586, #4587, #4590, #4592, #4593, #4594.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from assemblyzero.spelunking.models import (
    Claim,
    ClaimType,
    VerificationResult,
    VerificationStatus,
)
from assemblyzero.workflows.janitor.probes.adr_collision import probe_adr_collision
from assemblyzero.workflows.janitor.probes.dead_references import (
    probe_dead_references,
)
from assemblyzero.workflows.janitor.probes.inventory_drift import (
    probe_inventory_drift,
)
from assemblyzero.workflows.janitor.probes.persona_status import (
    probe_persona_status,
)
from assemblyzero.workflows.janitor.probes.readme_claims import probe_readme_claims
from assemblyzero.workflows.janitor.probes.stale_timestamps import (
    probe_stale_timestamps,
)


@pytest.fixture(autouse=True)
def _fake_ses_client(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("assemblyzero.core.alert._ses_client", lambda: MagicMock())


class TestAdrCollisionLoudFailure4586:
    """#4586: missing ADR directory alerts and raises FileNotFoundError."""

    def test_missing_adr_dir_alerts_and_raises(self, tmp_path: Path) -> None:
        with patch(
            "assemblyzero.workflows.janitor.probes.adr_collision.alert_operator"
        ) as mock_alert:
            with pytest.raises(FileNotFoundError, match="ADR directory not found"):
                probe_adr_collision(tmp_path)
            mock_alert.assert_called_once()


class TestDeadReferencesLoudFailure4587:
    """#4587: missing doc_dir, bad UTF-8, and ERROR/UNVERIFIABLE verification."""

    def test_missing_doc_dir_alerts_and_raises(self, tmp_path: Path) -> None:
        with patch(
            "assemblyzero.workflows.janitor.probes.dead_references.alert_operator"
        ) as mock_alert:
            with pytest.raises(FileNotFoundError, match="Requested docs directory"):
                probe_dead_references(tmp_path, doc_dirs=[tmp_path / "absent"])
            mock_alert.assert_called_once()

    def test_undecodable_markdown_alerts_and_raises(self, tmp_path: Path) -> None:
        docs = tmp_path / "docs"
        docs.mkdir()
        (docs / "bad.md").write_bytes(b"\xff\xfe\x80\x81")
        with patch(
            "assemblyzero.workflows.janitor.probes.dead_references.alert_operator"
        ) as mock_alert:
            with pytest.raises(UnicodeDecodeError):
                probe_dead_references(tmp_path, doc_dirs=[docs])
            mock_alert.assert_called_once()

    @pytest.mark.parametrize(
        "status",
        [VerificationStatus.ERROR, VerificationStatus.UNVERIFIABLE],
    )
    def test_non_match_verification_counts_as_failure(
        self, tmp_path: Path, status: VerificationStatus
    ) -> None:
        docs = tmp_path / "docs"
        docs.mkdir()
        md = docs / "guide.md"
        md.write_text("See `tools/foo.py`.\n", encoding="utf-8")

        fake_claim = Claim(
            claim_type=ClaimType.FILE_EXISTS,
            source_file=md,
            source_line=1,
            claim_text="tools/foo.py",
            expected_value="tools/foo.py",
            verification_command="path_exists tools/foo.py",
        )
        with (
            patch(
                "assemblyzero.workflows.janitor.probes.dead_references.extract_file_reference_claims",
                return_value=[fake_claim],
            ),
            patch(
                "assemblyzero.workflows.janitor.probes.dead_references.verify_file_exists",
                return_value=VerificationResult(
                    claim=fake_claim, status=status, evidence="cannot verify"
                ),
            ),
        ):
            result = probe_dead_references(tmp_path, doc_dirs=[docs])

        assert result.passed is False
        assert len(result.findings) == 1
        assert result.findings[0].status == status


class TestInventoryDriftLoudFailure4590:
    """#4590: missing inventory file alerts and raises FileNotFoundError."""

    def test_missing_inventory_alerts_and_raises(self, tmp_path: Path) -> None:
        with patch(
            "assemblyzero.workflows.janitor.probes.inventory_drift.alert_operator"
        ) as mock_alert:
            with pytest.raises(FileNotFoundError, match="Inventory file not found"):
                probe_inventory_drift(tmp_path)
            mock_alert.assert_called_once()


class TestPersonaStatusLoudFailure4592:
    """#4592: missing persona file alerts and raises FileNotFoundError."""

    def test_missing_persona_alerts_and_raises(self, tmp_path: Path) -> None:
        with patch(
            "assemblyzero.workflows.janitor.probes.persona_status.alert_operator"
        ) as mock_alert:
            with pytest.raises(FileNotFoundError, match="Persona file not found"):
                probe_persona_status(tmp_path)
            mock_alert.assert_called_once()


class TestReadmeClaimsLoudFailure4593:
    """#4593: missing README and ERROR/UNVERIFIABLE verification."""

    def test_missing_readme_alerts_and_raises(self, tmp_path: Path) -> None:
        with patch(
            "assemblyzero.workflows.janitor.probes.readme_claims.alert_operator"
        ) as mock_alert:
            with pytest.raises(FileNotFoundError, match="README file not found"):
                probe_readme_claims(tmp_path)
            mock_alert.assert_called_once()

    @pytest.mark.parametrize(
        "status",
        [VerificationStatus.ERROR, VerificationStatus.UNVERIFIABLE],
    )
    def test_non_match_verification_counts_as_failure(
        self, tmp_path: Path, status: VerificationStatus
    ) -> None:
        readme = tmp_path / "README.md"
        readme.write_text("Does not use foobar.\n", encoding="utf-8")
        fake_claim = Claim(
            claim_type=ClaimType.TECHNICAL_FACT,
            source_file=readme,
            source_line=1,
            claim_text="no foobar",
            expected_value="foobar",
            verification_command="grep_absent foobar",
        )
        with (
            patch(
                "assemblyzero.workflows.janitor.probes.readme_claims.extract_technical_claims",
                return_value=[fake_claim],
            ),
            patch(
                "assemblyzero.workflows.janitor.probes.readme_claims.verify_no_contradiction",
                return_value=VerificationResult(
                    claim=fake_claim, status=status, evidence="cannot verify"
                ),
            ),
        ):
            result = probe_readme_claims(tmp_path, readme_path=readme)

        assert result.passed is False
        assert len(result.findings) == 1
        assert result.findings[0].status == status


class TestStaleTimestampsLoudFailure4594:
    """#4594: missing doc_dir, bad UTF-8, and ERROR/UNVERIFIABLE summary."""

    def test_missing_doc_dir_alerts_and_raises(self, tmp_path: Path) -> None:
        with patch(
            "assemblyzero.workflows.janitor.probes.stale_timestamps.alert_operator"
        ) as mock_alert:
            with pytest.raises(FileNotFoundError, match="Requested docs directory"):
                probe_stale_timestamps(tmp_path, doc_dirs=[tmp_path / "missing"])
            mock_alert.assert_called_once()

    def test_undecodable_markdown_alerts_and_raises(self, tmp_path: Path) -> None:
        docs = tmp_path / "docs"
        docs.mkdir()
        (docs / "bad.md").write_bytes(b"\xff\xfe\x80\x81")
        with patch(
            "assemblyzero.workflows.janitor.probes.stale_timestamps.alert_operator"
        ) as mock_alert:
            with pytest.raises(UnicodeDecodeError):
                probe_stale_timestamps(tmp_path, doc_dirs=[docs])
            mock_alert.assert_called_once()

    @pytest.mark.parametrize(
        ("status", "expected_phrase"),
        [
            (VerificationStatus.ERROR, "verification error"),
            (VerificationStatus.UNVERIFIABLE, "unverifiable timestamp"),
        ],
    )
    def test_error_and_unverifiable_reported_in_summary(
        self, tmp_path: Path, status: VerificationStatus, expected_phrase: str
    ) -> None:
        docs = tmp_path / "docs"
        docs.mkdir()
        md = docs / "doc.md"
        md.write_text("<!-- Last Updated: 2026-01-01 -->\n# Doc\n", encoding="utf-8")

        def _fake_verify(_date_str, _max_age, claim):
            return VerificationResult(claim=claim, status=status, evidence="bad date")

        with patch(
            "assemblyzero.workflows.janitor.probes.stale_timestamps.verify_timestamp_freshness",
            side_effect=_fake_verify,
        ):
            result = probe_stale_timestamps(tmp_path, doc_dirs=[docs])

        assert result.passed is False
        assert "No stale timestamps found" not in result.summary
        assert expected_phrase in result.summary
