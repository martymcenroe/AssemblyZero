"""Cross-project drift detection via assemblyzero-harvest.py.

Issue #94: Lu-Tze: The Janitor
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys

from assemblyzero.core.alert import alert_operator
from assemblyzero.utils.shell import run_command
from assemblyzero.workflows.janitor.state import Finding, ProbeResult

logger = logging.getLogger(__name__)


def probe_harvest(repo_root: str) -> ProbeResult:
    """Run assemblyzero-harvest.py and parse output for cross-project drift.

    Shells out to the harvest script under the interpreter running the probe
    (``sys.executable``, never a bare ``python`` resolved through PATH, #2947)
    and parses its stdout.
    Raises loudly and alerts operator if the script is missing, exits non-zero,
    times out, or fails to execute.
    All findings from harvest are unfixable (require human judgment).
    """
    script_path = find_harvest_script(repo_root)
    if script_path is None:
        cause = f"assemblyzero-harvest.py not found in repository {repo_root}"
        logger.error("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what="locate assemblyzero-harvest.py for janitor harvest probe",
            where="assemblyzero/workflows/janitor/probes/harvest.py probe_harvest",
            cause=cause,
            consequence="harvest drift check could not run",
        )
        raise FileNotFoundError(cause)

    try:
        result = run_command(
            [sys.executable, script_path],
            cwd=repo_root,
            capture_output=True,
            text=True,
            timeout=120,
        )
    except subprocess.TimeoutExpired as exc:
        cause = f"Harvest script {script_path} timed out after 120 seconds"
        logger.error("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what="execute assemblyzero-harvest.py",
            where="assemblyzero/workflows/janitor/probes/harvest.py probe_harvest",
            cause=cause,
            consequence="harvest drift check timed out",
        )
        raise RuntimeError(cause) from exc
    except Exception as exc:
        cause = f"Harvest script {script_path} execution raised {type(exc).__name__}: {exc}"
        logger.exception("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what="execute assemblyzero-harvest.py",
            where="assemblyzero/workflows/janitor/probes/harvest.py probe_harvest",
            cause=cause,
            consequence="harvest drift check failed",
        )
        raise

    if result.returncode != 0:
        stderr = (result.stderr or "").strip()
        cause = (
            f"Harvest script {script_path} failed "
            f"(rc={result.returncode}): {stderr or 'no stderr'}"
        )
        logger.error("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what="verify assemblyzero-harvest.py exit status",
            where="assemblyzero/workflows/janitor/probes/harvest.py probe_harvest",
            cause=cause,
            consequence="harvest drift check failed; stdout ignored",
        )
        raise RuntimeError(cause)

    findings = parse_harvest_output(result.stdout)
    if findings:
        return ProbeResult(
            probe="harvest", status="findings", findings=findings
        )
    return ProbeResult(probe="harvest", status="ok")


def find_harvest_script(repo_root: str) -> str | None:
    """Locate the assemblyzero-harvest.py script.

    Searches in repo_root and tools/ directory.
    Returns absolute path or None.
    """
    candidates = [
        os.path.join(repo_root, "assemblyzero-harvest.py"),
        os.path.join(repo_root, "tools", "assemblyzero-harvest.py"),
    ]
    for path in candidates:
        if os.path.isfile(path):
            return path
    return None


def parse_harvest_output(output: str) -> list[Finding]:
    """Parse harvest script stdout into structured findings.

    Looks for lines starting with 'DRIFT:' and creates findings for each.
    Lines starting with 'OK:' are ignored.
    """
    findings: list[Finding] = []
    for line in output.splitlines():
        line = line.strip()
        if line.startswith("DRIFT:"):
            findings.append(
                Finding(
                    probe="harvest",
                    category="cross_project_drift",
                    message=line,
                    severity="warning",
                    fixable=False,
                )
            )
    return findings
