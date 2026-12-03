"""Hourglass state machine — orchestrates DEATH's reconciliation protocol.

Issue #535: LangGraph StateGraph implementing the age transition workflow.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from datetime import UTC, datetime
from typing import Any, Literal

from langgraph.graph import END, StateGraph

from assemblyzero.core.alert import alert_operator
from assemblyzero.workflows.death.age_meter import (
    check_meter_threshold,
    compute_age_meter,
    fetch_closed_issues_since,
    load_age_meter_state,
    save_age_meter_state,
)
from assemblyzero.workflows.death.constants import (
    CRITICAL_DRIFT_THRESHOLD,
    DEFAULT_THRESHOLD,
    HISTORY_PATH,
)
from assemblyzero.workflows.death.drift_scorer import (
    build_drift_report,
    check_critical_drift,
)
from assemblyzero.workflows.death.models import (
    HourglassState,
    ReconciliationReport,
)
from assemblyzero.workflows.death.reconciler import (
    archive_old_age,
    build_reconciliation_report,
    chronicle,
    harvest,
    walk_the_field,
)

logger = logging.getLogger(__name__)


def _route_or_halt(next_node: str):
    """Return a conditional edge router that sends any error to HALT."""

    def _router(state: HourglassState) -> str:
        if state.get("halt_reason") or state.get("errors"):
            return "HALT"
        return next_node

    return _router


def _node_halt(state: HourglassState) -> dict[str, Any]:
    """Terminal HALT node for DEATH hourglass workflow — logs ERROR and alerts."""
    halt_reason = (state.get("halt_reason") or "").strip()
    errors = list(state.get("errors") or [])
    if not halt_reason:
        halt_reason = (
            "; ".join(str(err) for err in errors)
            if errors
            else "DEATH hourglass workflow halted without an explicit halt_reason"
        )
    if halt_reason not in errors:
        errors.append(halt_reason)

    logger.error(
        "DEATH hourglass HALT (mode=%s, trigger=%s): %s",
        state.get("mode"),
        state.get("trigger"),
        halt_reason,
    )
    print(
        f"ERROR: DEATH hourglass HALT (mode={state.get('mode')}, "
        f"trigger={state.get('trigger')}): {halt_reason}",
        file=sys.stderr,
    )
    alert_operator(
        what=f"DEATH hourglass workflow halted (mode={state.get('mode')}, trigger={state.get('trigger')})",
        where="assemblyzero.workflows.death.hourglass:_node_halt",
        cause=halt_reason,
        consequence="DEATH reconciliation halted; age meter was not reset",
    )
    return {
        "step": "halt",
        "halt_reason": halt_reason,
        "errors": errors,
    }


def _node_init(state: HourglassState) -> dict[str, Any]:
    """Init node: load age meter state, log trigger."""
    trigger = state["trigger"]
    if trigger == "meter":
        logger.info("THE SAND HAS RUN OUT.")
    elif trigger == "summon":
        logger.info("DEATH HAS BEEN SUMMONED.")
    elif trigger == "critical_drift":
        logger.info("THE DOCUMENTS LIE. DEATH ARRIVES UNBIDDEN.")

    age_meter = load_age_meter_state()
    if age_meter is None:
        age_meter = {
            "current_score": 0,
            "threshold": DEFAULT_THRESHOLD,
            "last_death_visit": None,
            "last_computed": datetime.now(UTC).isoformat(),
            "weighted_issues": [],
            "age_number": 1,
        }

    return {"step": "walk_field", "age_meter": age_meter}


def _node_walk_field(state: HourglassState) -> dict[str, Any]:
    """Walk field node: run drift scanners."""
    errors = list(state.get("errors", []))
    try:
        codebase_root = state["codebase_root"]
        drift_report = build_drift_report(codebase_root)
    except Exception as exc:
        msg = f"walk_field: {type(exc).__name__}: {exc}"
        logger.exception("Walk field failed")
        print(f"ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what="run DEATH drift scan (walk_field)",
            where="assemblyzero.workflows.death.hourglass:_node_walk_field",
            cause=msg,
            consequence="routing DEATH hourglass workflow to HALT without synthetic zero-drift report",
        )
        errors.append(msg)
        return {
            "step": "halt",
            "halt_reason": msg,
            "errors": errors,
        }

    return {"step": "harvest", "drift_report": drift_report, "errors": errors}


def _node_harvest(state: HourglassState) -> dict[str, Any]:
    """Harvest node: produce reconciliation actions."""
    errors = list(state.get("errors", []))
    drift_report = state.get("drift_report")
    mode = state["mode"]
    dry_run = mode == "report"

    if drift_report is None:
        msg = "harvest: no drift report available"
        logger.error("%s", msg)
        print(f"ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what="run DEATH harvest node",
            where="assemblyzero.workflows.death.hourglass:_node_harvest",
            cause=msg,
            consequence="routing DEATH hourglass workflow to HALT",
        )
        errors.append(msg)
        return {"step": "halt", "halt_reason": msg, "errors": errors}

    try:
        codebase_root = state["codebase_root"]
        actions = walk_the_field(codebase_root, drift_report)
        actions = harvest(actions, codebase_root, dry_run=dry_run)

        age_meter = state["age_meter"]
        report = build_reconciliation_report(
            trigger=state["trigger"],
            trigger_details=f"DEATH triggered by {state['trigger']}",
            drift_report=drift_report,
            actions=actions,
            mode=mode,
            age_number=age_meter["age_number"],
        )
    except Exception as exc:
        msg = f"harvest: {type(exc).__name__}: {exc}"
        logger.exception("Harvest failed")
        print(f"ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what="run DEATH harvest node",
            where="assemblyzero.workflows.death.hourglass:_node_harvest",
            cause=msg,
            consequence="routing DEATH hourglass workflow to HALT",
        )
        errors.append(msg)
        return {"step": "halt", "halt_reason": msg, "errors": errors}

    return {"step": "archive", "reconciliation_report": report, "errors": errors}


def _route_after_harvest(state: HourglassState) -> str:
    """Route: 'HALT' on error, 'archive' if report mode or confirmed, 'complete' if reaper declined."""
    if state.get("halt_reason") or state.get("errors"):
        return "HALT"
    if state["mode"] == "report":
        return "archive"
    if state.get("confirmed", False):
        return "archive"
    return "complete"


def _node_archive(state: HourglassState) -> dict[str, Any]:
    """Archive node: move old artifacts."""
    errors = list(state.get("errors", []))
    mode = state["mode"]
    dry_run = mode == "report"
    report = state.get("reconciliation_report")

    if report and report.get("actions"):
        try:
            codebase_root = state["codebase_root"]
            archive_old_age(report["actions"], codebase_root, dry_run=dry_run)
        except Exception as exc:
            msg = f"archive: {type(exc).__name__}: {exc}"
            logger.exception("Archive failed")
            print(f"ERROR: {msg}", file=sys.stderr)
            alert_operator(
                what="run DEATH archive node",
                where="assemblyzero.workflows.death.hourglass:_node_archive",
                cause=msg,
                consequence="routing DEATH hourglass workflow to HALT",
            )
            errors.append(msg)
            return {"step": "halt", "halt_reason": msg, "errors": errors}

    return {"step": "chronicle", "errors": errors}


def _node_chronicle(state: HourglassState) -> dict[str, Any]:
    """Chronicle node: update README and wiki."""
    errors = list(state.get("errors", []))
    mode = state["mode"]
    dry_run = mode == "report"
    report = state.get("reconciliation_report")

    if report and report.get("actions"):
        try:
            codebase_root = state["codebase_root"]
            chronicle(report["actions"], codebase_root, dry_run=dry_run)
        except Exception as exc:
            msg = f"chronicle: {type(exc).__name__}: {exc}"
            logger.exception("Chronicle failed")
            print(f"ERROR: {msg}", file=sys.stderr)
            alert_operator(
                what="run DEATH chronicle node",
                where="assemblyzero.workflows.death.hourglass:_node_chronicle",
                cause=msg,
                consequence="routing DEATH hourglass workflow to HALT before meter reset",
            )
            errors.append(msg)
            return {"step": "halt", "halt_reason": msg, "errors": errors}

    return {"step": "rest", "errors": errors}


def _node_rest(state: HourglassState) -> dict[str, Any]:
    """Rest node: reset meter, increment age, record history."""
    errors = list(state.get("errors", []))
    age_meter = {**state["age_meter"]}
    old_age = age_meter["age_number"]

    # Reset meter
    age_meter["current_score"] = 0
    age_meter["age_number"] = old_age + 1
    age_meter["last_death_visit"] = datetime.now(UTC).isoformat()
    age_meter["weighted_issues"] = []

    # Save updated meter
    try:
        save_age_meter_state(age_meter)
    except Exception as exc:
        msg = f"rest: failed to save age meter state: {type(exc).__name__}: {exc}"
        logger.exception("Failed to save age meter state")
        print(f"ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what="save reset DEATH age meter state",
            where="assemblyzero.workflows.death.hourglass:_node_rest",
            cause=msg,
            consequence="routing DEATH hourglass workflow to HALT without completing age transition",
        )
        errors.append(msg)
        return {"step": "halt", "halt_reason": msg, "errors": errors}

    # Append to history
    try:
        history_path = HISTORY_PATH
        history: list[dict[str, Any]] = []
        if os.path.exists(history_path):
            with open(history_path, encoding="utf-8") as f:
                history = json.load(f)

        report = state.get("reconciliation_report")
        entry = {
            "age_number": old_age,
            "trigger": state["trigger"],
            "trigger_details": f"DEATH triggered by {state['trigger']}",
            "timestamp": datetime.now(UTC).isoformat(),
            "findings_count": len(report["drift_report"]["findings"]) if report else 0,
            "actions_count": len(report["actions"]) if report else 0,
            "mode": state["mode"],
        }
        history.append(entry)

        os.makedirs(os.path.dirname(history_path), exist_ok=True)
        with open(history_path, "w", encoding="utf-8") as f:
            json.dump(history, f, indent=2)
    except Exception as exc:
        msg = f"rest: failed to update history {HISTORY_PATH}: {type(exc).__name__}: {exc}"
        logger.exception("Failed to update DEATH history %s", HISTORY_PATH)
        print(f"ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what=f"update DEATH history file {HISTORY_PATH}",
            where="assemblyzero.workflows.death.hourglass:_node_rest",
            cause=msg,
            consequence="routing DEATH hourglass workflow to HALT after history persistence failure",
        )
        errors.append(msg)
        return {"step": "halt", "halt_reason": msg, "errors": errors}

    logger.info("THE NEW AGE BEGINS. Age %d.", age_meter["age_number"])

    return {"step": "complete", "age_meter": age_meter}


def _node_complete(state: HourglassState) -> dict[str, Any]:
    """Complete node: DEATH departs."""
    return {"step": "complete"}


def create_hourglass_graph() -> StateGraph:
    """Create the LangGraph state machine for the Hourglass Protocol."""
    graph = StateGraph(HourglassState)

    graph.add_node("init", _node_init)
    graph.add_node("walk_field", _node_walk_field)
    graph.add_node("harvest", _node_harvest)
    graph.add_node("archive", _node_archive)
    graph.add_node("chronicle", _node_chronicle)
    graph.add_node("rest", _node_rest)
    graph.add_node("complete", _node_complete)
    graph.add_node("HALT", _node_halt)

    graph.set_entry_point("init")
    graph.add_conditional_edges(
        "init", _route_or_halt("walk_field"), {"walk_field": "walk_field", "HALT": "HALT"}
    )
    graph.add_conditional_edges(
        "walk_field", _route_or_halt("harvest"), {"harvest": "harvest", "HALT": "HALT"}
    )
    graph.add_conditional_edges(
        "harvest",
        _route_after_harvest,
        {"archive": "archive", "complete": "complete", "HALT": "HALT"},
    )
    graph.add_conditional_edges(
        "archive", _route_or_halt("chronicle"), {"chronicle": "chronicle", "HALT": "HALT"}
    )
    graph.add_conditional_edges(
        "chronicle", _route_or_halt("rest"), {"rest": "rest", "HALT": "HALT"}
    )
    graph.add_conditional_edges(
        "rest", _route_or_halt("complete"), {"complete": "complete", "HALT": "HALT"}
    )
    graph.add_edge("complete", END)
    graph.add_edge("HALT", END)

    return graph


def should_death_arrive(
    codebase_root: str,
    repo: str,
    github_token: str | None = None,
) -> tuple[bool, str, str]:
    """Check all three triggers. Returns (should_trigger, trigger_type, details)."""
    # Check critical drift first (highest priority)
    try:
        drift_report = build_drift_report(codebase_root)
        drift_score = drift_report["total_score"]
        if check_critical_drift(drift_report):
            return (
                True,
                "critical_drift",
                f"Drift score {drift_report['total_score']} exceeds critical threshold {CRITICAL_DRIFT_THRESHOLD}.",
            )
    except Exception as exc:
        msg = f"DEATH critical drift trigger check failed for {codebase_root}: {type(exc).__name__}: {exc}"
        logger.exception("Critical drift trigger check failed")
        print(f"ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what=f"check DEATH critical drift trigger for {repo}",
            where="assemblyzero.workflows.death.hourglass:should_death_arrive",
            cause=msg,
            consequence="trigger check raised instead of assuming no critical drift",
        )
        raise

    # Check meter threshold
    try:
        state = load_age_meter_state()
        if state is None:
            state = {
                "current_score": 0,
                "threshold": DEFAULT_THRESHOLD,
                "last_death_visit": None,
                "last_computed": datetime.now(UTC).isoformat(),
                "weighted_issues": [],
                "age_number": 1,
            }

        issues = fetch_closed_issues_since(
            repo=repo,
            since=state.get("last_death_visit"),
            github_token=github_token,
        )
        state = compute_age_meter(issues, state)
        save_age_meter_state(state)

        if check_meter_threshold(state):
            return (
                True,
                "meter",
                f"Age meter reached {state['current_score']}/{state['threshold']}. THE SAND HAS RUN OUT.",
            )

        return (
            False,
            "",
            f"No triggers active. Meter: {state['current_score']}/{state['threshold']}. Drift: {drift_score}/{CRITICAL_DRIFT_THRESHOLD}",
        )
    except Exception as exc:
        msg = f"DEATH meter trigger check failed for {repo}: {type(exc).__name__}: {exc}"
        logger.exception("Meter trigger check failed for %s", repo)
        print(f"ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what=f"check DEATH age meter trigger for {repo}",
            where="assemblyzero.workflows.death.hourglass:should_death_arrive",
            cause=msg,
            consequence="trigger check raised instead of returning False",
        )
        raise


def run_death(
    mode: Literal["report", "reaper"],
    trigger: Literal["meter", "summon", "critical_drift"],
    codebase_root: str,
    repo: str,
    github_token: str | None = None,
) -> ReconciliationReport:
    """Execute the full DEATH reconciliation protocol."""
    # #3729 (ADR 0236): the hourglass is a workflow entry point (the death
    # skill calls it), so a run whose alert channel cannot work refuses
    # before its first node.
    from assemblyzero.core import alert

    alert.require_alert_channel("assemblyzero.workflows.death.hourglass.run_death")

    age_meter = load_age_meter_state()
    if age_meter is None:
        age_meter = {
            "current_score": 0,
            "threshold": DEFAULT_THRESHOLD,
            "last_death_visit": None,
            "last_computed": datetime.now(UTC).isoformat(),
            "weighted_issues": [],
            "age_number": 1,
        }

    initial_state: HourglassState = {
        "trigger": trigger,
        "mode": mode,
        "codebase_root": codebase_root,
        "age_meter": age_meter,
        "drift_report": None,
        "reconciliation_report": None,
        "step": "init",
        "errors": [],
        "halt_reason": None,
        "confirmed": mode == "report",  # Report mode auto-confirms
    }

    graph = create_hourglass_graph()
    compiled = graph.compile()
    result = compiled.invoke(initial_state)

    errors = list(result.get("errors") or [])
    halt_reason = (result.get("halt_reason") or "").strip()
    if halt_reason or errors:
        detail = halt_reason or "; ".join(str(err) for err in errors)
        msg = f"DEATH workflow failed (mode={mode}, trigger={trigger}): {detail}"
        logger.error("%s", msg)
        print(f"ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what=f"execute DEATH workflow for {repo}",
            where="assemblyzero.workflows.death.hourglass:run_death",
            cause=detail,
            consequence="run_death raised RuntimeError instead of returning a partial report",
        )
        raise RuntimeError(msg)

    report = result.get("reconciliation_report")
    if report is None:
        msg = (
            f"DEATH workflow completed without producing a reconciliation report "
            f"(mode={mode}, trigger={trigger})"
        )
        logger.error("%s", msg)
        print(f"ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what=f"collect DEATH reconciliation report for {repo}",
            where="assemblyzero.workflows.death.hourglass:run_death",
            cause=msg,
            consequence="run_death raised RuntimeError instead of fabricating a placeholder report",
        )
        raise RuntimeError(msg)

    return report
