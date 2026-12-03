"""Janitor probe: factual accuracy drift detection.

Issue #535: Feeds the Hourglass Protocol.
Runs drift analysis and returns probe-compatible result.
"""

from __future__ import annotations

import logging
import sys

from assemblyzero.core.alert import alert_operator
from assemblyzero.workflows.death.drift_scorer import build_drift_report
from assemblyzero.workflows.janitor.state import Finding, ProbeResult

logger = logging.getLogger(__name__)


def probe_drift(codebase_root: str) -> ProbeResult:
    """Janitor probe that runs drift analysis.

    Compatible with the ProbeFunction signature: (str) -> ProbeResult.
    """
    try:
        report = build_drift_report(codebase_root)

        findings: list[Finding] = []
        severity_map = {"critical": "critical", "major": "warning", "minor": "info"}

        for f in report["findings"]:
            findings.append(
                Finding(
                    probe="drift",
                    category=f["category"],
                    message=f"{f['doc_claim']} — reality: {f['code_reality']}",
                    severity=severity_map.get(f["severity"], "info"),
                    fixable=False,
                    file_path=f["doc_file"],
                )
            )

        if findings:
            status = "findings"
        else:
            status = "ok"

        return ProbeResult(
            probe="drift",
            status=status,
            findings=findings,
        )
    except Exception as exc:
        cause = f"{type(exc).__name__}: {exc}"
        logger.exception("Drift probe failed for %s: %s", codebase_root, cause)
        print(f"ERROR: Drift probe failed for {codebase_root}: {cause}", file=sys.stderr)
        alert_operator(
            what="run janitor drift probe",
            where="assemblyzero/workflows/janitor/probes/drift.py probe_drift",
            cause=cause,
            consequence="drift probe failed loudly; janitor run must halt",
        )
        raise