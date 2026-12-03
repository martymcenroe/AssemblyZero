"""Probe registry and execution utilities.

Issue #94: Lu-Tze: The Janitor
"""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable

from assemblyzero.core.alert import alert_operator
from assemblyzero.workflows.janitor.state import ProbeResult, ProbeScope

logger = logging.getLogger(__name__)

# Type alias for probe callables
ProbeFunction = Callable[[str], ProbeResult]


def _build_registry() -> dict[ProbeScope, ProbeFunction]:
    """Build probe registry lazily to avoid circular imports."""
    from assemblyzero.workflows.janitor.probes.drift import probe_drift
    from assemblyzero.workflows.janitor.probes.harvest import probe_harvest
    from assemblyzero.workflows.janitor.probes.links import probe_links
    from assemblyzero.workflows.janitor.probes.todo import probe_todo
    from assemblyzero.workflows.janitor.probes.worktrees import probe_worktrees

    return {
        "links": probe_links,
        "worktrees": probe_worktrees,
        "harvest": probe_harvest,
        "todo": probe_todo,
        "drift": probe_drift,
    }


def get_probes(scopes: list[ProbeScope]) -> list[tuple[ProbeScope, ProbeFunction]]:
    """Return probe functions for the requested scopes.

    Raises ValueError if an unknown scope is requested.
    """
    registry = _build_registry()
    result: list[tuple[ProbeScope, ProbeFunction]] = []
    for scope in scopes:
        if scope not in registry:
            raise ValueError(f"Unknown probe scope: {scope}")
        result.append((scope, registry[scope]))
    return result


def run_probe_safe(
    probe_name: ProbeScope, probe_fn: ProbeFunction, repo_root: str
) -> ProbeResult:
    """Execute a probe, logging and alerting on any crash so the sweeper halts.

    If the probe raises an exception, logs ERROR, alerts operator, and returns
    a ProbeResult with status='error' so n0_sweeper routes to HALT.
    """
    try:
        return probe_fn(repo_root)
    except Exception as e:
        cause = f"{type(e).__name__}: {e}"
        logger.exception("Janitor probe %s failed: %s", probe_name, cause)
        print(
            f"ERROR: Janitor probe {probe_name} failed: {cause}",
            file=sys.stderr,
        )
        alert_operator(
            what=f"run janitor probe '{probe_name}'",
            where="assemblyzero/workflows/janitor/probes/__init__.py run_probe_safe",
            cause=cause,
            consequence="probe marked error; janitor sweeper will halt",
        )
        return ProbeResult(
            probe=probe_name,
            status="error",
            findings=[],
            error_message=cause,
        )