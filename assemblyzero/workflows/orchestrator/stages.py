"""Stage execution logic for each sub-workflow.

Issue #305: End-to-End Orchestration Workflow (Issue → Code)

Each stage function:
1. Checks if the stage should be skipped (existing artifact)
2. Executes the relevant sub-workflow
3. Returns updated OrchestrationState with stage result
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import NamedTuple

from assemblyzero.core import alert as _alert_mod
from assemblyzero.core import settlement as settlement_mod
from assemblyzero.core.llm_provider import get_provider
from assemblyzero.core.retry_mode import RESUMED
from assemblyzero.utils.git import GitBranchError, current_branch
from assemblyzero.utils.shell import run_command
from assemblyzero.workflows.orchestrator.artifacts import (
    detect_existing_artifacts,
    validate_artifact,
    worktree_path_for,
)
from assemblyzero.workflows.orchestrator.state import (
    OrchestrationState,
    StageResult,
    update_stage_result,
)
from assemblyzero.workflows.provisioning import ProvisioningError, provision_worktree
from assemblyzero.workflows.testing.checkpoints import Measurement, read_measurement

_stages_logger = logging.getLogger(__name__)


def alert_operator(*args, **kwargs):
    """Forward to assemblyzero.core.alert.alert_operator at call time."""
    return _alert_mod.alert_operator(*args, **kwargs)

#: Stages a mock run must never enter (#2288). They exist to reach outward --
#: pushing a branch, opening a PR, merging the LLD PR per ADR 0221 -- and none
#: of that has a mock form. The value of a rehearsal is in exercising the graph
#: wiring, not in producing artifacts, and an artifact produced by a rehearsal
#: is worse than none because someone has to work out where it came from.
MOCK_FORBIDDEN_STAGES = ("pr", "cleanup")


def mock_mode(state: OrchestrationState) -> bool:
    """Whether this run is a rehearsal.

    Read from config rather than passed down, because all three sub-workflow
    stages build their sub-state independently and a parameter would have to be
    remembered at each one. It was forgotten at exactly one of them before, and
    that hardcoded ``False`` is what made the spec stage unrehearsable.
    """
    return bool((state.get("config", {}) or {}).get("mock_mode", False))


def _profile_keys(state: OrchestrationState) -> dict:
    """``{"model_profile": <snapshot>}`` for a sub-state, when the run has one.

    #3566: the orchestrator's snapshot travels into every sub-workflow the way
    ``mock_mode`` does, for the reason ``mock_mode`` gives: each stage builds
    its sub-state independently, so the rule lives in one place.
    """
    profile = state.get("model_profile")
    return {"model_profile": profile} if isinstance(profile, dict) and profile else {}


def fetch_issue_body(target_repo: str, issue_number: int) -> str | None:
    """The rolling issue's body text (#4602).

    Logs ERROR, alerts operator, and re-raises when fetching the issue body
    fails rather than proceeding blind with None.
    """
    try:
        from assemblyzero.workflows.requirements.precheck import fetch_issue

        _title, body = fetch_issue(Path(target_repo), issue_number)
        return body
    except Exception as exc:
        cause = f"Failed to fetch issue #{issue_number} body in {target_repo}: {exc}"
        _stages_logger.exception("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what=f"fetch GitHub issue #{issue_number} body for settlement check",
            where="assemblyzero/workflows/orchestrator/stages.py fetch_issue_body",
            cause=cause,
            consequence="refusing to evaluate stage settlement blind",
        )
        raise


def current_inputs(
    state: OrchestrationState, stage: str, existing_artifacts: dict[str, str | None]
) -> list[settlement_mod.SettledInput]:
    """What this stage's derivation currently depends on, hashed (#2609)."""
    target_repo = state.get("target_repo", "") or "."
    issue_number = state["issue_number"]
    upstream_stage = settlement_mod.UPSTREAM_OF.get(stage)
    upstream = existing_artifacts.get(upstream_stage) if upstream_stage else None
    return settlement_mod.collect_inputs(
        target_repo,
        issue_body=fetch_issue_body(target_repo, issue_number),
        upstream_artifact=upstream,
        stage=stage,  # #3756: the spec's approving gate is an input
    )


def settlement_status(
    state: OrchestrationState,
    stage: str,
    artifact_path: str,
    existing_artifacts: dict[str, str | None],
) -> tuple[bool, list[str]]:
    """(is_settled, lines). Lines are evidence when settled, mismatches when not.

    A stage with no settlement record is NOT settled, and the caller falls back
    to the pre-#2609 presence check rather than drafting -- an artifact written
    before this feature existed has no record through no fault of its own, and
    treating that as a reason to redraw would regress the very tax #2609 exists
    to remove.
    """
    from assemblyzero.workflows.requirements.audit import load_settlement

    target_repo = Path(state.get("target_repo", "") or ".")
    record = load_settlement(state["issue_number"], stage, target_repo)
    if record is None:
        return (False, ["no settlement record"])

    if not settlement_mod.artifact_matches(record, artifact_path):
        return (False, [
            (
                f"the artifact at {artifact_path} is not the one that settled "
                f"(recorded {str(record.get('artifact_sha256'))[:12]})"
            )
        ])

    inputs = current_inputs(state, stage, existing_artifacts)
    mismatches = settlement_mod.verify(record, inputs)
    if mismatches:
        return (False, mismatches)
    return (True, settlement_mod.evidence_lines(record, inputs))


def should_skip_stage(
    state: OrchestrationState,
    stage: str,
    existing_artifacts: dict[str, str | None],
) -> tuple[bool, str | None]:
    """Determine if a stage should be skipped.

    Returns (should_skip, artifact_path).

    impl and pr stages are never skipped.

    #2609: presence alone used to be the whole test, which failed in both
    directions. An artifact whose source issue had since been edited was reused
    silently, and an artifact whose file cleanup had deleted after its PR merged
    was redrawn even though the ruling it embodied had not changed. Settlement
    decides both: a settled artifact is reused with its hash evidence printed,
    and an input change unsettles it by name.
    """
    if stage in ("impl", "pr"):
        return (False, None)

    config = state.get("config", {})
    artifact_path = existing_artifacts.get(stage)

    if not artifact_path:
        return (False, None)

    # Check config flags
    if stage == "lld" and not config.get("skip_existing_lld", True):
        return (False, None)
    if stage == "spec" and not config.get("skip_existing_spec", True):
        return (False, None)

    # Validate the artifact actually exists and is valid
    path = Path(artifact_path)
    if not validate_artifact(path, stage):
        return (False, None)

    if stage in settlement_mod.SETTLEABLE_STAGES:
        settled, lines = settlement_status(
            state, stage, artifact_path, existing_artifacts
        )
        if settled:
            print(f"    [{stage}] settled and reused -- no drafter spend")
            for line in lines:
                print(f"    [{stage}] {line}")
            return (True, artifact_path)
        if lines != ["no settlement record"]:
            print(f"    [{stage}] unsettled -- redrawing:")
            for line in lines:
                print(f"    [{stage}]   {line}")
            return (False, None)

    return (True, artifact_path)


def settle_stage(
    state: OrchestrationState, stage: str, artifact_path: str, verdict: str = ""
) -> None:
    """Record ``stage``'s artifact as settled, having just passed its gate (#4602).

    Logs ERROR, alerts operator, and raises on failure rather than silently
    dropping the settlement record.
    """
    if stage not in settlement_mod.SETTLEABLE_STAGES or not artifact_path:
        return
    try:
        from assemblyzero.workflows.requirements.audit import save_settlement

        target_repo = Path(state.get("target_repo", "") or ".")
        existing = detect_existing_artifacts(
            state["issue_number"], state.get("target_repo", "")
        )
        record = settlement_mod.build_settlement(
            stage,
            artifact_path,
            current_inputs(state, stage, existing),
            verdict=verdict,
        )
        save_settlement(state["issue_number"], stage, record, target_repo)
        print(
            f"    [{stage}] settled: artifact "
            f"{str(record['artifact_sha256'])[:12]}, "
            f"{len(record['inputs'])} input(s) fingerprinted"
        )
    except Exception as exc:
        cause = f"[{stage}] settlement record write failed for {artifact_path}: {exc}"
        _stages_logger.exception("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what=f"write settlement record for stage '{stage}'",
            where="assemblyzero/workflows/orchestrator/stages.py settle_stage",
            cause=cause,
            consequence="failing stage rather than silently dropping settlement record",
        )
        raise


def check_human_gate(
    state: OrchestrationState,
    stage: str,
) -> bool:
    """Check if a human gate is configured before this stage.

    Returns True if gate is not enabled or not applicable.
    Returns False if gate is enabled (pipeline should block).
    """
    config = state.get("config", {})
    gates = config.get("gates", {})
    gate_enabled = gates.get(stage, False)

    # Gate disabled -> proceed; gate enabled in non-interactive mode -> block
    return not gate_enabled


def _make_stage_result(
    status: str,
    artifact_path: str = "",
    error_message: str = "",
    duration_seconds: float = 0.0,
    attempts: int = 0,
    transient: bool | None = None,
    notes: list[str] | None = None,
) -> StageResult:
    """Helper to create a StageResult.

    transient: Pass False to mark this failure as non-transient so the
    orchestrator's retry loop skips it (Closes #1463). Pass True to force
    a retry attempt. Leave None to use the retry-default (current behavior:
    retry up to max_retries). Only meaningful for status="failed" results.
    The four stage catch-alls (``except Exception`` in the lld, spec, impl
    and pr stages) pass False: an unhandled exception is a bug or a
    permanent condition, never a flake to retry (#2956).
    """
    result: StageResult = StageResult(
        status=status,
        artifact_path=artifact_path,
        error_message=error_message,
        duration_seconds=duration_seconds,
        attempts=attempts,
    )
    if transient is not None:
        result["transient"] = transient
    if notes:
        # #2608: only when there is something to say. An empty key on every
        # result would put a blank NOTES section under every run record and
        # train the reader to skip the one that matters.
        result["notes"] = list(notes)
    return result


def _declared_fallthroughs(sub_result: dict) -> list[str]:
    """Protections a sub-workflow deliberately sat out, for the run record.

    #2608: run-issue331-093613 passed the spec stage with the #2533
    assertion-manifest protection switched off, and the stage table said
    only "passed". A declared fall-through is survivable by design -- that
    is what makes it declared -- but it must reach the record, or a green
    row means two different things and the reader cannot tell which.
    """
    notes: list[str] = []
    if sub_result.get("assertion_manifest_abstained"):
        reason = sub_result.get("assertion_manifest_absence_reason", "")
        notes.append(
            f"assertion manifest ABSTAINED ({reason}) — the #2533 "
            f"protection did not run for this stage (#2608)"
        )
    return notes


def _unresolved_test_failures(sub_result: dict) -> int | None:
    """Failing tests the implementation loop ended holding (#2344, #4602).

    Reads the last green-phase measurement the sub-workflow recorded. Returns
    None (distinct from 0) when neither measurement key is present or readable
    as a collection so an unmeasured run never reads as clean.
    """
    total = 0
    measured = False
    for key in ("previous_green_failures", "full_suite_regressions"):
        value = sub_result.get(key)
        if isinstance(value, (list, tuple, set)):
            measured = True
            total += len(value)
    if not measured:
        _stages_logger.error(
            "Implementation sub_result missing readable green-phase measurement keys "
            "(previous_green_failures / full_suite_regressions)"
        )
        print(
            "ERROR: Implementation sub_result missing readable green-phase measurement keys",
            file=sys.stderr,
        )
        return None
    return total


def _phases_not_run(sub_result: dict) -> str:
    """Which TDD phases produced no output, named in the halt text (#2677).

    "Ended without reaching finalize" says a route was not taken. This says
    what was not DONE, which is the part an operator reading `impl passed
    3.5s` needed and did not get: on run-issue384-044442 the red phase, the
    implementation loop, the green phase and the regression check had all
    never run, and nothing in the stage table showed it.

    Reports only phases with NO recorded output. A phase that ran and failed
    is a different fact and is already named by the checks above.
    """
    phases = (
        ("red phase", "red_phase_output"),
        ("implementation", "implementation_files"),
        ("green phase", "green_phase_output"),
    )
    missing = [label for label, key in phases if not sub_result.get(key)]
    if not missing:
        return "Every phase produced output, so the workflow stopped after them."
    return f"Never ran: {', '.join(missing)}."


def _is_non_transient_halt(sub_result: dict) -> bool:
    """Sub-workflow halts write a recovery_plan_path. Non-transient by default
    since the resume command — not a 10-second retry — is the recovery path.
    Closes #1463.

    Kept for backward compatibility; new call sites should prefer
    _classify_halt_transience (Closes #1478) which reads the recovery plan
    JSON for the actual is_transient classification.
    """
    return bool(sub_result.get("recovery_plan_path", ""))


def _classify_halt_transience(sub_result: dict) -> bool | None:
    """Read the sub-workflow's recovery plan JSON and classify transience.

    Returns:
        - True  -> halt is transient (quota exhausted, capacity, 5xx/429
                   classes per core/recovery_plan.py:TRANSIENT_ERROR_TYPES)
                   -> retry per existing retry loop
        - False -> halt occurred but is non-transient (code bug, exhausted
                   iterations, etc.) -> skip retry
        - None  -> no halt detected (no recovery_plan_path); leave the
                   StageResult.transient field unset -> preserve current
                   behavior for non-halt failures (e.g. gh CLI flakes)

    Closes #1478.
    """
    import json
    plan_path = sub_result.get("recovery_plan_path", "")
    if not plan_path:
        # #1939: no recovery plan, but some sub-workflow guards halt with a
        # bare error_message. A stagnation halt is deterministic given the
        # worktree the retry will resume ("Skipped (already exists)" replayed
        # attempt 1 verbatim on 2026-07-30) — retrying it burns full stage
        # attempts to re-measure the number the guard already reported.
        message = str(sub_result.get("error_message", "")).lower()
        if any(m in message for m in ("stagnant", "stagnation")):
            return False
        # #2298: a missing required input is deterministic — the file an
        # upstream stage should have produced is absent, and running this stage
        # again cannot conjure it. It was retried three times 0.1s apart on the
        # 2026-08-13 roll, each attempt printing a full banner about a failure
        # the operator had already been told about.
        from assemblyzero.workflows.testing.nodes.load_lld import (
            MISSING_REQUIRED_INPUT,
        )

        if MISSING_REQUIRED_INPUT.lower() in message:
            return False
        # #2337: same rule, different cause. Green-at-red on an unchanged
        # worktree is deterministic -- attempts 2 and 3 of run-issue7-192332
        # reproduced attempt 2's outcome exactly, twelve seconds apart.
        from assemblyzero.workflows.testing.nodes.verify_phases import (
            DETERMINISTIC_FAILURE,
        )

        if DETERMINISTIC_FAILURE.lower() in message:
            return False
        return None
    try:
        plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        # Halt occurred but plan unreadable. Log ERROR and stay conservatively
        # non-transient (#4602).
        _stages_logger.error(
            "Failed to read recovery plan %s: %s", plan_path, exc
        )
        print(
            f"ERROR: Failed to read recovery plan {plan_path}: {exc}",
            file=sys.stderr,
        )
        return False
    return bool(plan.get("is_transient", False))


def _synthesize_brief_summary(title: str, body: str) -> str:
    """Closes #1530 / #4602: generate a concise 2-4 sentence summary from an issue
    title and body using the configured triage_summary seat.

    Logs ERROR, alerts operator, and raises RuntimeError on provider failure
    or empty response instead of silently falling back to raw passthrough.
    """
    system_prompt = (
        "You are a technical writer summarising GitHub issues for an engineering workflow. "
        "Write 2-4 sentences: what the issue asks for, why it matters, and the rough scope "
        "(e.g. single function, new module, config change). "
        "Do not repeat the title. Write in plain English, no markdown headings, no bullet points."
    )
    content = f"Title: {title}\n\nBody:\n{body}"

    # #3563: the active profile's `orchestrator.triage_summary` seat
    # (`claude:haiku` in `claude.toml`, as it was hardcoded here before).
    try:
        from assemblyzero.core.seats import resolve_active

        seat = resolve_active("orchestrator.triage_summary")
        provider = get_provider(seat.spec, effort=seat.effort)
        result = provider.invoke(
            system_prompt=system_prompt,
            content=content,
            timeout_seconds=60,
        )
    except Exception as exc:
        cause = f"Brief summary synthesis failed (provider error): {exc}"
        _stages_logger.exception("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what="synthesize triage brief summary",
            where="assemblyzero/workflows/orchestrator/stages.py _synthesize_brief_summary",
            cause=cause,
            consequence="failing triage stage rather than falling back to raw passthrough",
        )
        raise RuntimeError(cause) from exc

    if not result.success or not result.response or not result.response.strip():
        cause = (
            "Brief summary synthesis returned empty/failure "
            f"(error={result.error_message!r})"
        )
        _stages_logger.error("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what="validate synthesized triage brief summary",
            where="assemblyzero/workflows/orchestrator/stages.py _synthesize_brief_summary",
            cause=cause,
            consequence="failing triage stage rather than falling back to raw passthrough",
        )
        raise RuntimeError(cause)

    return result.response.strip()


def _fetch_issue_body_to_temp_brief(
    issue_number: int,
    target_repo: str,
) -> tuple[str, str]:
    """Fetch the GitHub issue body and write the brief the triage stage
    records (#1508).

    Since #2957 the brief is written straight to the target repo's
    `docs/lineage/{N}/issue-brief.md`, staged through a sibling `.tmp` and
    renamed into place; the OS temp directory is never used. The name keeps
    its old `temp` wording because the fail-open baseline keys on it.

    The triage sub-workflow (workflow_type=\"issue\") requires `brief_file`
    in its state. When the operator pre-authored `docs/lineage/{N}/issue-brief.md`,
    `detect_existing_artifacts` finds it and `should_skip_stage` returns
    early — the sub-workflow is never invoked. When no such brief exists
    (the fresh-external-issue case observed on Chiron #37), the
    sub-workflow IS invoked but `_load_brief` short-circuits with
    \"No brief file specified\" and the stage halts in 0 seconds.

    This helper plugs the gap: synthesize a brief from the GitHub issue
    body itself and write it where the stage's skip check finds it. The
    operator-authored Michelle-voice brief still overrides via
    `should_skip_stage` when present.

    Returns:
        (brief_path, error_message). Exactly one is non-empty. A brief that
        cannot be written alerts the operator and returns the error.
    """
    if not target_repo:
        return ("", "target_repo not specified — cannot resolve issue from gh")

    try:
        result = subprocess.run(
            ["gh", "issue", "view", str(issue_number), "--json", "title,body"],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            cwd=target_repo,
        )
    except subprocess.SubprocessError as exc:
        return ("", f"gh issue view failed for #{issue_number}: {exc}")

    if result.returncode != 0:
        return ("", f"gh issue view #{issue_number} non-zero: {result.stderr.strip()}")
    if not result.stdout:
        return ("", f"empty response from gh issue view #{issue_number}")

    try:
        issue_data = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        return ("", f"failed to parse gh issue view JSON: {exc}")

    issue_title = issue_data.get("title", "").strip()
    issue_body = issue_data.get("body", "")
    if not issue_body.strip():
        return ("", f"issue #{issue_number} body is empty — no content to synthesize a brief from")

    summary = _synthesize_brief_summary(issue_title, issue_body)
    if not summary or not summary.strip():
        cause = f"brief summary synthesis returned empty summary for issue #{issue_number}"
        _stages_logger.error("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what=f"build triage brief for issue #{issue_number}",
            where="assemblyzero/workflows/orchestrator/stages.py _fetch_issue_body_to_temp_brief",
            cause=cause,
            consequence="failing triage stage rather than using raw passthrough",
        )
        return ("", cause)
    brief_content = (
        f"# {issue_title}\n\n"
        f"## Summary\n{summary}\n\n"
        f"## Issue detail\n{issue_body}\n"
    )

    # #2957: the brief goes straight to its canonical address in the target
    # repo, staged through a sibling ``.tmp`` and renamed into place, never
    # the OS temp directory (a banned write location, swept without notice).
    brief_path = Path(target_repo) / "docs" / "lineage" / str(issue_number) / "issue-brief.md"
    staging = brief_path.with_name(brief_path.name + ".tmp")
    try:
        brief_path.parent.mkdir(parents=True, exist_ok=True)
        staging.write_text(brief_content, encoding="utf-8")
        os.replace(staging, brief_path)
    except OSError as exc:
        if staging.exists():
            staging.unlink()
        cause = f"failed to write brief {brief_path}: {exc}"
        _stages_logger.error("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what=f"write triage brief for issue #{issue_number}",
            where="assemblyzero/workflows/orchestrator/stages.py _fetch_issue_body_to_temp_brief",
            cause=cause,
            consequence="failing triage stage rather than passing without a brief",
        )
        return ("", cause)

    return (str(brief_path), "")


def run_triage_stage(state: OrchestrationState) -> OrchestrationState:
    """Execute issue triage workflow.

    Checks for existing artifact first.
    Wraps requirements workflow with type=issue.
    """
    stage = "triage"
    issue_number = state["issue_number"]
    start_time = time.monotonic()

    # Check for existing artifact
    existing = detect_existing_artifacts(issue_number, state.get("target_repo", ""))
    skip, artifact_path = should_skip_stage(state, stage, existing)
    if skip and artifact_path:
        result = _make_stage_result(
            status="skipped",
            artifact_path=artifact_path,
            duration_seconds=time.monotonic() - start_time,
            attempts=0,
        )
        return update_stage_result(state, stage, result)

    # Closes #1508: when no operator-authored brief exists at
    # docs/lineage/{N}/issue-brief.md, synthesize one from the GitHub issue
    # body and pass it as `brief_file` so `_load_brief` doesn't halt with
    # "No brief file specified."
    # #2957: the helper writes the brief to its canonical address,
    # docs/lineage/{N}/issue-brief.md in the target repo, and alerts and
    # returns an error when it cannot; there is no temp copy to fall back on.
    artifact_path, brief_err = _fetch_issue_body_to_temp_brief(
        issue_number, state.get("target_repo", ""),
    )

    if brief_err:
        result = _make_stage_result(
            status="failed",
            error_message=(
                "Triage stage: cannot synthesize brief from GitHub issue — "
                f"{brief_err}. Workaround: hand-author "
                f"docs/lineage/{issue_number}/issue-brief.md in the target "
                "repo and re-run."
            ),
            duration_seconds=time.monotonic() - start_time,
            attempts=0,
        )
        return update_stage_result(state, stage, result)

    result = _make_stage_result(
        status="passed",
        artifact_path=artifact_path,
        duration_seconds=time.monotonic() - start_time,
        attempts=1,
    )
    return update_stage_result(state, stage, result)


#: State key the requirements workflow carries its LLD verdict under (#4261).
LLD_VERDICT_STATE_KEY = "lld_status"


class MissingLLDVerdictError(ValueError):
    """The requirements sub-graph produced an LLD with no verdict key (#4261)."""


def _extract_lld_verdict(sub_result: dict) -> str:
    """Read the LLD verdict from the requirements sub-graph result (#4261).

    Raises ``MissingLLDVerdictError`` (a ``ValueError`` subclass) naming the
    key it looked for when absent or empty, rather than silently classifying
    an APPROVED LLD as blocked or unapproved.
    """
    verdict = sub_result.get(LLD_VERDICT_STATE_KEY, "")
    if not isinstance(verdict, str) or not verdict.strip():
        raise MissingLLDVerdictError(
            f"requirements sub-graph result is missing non-empty verdict under "
            f"key {LLD_VERDICT_STATE_KEY!r}; got keys {sorted(sub_result)}"
        )
    return verdict.strip()


def run_lld_stage(state: OrchestrationState) -> OrchestrationState:
    """Execute LLD generation and review workflow.

    Checks for existing artifact first if skip_existing_lld is configured.
    Wraps requirements workflow with type=lld.
    """
    stage = "lld"
    issue_number = state["issue_number"]
    start_time = time.monotonic()

    # Check for existing artifact
    existing = detect_existing_artifacts(issue_number, state.get("target_repo", ""))
    skip, artifact_path = should_skip_stage(state, stage, existing)
    if skip and artifact_path:
        result = _make_stage_result(
            status="skipped",
            artifact_path=artifact_path,
            duration_seconds=time.monotonic() - start_time,
            attempts=0,
        )
        return update_stage_result(state, stage, result)

    try:
        from assemblyzero.workflows.requirements.graph import create_requirements_graph

        # #1440: Plumb orchestrator config into the sub-workflow state.
        config = state.get("config", {})
        stage_cfg = config.get("stages", {}).get("lld", {})
        gate_enabled = bool(config.get("gates", {}).get("lld", False))

        # #1443: Revise-with-context. On retry, state carries the prior
        # attempt's draft and reviewer feedback so the drafter can iterate
        # instead of starting fresh.
        previous_draft_path = state.get("previous_lld_draft_path", "")
        previous_verdict_text = state.get("previous_lld_verdict_text", "")

        # #2245: this stage passed no config at all, so every orchestrated roll
        # took LangGraph's default of 25 super-steps by accident -- and a run
        # that spent its loops raised GraphRecursionError, which names no stage,
        # no loop and no document. The budget is derived from the loop costs and
        # the caps that bound them; exhausting it now halts with what consumed
        # it.
        from assemblyzero.workflows.requirements.step_budget import invoke_with_budget

        graph = create_requirements_graph()
        app = graph.compile()
        sub_result = invoke_with_budget(app, {
            "issue_number": issue_number,
            "workflow_type": "lld",
            "target_repo": state.get("target_repo", ""),
            # #1755: the LLD PR targets the integration branch captured at
            # pipeline start (attempt-branch model), not a hardcoded main.
            "base_branch": state.get("base_branch", ""),
            "assemblyzero_root": state.get("assemblyzero_root", ""),
            "config_drafter": stage_cfg.get("drafter", ""),
            "config_reviewer": stage_cfg.get("reviewer", ""),
            "config_effort": stage_cfg.get("effort", ""),
            # #3566: the run's model profile, so every seat in the stage
            # resolves under it; without one the seats fall to the legacy keys.
            **_profile_keys(state),
            "config_gates_draft": gate_enabled,
            "config_gates_verdict": gate_enabled,
            "config_mock_mode": mock_mode(state),
            "previous_draft_path": previous_draft_path,
            "previous_verdict_text": previous_verdict_text,
        }, stage="lld")

        # #4261: the requirements workflow writes the saved LLD path under
        # `final_lld_path` and its verdict under `lld_status`
        # (LLD_VERDICT_STATE_KEY). It previously read `final_verdict` /
        # `review_verdict`, neither of which is in RequirementsWorkflowState.
        lld_path = (
            sub_result.get("final_lld_path", "")
            or sub_result.get("lld_path", "")
        )

        # #1443: Capture this attempt's outputs onto orchestrator state so
        # the NEXT retry (if any) sees them as previous_*. We snapshot the
        # sub-workflow's current_verdict (actionable feedback) and the LLD
        # path so retry can revise rather than regenerate.
        state = dict(state)
        if lld_path:
            state["previous_lld_draft_path"] = lld_path
        # #1531: capture the LLD PR URL so the terminal cleanup stage can merge it
        # (landing the LLD + spec on target main per ADR 0221).
        lld_pr_url = sub_result.get("final_lld_pr_url", "")
        if lld_pr_url:
            state["lld_pr_url"] = lld_pr_url
        verdict_for_next = sub_result.get("current_verdict", "") or sub_result.get(
            "verdict_text", ""
        )
        if verdict_for_next:
            state["previous_lld_verdict_text"] = verdict_for_next
        state = OrchestrationState(**state)

        # #3740: an approved LLD that did not land exists only on this
        # machine's local branch. finalize reports the reason in commit_error;
        # before this, nothing read it and the stage passed on a design that
        # never left the machine. Not transient: the same inputs fail the same
        # way until the cause (usually AZ_MERGE_DRIVER) is fixed.
        landing_error = sub_result.get("commit_error", "")
        if landing_error and lld_path and Path(lld_path).is_file():
            result = _make_stage_result(
                status="failed",
                artifact_path=lld_path,
                error_message=f"LLD approved but not landed: {landing_error}",
                duration_seconds=time.monotonic() - start_time,
                attempts=1,
                transient=False,
            )
        elif lld_path and Path(lld_path).is_file():
            review_verdict = _extract_lld_verdict(sub_result)
            # #4602: any non-APPROVED verdict fails the LLD stage even when
            # the manual gate is off.
            if review_verdict.upper() == "APPROVED":
                result = _make_stage_result(
                    status="passed",
                    artifact_path=lld_path,
                    duration_seconds=time.monotonic() - start_time,
                    attempts=1,
                )
                # #2609: the artifact passed its gate. Settle it, so the next
                # launch reuses this ruling instead of re-deriving it.
                settle_stage(state, stage, lld_path, review_verdict)
            else:
                verdict_msg = (
                    f"LLD review verdict: {review_verdict}. "
                    "Manual intervention needed."
                )
                _stages_logger.error("%s", verdict_msg)
                print(f"ERROR: {verdict_msg}", file=sys.stderr)
                alert_operator(
                    what=f"verify LLD review verdict for issue #{issue_number}",
                    where="assemblyzero/workflows/orchestrator/stages.py run_lld_stage",
                    cause=verdict_msg,
                    consequence="failing LLD stage on non-APPROVED verdict",
                )
                result = _make_stage_result(
                    status="blocked" if gate_enabled else "failed",
                    artifact_path=lld_path,
                    error_message=verdict_msg,
                    duration_seconds=time.monotonic() - start_time,
                    attempts=1,
                    transient=False,
                )
        else:
            # #3750: never an empty reason. The sub-workflow carries
            # error_message as "" when it did not fail, so .get()'s default
            # never applied, and a reported LLD that is not on disk is named.
            error_msg = sub_result.get("error_message") or (
                f"LLD workflow reported {lld_path} but no file is there"
                if lld_path else
                "LLD workflow completed but no artifact produced"
            )
            result = _make_stage_result(
                status="failed",
                error_message=error_msg,
                duration_seconds=time.monotonic() - start_time,
                attempts=1,
                transient=_classify_halt_transience(sub_result),
            )
    except MissingLLDVerdictError as exc:
        cause = f"LLD stage error: {exc}"
        _stages_logger.error("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what=f"verify LLD review verdict for issue #{issue_number}",
            where="assemblyzero/workflows/orchestrator/stages.py run_lld_stage",
            cause=cause,
            consequence="LLD stage aborted because sub-graph returned no verdict",
        )
        raise
    except Exception as exc:
        cause = f"LLD stage error: {exc}"
        _stages_logger.exception("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what=f"run LLD stage for issue #{issue_number}",
            where="assemblyzero/workflows/orchestrator/stages.py run_lld_stage",
            cause=cause,
            consequence="LLD stage failed; routing to terminal halt",
        )
        result = _make_stage_result(
            status="failed",
            error_message=cause,
            duration_seconds=time.monotonic() - start_time,
            attempts=1,
            transient=False,
        )

    return update_stage_result(state, stage, result)


def _ride_spec_on_lld_pr(
    spec_path: str,
    target_repo: str,
    issue_number: int,
) -> bool:
    """Closes #1625 / #4602. Mirror the implementation spec into the existing
    ``{N}-lld`` worktree and commit + push it, so the spec rides the LLD PR.

    Logs ERROR, alerts operator, and raises RuntimeError on any failure
    (missing LLD worktree, path outside repo, git check-ignore error, git add,
    git commit, git push, or copy OSError). Returns True when landed or when
    the target repo explicitly gitignores the path (#2301).
    """
    if not target_repo or not spec_path:
        cause = (
            f"Cannot ride implementation spec on LLD PR for #{issue_number}: "
            f"target_repo={target_repo!r}, spec_path={spec_path!r}"
        )
        _stages_logger.error("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what=f"ride implementation spec onto LLD PR for issue #{issue_number}",
            where="assemblyzero/workflows/orchestrator/stages.py _ride_spec_on_lld_pr",
            cause=cause,
            consequence="failing spec stage because spec cannot be landed on LLD PR",
        )
        raise RuntimeError(cause)

    from assemblyzero.workflows.requirements.git_operations import (
        lld_worktree_path_for,
    )

    worktree = lld_worktree_path_for(target_repo, issue_number)
    if not worktree.is_dir():
        cause = (
            f"No LLD worktree at {worktree} for issue #{issue_number}; "
            "cannot land implementation spec on the LLD PR"
        )
        _stages_logger.error("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what=f"locate LLD worktree to ride spec for issue #{issue_number}",
            where="assemblyzero/workflows/orchestrator/stages.py _ride_spec_on_lld_pr",
            cause=cause,
            consequence="failing spec stage because spec cannot be landed",
        )
        raise RuntimeError(cause)

    src = Path(spec_path)
    try:
        rel = src.relative_to(Path(target_repo))
    except ValueError as exc:
        cause = (
            f"Implementation spec path {src} is not under target repo {target_repo}"
        )
        _stages_logger.error("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what=f"resolve relative spec path for issue #{issue_number}",
            where="assemblyzero/workflows/orchestrator/stages.py _ride_spec_on_lld_pr",
            cause=cause,
            consequence="failing spec stage because spec path is outside target repo",
        )
        raise RuntimeError(cause) from exc

    # #2301: ask the TARGET repo whether it wants this path tracked before
    # trying to add it. Only exit 0 (ignored) and exit 1 (not ignored) are
    # valid answers; any other exit code (e.g. 128) fails loudly (#4602).
    ignored = run_command(
        ["git", "check-ignore", "-q", str(rel)], cwd=str(worktree),
        capture_output=True, text=True,
    )
    if ignored.returncode not in (0, 1):
        stderr = (ignored.stderr or "").strip()
        cause = (
            f"git check-ignore failed for {rel.as_posix()} in {worktree} "
            f"(rc={ignored.returncode}): {stderr or 'no stderr'}"
        )
        _stages_logger.error("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what=f"check git ignore rules for spec {rel.as_posix()}",
            where="assemblyzero/workflows/orchestrator/stages.py _ride_spec_on_lld_pr",
            cause=cause,
            consequence="failing spec stage on git check-ignore error",
        )
        raise RuntimeError(cause)
    if ignored.returncode == 0:
        print(
            f"    [spec] {rel.as_posix()} is gitignored in this repo — not "
            f"riding it on the LLD PR. The spec stays on the working tree."
        )
        return True

    try:
        dst = worktree / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    except OSError as exc:
        cause = f"Failed to copy implementation spec {src} into LLD worktree {worktree}: {exc}"
        _stages_logger.exception("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what=f"copy implementation spec into LLD worktree for issue #{issue_number}",
            where="assemblyzero/workflows/orchestrator/stages.py _ride_spec_on_lld_pr",
            cause=cause,
            consequence="failing spec stage because spec copy failed",
        )
        raise RuntimeError(cause) from exc

    add = run_command(
        ["git", "add", str(rel)], cwd=str(worktree),
        capture_output=True, text=True,
    )
    if add.returncode != 0:
        stderr = (add.stderr or "").strip()
        cause = f"git add {rel} in LLD worktree {worktree} failed (rc={add.returncode}): {stderr or 'no stderr'}"
        _stages_logger.error("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what=f"git add implementation spec for issue #{issue_number}",
            where="assemblyzero/workflows/orchestrator/stages.py _ride_spec_on_lld_pr",
            cause=cause,
            consequence="failing spec stage because git add failed",
        )
        raise RuntimeError(cause)

    msg = (
        f"docs: add implementation spec for issue #{issue_number}\n\n"
        f"Ref #{issue_number}"
    )
    commit = run_command(
        ["git", "commit", "-m", msg], cwd=str(worktree),
        capture_output=True, text=True,
    )
    if commit.returncode != 0:
        detail = (commit.stderr or commit.stdout or "").strip()
        cause = f"git commit of spec in LLD worktree {worktree} failed (rc={commit.returncode}): {detail or 'no output'}"
        _stages_logger.error("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what=f"git commit implementation spec for issue #{issue_number}",
            where="assemblyzero/workflows/orchestrator/stages.py _ride_spec_on_lld_pr",
            cause=cause,
            consequence="failing spec stage because git commit failed",
        )
        raise RuntimeError(cause)

    push = run_command(
        ["git", "push"], cwd=str(worktree),
        capture_output=True, text=True,
    )
    if push.returncode != 0:
        stderr = (push.stderr or "").strip()
        cause = f"git push of spec in LLD worktree {worktree} failed (rc={push.returncode}): {stderr or 'no stderr'}"
        _stages_logger.error("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what=f"git push implementation spec to LLD PR for issue #{issue_number}",
            where="assemblyzero/workflows/orchestrator/stages.py _ride_spec_on_lld_pr",
            cause=cause,
            consequence="failing spec stage because spec push failed",
        )
        raise RuntimeError(cause)

    print(f"    [spec] implementation spec committed to the LLD PR (issue #{issue_number})")
    return True


def _record_spec_convergence_failure(
    target_repo: str,
    issue_number: int,
    sub_result: dict,
    elapsed: float,
    stage_cfg: dict,
) -> None:
    """One telemetry record when the spec stage burns its budget on REVISE (#2198, #4602).

    Logs ERROR, alerts operator, and raises on telemetry write failure.
    """
    if sub_result.get("review_verdict") != "REVISE":
        return

    try:
        from assemblyzero.speedrun.must_resolve import run_context
        from assemblyzero.speedrun.prompt_telemetry import (
            rankable_detail,
            record_failure,
        )

        detail = rankable_detail(
            sub_result.get("review_feedback", "")
            or sub_result.get("error_message", "")
        )
        if not detail:
            return

        run_id, _ = run_context()
        record_failure(
            target_repo or ".",
            stage="spec",
            check="reviewer-revise",
            detail=detail,
            issue=issue_number or None,
            drafter_model=stage_cfg.get("drafter", ""),
            run_id=run_id,
            duration_seconds=round(elapsed, 1),
        )
    except Exception as exc:
        cause = f"Spec convergence telemetry failed for issue #{issue_number}: {exc}"
        _stages_logger.exception("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what=f"record spec convergence telemetry for issue #{issue_number}",
            where="assemblyzero/workflows/orchestrator/stages.py _record_spec_convergence_failure",
            cause=cause,
            consequence="raising rather than losing spec convergence telemetry",
        )
        raise


def run_visual_stage(state: OrchestrationState) -> OrchestrationState:
    """The visual gate (#2518): the eyeball artifact before the spec spends.

    Applies only when the TARGET repo declares a visual gate
    (docs/design/visual-gate.json) naming this issue; every other roll skips
    in milliseconds. When it applies: render the contract, serve the picture
    on localhost, halt resumably for the operator's Approve / Reject /
    Modify. The console and the detached launcher log both carry the URL --
    run_gate prints it through this stage's stdout, which the launcher tees.

    Halts are non-transient by construction: every halt here is either the
    operator's own verb (Reject), a ruling contradiction awaiting the
    operator, or an unrenderable contract awaiting a doc fix -- none of which
    a blind retry can answer, and a retry would re-serve the page to nobody.
    """
    stage = "visual"
    issue_number = state["issue_number"]
    start_time = time.monotonic()
    target_repo = Path(state.get("target_repo", ""))

    from assemblyzero.visual_gate.config import gate_applies, load_gate_config

    try:
        gate_config = load_gate_config(target_repo)
    except (ValueError, json.JSONDecodeError) as exc:
        # Broken declaration fails the stage (non-transient) and routes to
        # terminal HALT (#2518; #4602).
        cause = (
            f"visual-gate declaration unreadable "
            f"(docs/design/visual-gate.json): {exc}"
        )
        _stages_logger.error("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        result = _make_stage_result(
            status="failed",
            error_message=cause,
            duration_seconds=time.monotonic() - start_time,
            attempts=1,
            transient=False,
        )
        return update_stage_result(state, stage, result)

    if not gate_applies(gate_config, issue_number):
        result = _make_stage_result(
            status="skipped",
            artifact_path="",
            error_message=(
                "no visual deliverable declared for this issue"
                if gate_config else "repo declares no visual gate"
            ),
            duration_seconds=time.monotonic() - start_time,
            attempts=0,
        )
        return update_stage_result(state, stage, result)

    from assemblyzero.visual_gate.gate import run_gate

    outcome = run_gate(
        target_repo, issue_number, gate_config, mock=mock_mode(state),
    )
    if outcome.status == "approved":
        result = _make_stage_result(
            status="passed",
            artifact_path=outcome.artifact_path,
            duration_seconds=time.monotonic() - start_time,
            attempts=1,
        )
        return update_stage_result(state, stage, result)

    result = _make_stage_result(
        status="failed",
        error_message=f"visual gate halted: {outcome.error}",
        duration_seconds=time.monotonic() - start_time,
        attempts=1,
        transient=False,
    )
    return update_stage_result(state, stage, result)


def run_spec_stage(state: OrchestrationState) -> OrchestrationState:
    """Execute implementation spec workflow.

    Checks for existing artifact first if skip_existing_spec is configured.
    """
    stage = "spec"
    issue_number = state["issue_number"]
    start_time = time.monotonic()

    # Check for existing artifact
    existing = detect_existing_artifacts(issue_number, state.get("target_repo", ""))
    skip, artifact_path = should_skip_stage(state, stage, existing)
    if skip and artifact_path:
        result = _make_stage_result(
            status="skipped",
            artifact_path=artifact_path,
            duration_seconds=time.monotonic() - start_time,
            attempts=0,
        )
        return update_stage_result(state, stage, result)

    try:
        from assemblyzero.workflows.implementation_spec.graph import (
            create_implementation_spec_graph as create_spec_graph,
        )
        from assemblyzero.workflows.requirements.audit import make_run_id

        lld_path = state.get("lld_path", "")
        target_repo = state.get("target_repo", "")
        # #1440: Plumb orchestrator config into the sub-workflow state.
        config = state.get("config", {})
        stage_cfg = config.get("stages", {}).get("spec", {})
        gate_enabled = bool(config.get("gates", {}).get("spec", False))

        # Closes #2250: the spec workflow persists drafts and verdicts only when
        # the caller hands it an audit_dir -- it is the one sub-workflow that
        # does not provision its own (requirements does it in load_input,
        # testing in load_lld). The standalone runner sets it; this stage did
        # not, so every orchestrated spec run -- which is every speedrun roll --
        # ended leaving nothing on disk to diagnose. run-issue7-082047 burned
        # three revision iterations and died at the cap; none of its four drafts
        # survives.
        #
        # Run-scoped for the same reason the LLD lineage is (#1467): generate_spec
        # recovers a draft by globbing *-spec-draft.md out of this directory, so
        # an unscoped dir would let a previous roll's draft be recovered into a
        # fresh run and skip the LLM call outright.
        # Lineage is diagnostic scaffolding, so provisioning it must never be
        # the reason a spec stage fails: an unwritable target repo would
        # otherwise be swallowed by the except below and read as a spec
        # failure. On any OSError this degrades to the old behaviour -- no
        # lineage -- and says so, rather than taking the run down with it.
        audit_dir_str = ""
        # is_dir() and not merely truthy: with no repo there, mkdir(parents=True)
        # would conjure the whole tree out of nothing at a path that is not a
        # checkout -- which on Windows means a fake target quietly materialises
        # a real directory off the drive root.
        if target_repo and Path(target_repo).is_dir():
            spec_lineage = (
                Path(target_repo)
                / "docs" / "lineage" / "active"
                / f"{issue_number}-implspec"
            )
            # make_run_id() is second-resolution and shared with the LLD
            # lineage, so two attempts inside one second would land in the same
            # directory -- the exact collision the scoping exists to prevent.
            # Claim the dir with exist_ok=False so the winner is decided by the
            # filesystem rather than by a check that can go stale.
            run_id = make_run_id()
            try:
                for attempt in range(100):
                    candidate = spec_lineage / (
                        run_id if attempt == 0 else f"{run_id}-{attempt}"
                    )
                    try:
                        candidate.mkdir(parents=True, exist_ok=False)
                        audit_dir_str = str(candidate)
                        break
                    except FileExistsError:
                        continue
            except OSError as exc:
                cause = f"Spec stage: could not create lineage dir under {spec_lineage}: {exc}"
                _stages_logger.exception("%s", cause)
                print(f"ERROR: {cause}", file=sys.stderr)
                alert_operator(
                    what=f"create spec lineage directory under {spec_lineage}",
                    where="assemblyzero/workflows/orchestrator/stages.py run_spec_stage",
                    cause=cause,
                    consequence="failing spec stage rather than running without audit_dir",
                )
                raise RuntimeError(cause) from exc
            if not audit_dir_str:
                cause = (
                    f"Spec stage: all 100 candidate lineage directory names for "
                    f"run_id={run_id} already exist under {spec_lineage}"
                )
                _stages_logger.error("%s", cause)
                print(f"ERROR: {cause}", file=sys.stderr)
                alert_operator(
                    what=f"claim unique spec lineage directory under {spec_lineage}",
                    where="assemblyzero/workflows/orchestrator/stages.py run_spec_stage",
                    cause=cause,
                    consequence="failing spec stage rather than running without audit_dir",
                )
                raise RuntimeError(cause)

        # create_implementation_spec_graph already returns CompiledStateGraph
        # (see implementation_spec/graph.py:273 + line 370 `return graph.compile()`).
        # Calling .compile() again raises AttributeError. Use the returned
        # graph directly. Requirements + testing graph factories return the
        # uncompiled StateGraph and still need .compile() — those stages are
        # unchanged.
        # #2382: this stage passed no config at all, so it silently took
        # LangGraph's default of 25 super-steps. A converging review loop may
        # now run past the base cap, and without a derived budget it would hit
        # GraphRecursionError -- an error naming no stage, no loop and no
        # document -- instead of the halt that says which exit fired. Same
        # failure #2245 removed from the requirements graph.
        from assemblyzero.workflows.implementation_spec.spec_step_budget import (
            recursion_limit as spec_recursion_limit,
        )

        spec_max_iterations = int(stage_cfg.get("max_revisions", 3) or 3)

        # #2383: a resume used to restart at iteration 0 with a fresh draft,
        # discarding every round already paid for -- because each run claims a
        # NEW run-scoped lineage dir and generate_spec recovers a draft by
        # globbing the dir it was handed, which is empty. Seed the loop from the
        # last run instead: its final draft, its final verdict's outstanding
        # items, and every verdict it produced so #2382's convergence check is
        # not blind on the resumed round.
        #
        # Keyed on an actual resume. Whether resuming is appropriate was already
        # decided upstream -- resume_plan refuses a resume whose draft predates
        # an issue edit or binding-doc change, and --fresh skips planning
        # entirely; both express themselves as no --resume-from arriving here.
        seed = None
        if state.get("resumed_from") == "spec" and audit_dir_str:
            from assemblyzero.workflows.implementation_spec.lineage_seed import (
                describe as describe_seed,
            )
            from assemblyzero.workflows.implementation_spec.lineage_seed import (
                seed_from_lineage,
            )

            seed = seed_from_lineage(
                Path(audit_dir_str).parent, exclude=Path(audit_dir_str)
            )
            if seed:
                print(describe_seed(seed))
            else:
                lineage_root = Path(audit_dir_str).parent
                cause = (
                    f"Spec resume found no prior draft-and-verdict pair in "
                    f"lineage directory {lineage_root}"
                )
                _stages_logger.error("%s", cause)
                print(f"ERROR: {cause}", file=sys.stderr)
                alert_operator(
                    what=f"seed resumed spec stage for issue #{issue_number}",
                    where="assemblyzero/workflows/orchestrator/stages.py run_spec_stage",
                    cause=cause,
                    consequence="failing resumed spec stage rather than drawing fresh",
                )
                raise RuntimeError(cause)

        # #2516: the payload seeds the paid draft, the final verdict's items
        # (so the first regeneration starts from the reviewer's last word),
        # the full cross-grant feedback history for #2382's stagnation check
        # -- and a review counter at ZERO, per the #2514 ruling that each
        # explicit relaunch grants one fresh cap regime. Seeding the prior
        # grant's counter made the first resumed round illegal by
        # construction (iteration 10 > ceiling 9, run-issue331-102255).
        from assemblyzero.workflows.implementation_spec.lineage_seed import (
            resume_payload,
        )

        resumed_payload = resume_payload(seed) if seed else {}

        app = create_spec_graph()
        sub_result = app.invoke({
            **resumed_payload,
            "issue_number": issue_number,
            "lld_path": lld_path,
            "repo_root": target_repo,
            "assemblyzero_root": state.get("assemblyzero_root", ""),
            # #2250: without this the spec workflow's writes are all no-ops.
            "audit_dir": audit_dir_str,
            # #2033: the tree the implementation will actually be built on. The
            # checkout is on the default branch and mid-arc has none of the arc.
            "base_branch": state.get("base_branch", ""),
            "config_drafter": stage_cfg.get("drafter", ""),
            "config_reviewer": stage_cfg.get("reviewer", ""),
            "config_effort": stage_cfg.get("effort", ""),
            # #3566: the run's model profile, so every seat in the stage
            # resolves under it; without one the seats fall to the legacy keys.
            **_profile_keys(state),
            # #2288: was a hardcoded False, so the spec stage could not be
            # rehearsed and every change to it was first executed by the roll
            # it was meant to protect.
            "config_mock_mode": mock_mode(state),
            "human_gate_enabled": gate_enabled,
            "max_iterations": spec_max_iterations,
        }, config={"recursion_limit": spec_recursion_limit(spec_max_iterations)})

        spec_path = sub_result.get("spec_path", "")
        # #2297: the stage verdict is the workflow's OWN explicit status, not an
        # inference from an artifact existing. A cap-halted run was recorded as
        # `passed` because generate_spec wrote each draft's audit path into
        # `spec_path` and the file was really there -- so the roll proceeded to
        # impl on a spec that was never finalized, and the true failure was
        # buried five screens up. `halted` is authoritative and refuses the
        # stage even if an artifact is present.
        workflow_status = str(sub_result.get("workflow_status", ""))
        halted = workflow_status == "halted"
        if not halted and spec_path and Path(spec_path).is_file():
            # Closes #1625: the spec is a permanent artifact paired with the LLD;
            # ride it on the LLD PR so it lands on target main (ADR 0221). The
            # working-tree copy stays for the impl stage to read; the terminal
            # cleanup removes it after the LLD PR merges.
            # #2288: the spec is written either way -- that is the part a
            # rehearsal exercises. Riding it onto the LLD PR is a commit and a
            # push, so a mock run stops short of it.
            if mock_mode(state):
                print(
                    f"    [mock] spec written to {spec_path}; not committed "
                    f"and not pushed to the LLD PR."
                )
            else:
                ridden = _ride_spec_on_lld_pr(
                    spec_path=spec_path,
                    target_repo=state.get("target_repo", ""),
                    issue_number=issue_number,
                )
                if not ridden:
                    cause = (
                        f"Implementation spec {spec_path} did not land on the LLD PR "
                        f"for issue #{issue_number}"
                    )
                    _stages_logger.error("%s", cause)
                    print(f"ERROR: {cause}", file=sys.stderr)
                    alert_operator(
                        what=f"confirm implementation spec landed on LLD PR for issue #{issue_number}",
                        where="assemblyzero/workflows/orchestrator/stages.py run_spec_stage",
                        cause=cause,
                        consequence="failing spec stage because spec did not land",
                    )
                    raise RuntimeError(cause)
            result = _make_stage_result(
                status="passed",
                artifact_path=spec_path,
                duration_seconds=time.monotonic() - start_time,
                attempts=1,
                notes=_declared_fallthroughs(sub_result),
            )
            # #2609: the spec passed its gate. Its inputs include the upstream
            # settled LLD, so editing the LLD unsettles the spec derived from it.
            settle_stage(state, stage, spec_path)
        else:
            error_msg = sub_result.get("error_message", "")
            if not error_msg:
                error_msg = (
                    "Spec workflow halted before finalizing"
                    if halted
                    else "Spec workflow completed but no artifact produced"
                )
            elapsed = time.monotonic() - start_time
            _record_spec_convergence_failure(
                target_repo, issue_number, sub_result, elapsed, stage_cfg,
            )
            result = _make_stage_result(
                status="failed",
                error_message=error_msg,
                duration_seconds=elapsed,
                attempts=1,
                transient=_classify_halt_transience(sub_result),
            )
    except Exception as exc:
        cause = f"Spec stage error: {exc}"
        _stages_logger.exception("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what=f"run spec stage for issue #{issue_number}",
            where="assemblyzero/workflows/orchestrator/stages.py run_spec_stage",
            cause=cause,
            consequence="spec stage failed; routing to terminal halt",
        )
        result = _make_stage_result(
            status="failed",
            error_message=cause,
            duration_seconds=time.monotonic() - start_time,
            attempts=1,
            transient=False,
        )

    return update_stage_result(state, stage, result)


def _provision_impl_worktree(
    state: OrchestrationState, stage: str, worktree_path: Path, start_time: float,
) -> OrchestrationState | None:
    """Install the worktree's environment before the sub-workflow runs (#4238).

    #1904 provisions the worktree so tests run in the TARGET's environment
    rather than AssemblyZero's -- phase 3 of the boostgauge campaign passed on
    AssemblyZero's Pillow and phase 4 died on the target's psutil. #4238 adds
    `npm ci` beside `poetry install`, runs both outside the workflow's own
    virtualenv, and installs a worktree that was reused as well as one just
    cut: a resume, or a retry after a failed install, used to run on the tree
    as it was. The rules are `assemblyzero/workflows/provisioning.py`'s; a
    mock rehearsal plans the same installs and runs none of them.

    Returns None when the worktree is ready. A failed install is a failed
    stage, not a warning -- tests in the wrong environment are worse than no
    tests -- and it is not retried: the same install against the same lock
    fails the same way, so the run halts, and the halt alerts, the first time.
    """
    try:
        lines = provision_worktree(
            worktree_path, mock=mock_mode(state), run=run_command,
        )
    except ProvisioningError as exc:
        return _provisioning_failed(state, stage, exc, start_time)
    for line in lines:
        print(f"    {line}")
    return None


def _provisioning_failed(
    state: OrchestrationState, stage: str, exc: ProvisioningError, start_time: float,
) -> OrchestrationState:
    """The failed impl stage for an install that failed (#4238): an ERROR line
    now, and the error the HALT node alerts with. #1993: wrapped in
    update_stage_result, so `issue_number` survives to the state save."""
    print(f"    [ENV] ERROR: {exc}", file=sys.stderr)
    return update_stage_result(
        state,
        stage,
        _make_stage_result(
            status="failed",
            error_message=str(exc),
            duration_seconds=time.monotonic() - start_time,
            attempts=1,
            transient=False,
        ),
    )


class _LeftoverBranch(NamedTuple):
    """What a pre-existing pipeline branch holds, for #2310's decision.

    `absent` is the ordinary case and is neither reusable nor divergent, so
    the caller falls through to the normal `worktree add -b` path.
    """

    absent: bool
    reusable: bool
    divergent: bool
    unique_commits: int | None

    def describe_unique(self) -> str:
        if self.unique_commits is None:
            return "commits"
        return f"{self.unique_commits} commit(s)"


def _classify_leftover_branch(
    target_repo: str, branch_name: str, base_branch: str,
) -> _LeftoverBranch:
    """Decide whether an existing `branch_name` may be adopted by this roll.

    #2310: `git worktree add -b X` fails with a bare `fatal: a branch named
    'X' already exists` when a previous failed roll left the name standing.
    The measured case was pointer-identical to the base with zero unique
    commits -- a name squatting on the exact SHA the new run wanted, killing
    a roll for nothing. That case is safe to adopt. A branch holding commits
    of its own is NOT this roll's to reuse or delete, and gets a halt naming
    what it holds instead of an exit 255.

    Every git failure here resolves to "not reusable, not divergent", so an
    unreadable repo keeps the previous behaviour rather than inventing a new
    failure mode.
    """
    def _git(*args: str) -> subprocess.CompletedProcess:
        cmd = ["git"]
        if target_repo:
            cmd += ["-C", target_repo]
        return run_command(
            [*cmd, *args], check=False, capture_output=True, text=True,
        )

    show_ref = _git(
        "show-ref", "--verify", "--quiet", f"refs/heads/{branch_name}",
    )
    if show_ref.returncode == 1:
        return _LeftoverBranch(True, False, False, None)
    if show_ref.returncode != 0:
        stderr = (show_ref.stderr or "").strip()
        cause = (
            f"git show-ref failed for refs/heads/{branch_name} in {target_repo or '.'} "
            f"(rc={show_ref.returncode}): {stderr or 'no stderr'}"
        )
        _stages_logger.error("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        raise RuntimeError(cause)

    if not base_branch:
        # Nothing to compare against: cannot prove it is safe to adopt, and
        # cannot prove it diverges. Let git speak, as before.
        return _LeftoverBranch(False, False, False, None)

    counted = _git(
        "rev-list", "--count", f"{base_branch}..{branch_name}",
    )
    if counted.returncode != 0:
        stderr = (counted.stderr or "").strip()
        cause = (
            f"git rev-list --count {base_branch}..{branch_name} failed in "
            f"{target_repo or '.'} (rc={counted.returncode}): {stderr or 'no stderr'}"
        )
        _stages_logger.error("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        raise RuntimeError(cause)
    try:
        unique = int(counted.stdout.strip())
    except ValueError as exc:
        cause = (
            f"git rev-list --count {base_branch}..{branch_name} returned "
            f"unparseable output: {counted.stdout!r}"
        )
        _stages_logger.exception("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        raise ValueError(cause) from exc

    return _LeftoverBranch(
        absent=False,
        reusable=unique == 0,
        divergent=unique > 0,
        unique_commits=unique,
    )


#: A graveyard branch holding one prior implementation attempt for one issue.
#: Anchored on both ends so `issue-4` never matches `issue-41`'s graves, and
#: so the hand-made names in a long-lived campaign repo -- `graveyard/arc1-issue-4`,
#: `graveyard/run11-roll10-issue-4` -- are not mistaken for the machinery's own
#: (#2845). The stamp is `_disposal_stamp()`'s, which sorts.
_GRAVEYARD_ATTEMPT = re.compile(r"^graveyard/issue-(\d+)-(\d{8}T\d{6}Z)$")


def _recoverable_attempt_branch(
    target_repo: str, issue_number: int, base_branch: str,
) -> tuple[str, int] | None:
    """The newest preserved attempt for #issue worth resuming from, or None.

    #2845: RESTORE removes the implementation worktree on every exit (#2005),
    so `verify_phases._restore_best`'s snapshot of the best iteration dies
    with it. What survives is the attempt branch, renamed under `graveyard/`
    by the #2310 disposal discipline. On boostgauge run 15 that branch held
    the whole 48-of-52-passing implementation -- eight files, 1,356 lines,
    across a post-scaffold and five post-impl checkpoints -- and the resume
    that followed carved a worktree from the base and implemented from zero,
    repaying two and a half hours of paid work for nothing.

    Two conditions, both measured, before an attempt is offered back:

    * `base_branch` is an ANCESTOR of it. That is what proves the attempt was
      cut from the base this run is rolling on. A grave from an earlier phase,
      or from before the base moved, fails the test and is left alone --
      resuming stale work is worse than an honest start from zero, so the
      unprovable case falls through to the ordinary path.
    * it carries commits the base does not. A grave with nothing unique has
      nothing to give back; `dispose_pipeline_branches` should not have made
      one, and if it did, it is not this function's to resurrect.

    Every git failure resolves to None, so an unreadable repo keeps the
    previous behaviour rather than inventing a new one.
    """
    if not base_branch:
        return None

    def _git(*args: str) -> subprocess.CompletedProcess:
        cmd = ["git"]
        if target_repo:
            cmd += ["-C", target_repo]
        return run_command(
            [*cmd, *args], check=False, capture_output=True, text=True,
        )

    listed = _git(
        "branch", "--list", "--format=%(refname:short)",
        f"graveyard/issue-{issue_number}-*",
    )
    if listed.returncode != 0:
        stderr = (listed.stderr or "").strip()
        cause = (
            f"git branch --list graveyard/issue-{issue_number}-* failed in "
            f"{target_repo or '.'} (rc={listed.returncode}): {stderr or 'no stderr'}"
        )
        _stages_logger.error("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        raise RuntimeError(cause)

    candidates: list[tuple[str, str]] = []
    for line in listed.stdout.splitlines():
        branch = line.strip()
        match = _GRAVEYARD_ATTEMPT.match(branch)
        # `--list` globs, so `issue-4-*` also matches `issue-41-...`. The
        # captured number is compared, never the glob's word.
        if match and int(match.group(1)) == issue_number:
            candidates.append((match.group(2), branch))

    # Newest disposal first: the stamp is UTC and fixed-width, so it sorts.
    for _stamp, branch in sorted(candidates, reverse=True):
        anc = _git("merge-base", "--is-ancestor", base_branch, branch)
        if anc.returncode == 1:
            continue
        if anc.returncode != 0:
            stderr = (anc.stderr or "").strip()
            cause = (
                f"git merge-base --is-ancestor {base_branch} {branch} failed "
                f"(rc={anc.returncode}): {stderr or 'no stderr'}"
            )
            _stages_logger.error("%s", cause)
            print(f"ERROR: {cause}", file=sys.stderr)
            raise RuntimeError(cause)
        counted = _git("rev-list", "--count", f"{base_branch}..{branch}")
        if counted.returncode != 0:
            stderr = (counted.stderr or "").strip()
            cause = (
                f"git rev-list --count {base_branch}..{branch} failed "
                f"(rc={counted.returncode}): {stderr or 'no stderr'}"
            )
            _stages_logger.error("%s", cause)
            print(f"ERROR: {cause}", file=sys.stderr)
            raise RuntimeError(cause)
        try:
            unique = int(counted.stdout.strip())
        except ValueError as exc:
            cause = (
                f"git rev-list --count {base_branch}..{branch} returned "
                f"unparseable output: {counted.stdout!r}"
            )
            _stages_logger.exception("%s", cause)
            print(f"ERROR: {cause}", file=sys.stderr)
            raise ValueError(cause) from exc
        if unique > 0:
            return branch, unique
    return None


class _MeasuredAttempt(NamedTuple):
    """The preserved checkpoint a resume should start from (#2867)."""

    branch: str          #: the grave that carries the checkpoint
    commit: str          #: the checkpoint commit itself
    commits: int         #: commits from the base to the checkpoint
    measurement: Measurement
    is_tip: bool         #: the checkpoint is the grave's tip
    is_newest: bool      #: ... and the grave is the newest resumable one

    @property
    def commit_ish(self) -> str:
        """What `git worktree add` starts from: the branch when the checkpoint
        is its tip (the readable form), else the commit."""
        return self.branch if self.is_tip else self.commit


def _best_measured_attempt(
    target_repo: str, issue_number: int, base_branch: str,
) -> _MeasuredAttempt | None:
    """The preserved checkpoint with the best N5 measurement, or None.

    #2867: `_recoverable_attempt_branch` takes the NEWEST grave, and after a
    degrading run the newest is the worst. boostgauge #4 on 2026-09-05
    preserved, in order, 44 of 47 passing at 91% (`a7a387e`), then 41 of 44
    (`d49f78a`), then 37 of 41 (`26b169b`) -- one chain, each grave the last
    plus one iteration -- and the next resume was going to start from the
    tail. Nothing compared them because nothing recorded the passing count
    where a resume could read it.

    N5 now notes its result on each checkpoint (`checkpoints.record_measurement`).
    Every grave the #2845 rules accept is walked, newest first; every commit it
    carries beyond the base is read for a note; the best score (most passing,
    then coverage) wins. A tie between two sightings of the same commit goes
    to the grave whose tip it is, so the log names the branch that ended
    there. A grave with no note contributes nothing, and when no grave carries
    one the answer is None and the caller resumes the newest, exactly as
    before -- the measurement is a preference the run can express, never a
    condition it must meet.
    """
    if not base_branch:
        return None

    def _git(*args: str) -> subprocess.CompletedProcess:
        cmd = ["git"]
        if target_repo:
            cmd += ["-C", target_repo]
        return run_command(
            [*cmd, *args], check=False, capture_output=True, text=True,
        )

    listed = _git(
        "branch", "--list", "--format=%(refname:short)",
        f"graveyard/issue-{issue_number}-*",
    )
    if listed.returncode != 0:
        stderr = (listed.stderr or "").strip()
        cause = (
            f"git branch --list graveyard/issue-{issue_number}-* failed in "
            f"{target_repo or '.'} (rc={listed.returncode}): {stderr or 'no stderr'}"
        )
        _stages_logger.error("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        raise RuntimeError(cause)
    candidates: list[tuple[str, str]] = []
    for line in listed.stdout.splitlines():
        branch = line.strip()
        match = _GRAVEYARD_ATTEMPT.match(branch)
        if match and int(match.group(1)) == issue_number:
            candidates.append((match.group(2), branch))

    best: _MeasuredAttempt | None = None
    newest_seen = False
    for _stamp, branch in sorted(candidates, reverse=True):
        anc = _git("merge-base", "--is-ancestor", base_branch, branch)
        if anc.returncode == 1:
            continue
        if anc.returncode != 0:
            stderr = (anc.stderr or "").strip()
            cause = (
                f"git merge-base --is-ancestor {base_branch} {branch} failed "
                f"(rc={anc.returncode}): {stderr or 'no stderr'}"
            )
            _stages_logger.error("%s", cause)
            print(f"ERROR: {cause}", file=sys.stderr)
            raise RuntimeError(cause)
        chain = _git("rev-list", f"{base_branch}..{branch}")
        if chain.returncode != 0:
            stderr = (chain.stderr or "").strip()
            cause = (
                f"git rev-list {base_branch}..{branch} failed "
                f"(rc={chain.returncode}): {stderr or 'no stderr'}"
            )
            _stages_logger.error("%s", cause)
            print(f"ERROR: {cause}", file=sys.stderr)
            raise RuntimeError(cause)
        shas = [s.strip() for s in chain.stdout.splitlines() if s.strip()]
        if not shas:
            continue
        # This is the first grave that passed the #2845 rules: the one the
        # newest-first fallback would resume from.
        is_newest_grave = not newest_seen
        newest_seen = True
        # rev-list is newest first, so the tip is shas[0] and the count from
        # the base to shas[i] is len(shas) - i.
        # #4296: read notes from the same repo _git() queried (cwd when empty).
        notes_repo = target_repo or "."
        for index, sha in enumerate(shas):
            measurement = read_measurement(notes_repo, sha)
            if measurement is None:
                continue
            found = _MeasuredAttempt(
                branch=branch, commit=sha, commits=len(shas) - index,
                measurement=measurement, is_tip=index == 0,
                is_newest=is_newest_grave and index == 0,
            )
            if (
                best is None
                or found.measurement.score > best.measurement.score
                or (found.commit == best.commit and found.is_tip and not best.is_tip)
            ):
                best = found
    return best


def run_impl_stage(state: OrchestrationState) -> OrchestrationState:
    """Execute implementation workflow (TDD).

    Ensures worktree exists or creates it via git worktree add.
    Runs implementation workflow in the worktree.
    """
    stage = "impl"
    issue_number = state["issue_number"]
    start_time = time.monotonic()

    import subprocess

    target_repo = state.get("target_repo", "")
    assemblyzero_root = state.get("assemblyzero_root", "")
    worktree_path = worktree_path_for(issue_number, target_repo or None)
    branch_name = f"issue-{issue_number}"
    # #2845: set only when this entry carved the worktree from a preserved
    # attempt. Declared out here because a worktree that already exists skips
    # the creation block entirely and still reaches the sub-workflow invoke.
    recovered_branch = ""
    # #2860: a resume that finds its worktree already on disk is in the same
    # position as one that recovered it -- the code in it is the prior
    # attempt's, because a resume exists only after a prior attempt ran. Run
    # 18 (run-issue4-140813) took this path when the entry sweep could not
    # remove the previous worktree, entered the sub-workflow as a first
    # attempt, and the red phase refused the prior work as green-at-red in
    # three seconds. The signal is "this is a resume", not "this entry ran
    # `git worktree add`".
    reused_existing = (
        state.get("resumed_from") == "impl" and worktree_path.is_dir()
    )
    if reused_existing:
        print(
            f"    Reusing existing worktree {worktree_path} for the resume "
            f"(the previous attempt's tree; entering as a later attempt)"
        )

    try:
        # Ensure the worktree exists, carved from the TARGET repo (Issue #1374).
        # `git -C {target_repo}` makes the worktree belong to the target, not
        # the orchestrator's own cwd. Without target_repo we fall back to the
        # orchestrator's repo (AssemblyZero self-build).
        if not worktree_path.is_dir():
            add_cmd = ["git"]
            if target_repo:
                add_cmd += ["-C", target_repo]
            add_cmd += [
                "worktree", "add", "--relative-paths", str(worktree_path),
                "-b", branch_name,
            ]
            # #1960: name the base explicitly. `worktree add -b X <path>` with
            # no commit-ish branches from whatever the target repo happens to
            # be checked out on, so the content a roll starts from was decided
            # by ambient state — the same trap #1852/#1903 closed for
            # hand-driven branching. base_branch is already resolved upstream
            # (graph.py: the flag, else the target's current branch), so the
            # default behaviour is unchanged; what changes is that passing
            # --base-branch now controls the roll's CONTENT as well as the PR
            # target, and the resolved base is printed rather than implied.
            base_branch = state.get("base_branch", "")
            commit_ish = ""
            if base_branch and target_repo:
                # #2011: the pipeline merges on ORIGIN, so the worktree must
                # start from what origin holds. #3763: it used to fetch into the
                # LOCAL ref (`origin b:b`), which git refuses while the branch is
                # checked out in any worktree -- and a campaign's seed worktree
                # always holds it -- then only warned and cut from the stale
                # local ref. boostgauge #2 run-issue2-052813 built against an
                # August LLD that way. The remote-tracking ref is never refused,
                # so the worktree is cut from origin/<base>; a failed fetch fails
                # the stage rather than building from a ref that may be stale.
                sync = run_command(
                    ["git", "-C", target_repo, "fetch", "origin", base_branch],
                    check=False, capture_output=True, text=True,
                )
                if sync.returncode != 0:
                    detail = (sync.stderr or "").strip()[:200]
                    raise RuntimeError(
                        f"could not fetch origin/{base_branch} to cut the "
                        f"implementation worktree from: {detail}"
                    )
                commit_ish = f"origin/{base_branch}"
                print(f"    Base fetched: origin/{base_branch}")
            if not base_branch:
                try:
                    base_branch = current_branch(target_repo or ".")
                except (GitBranchError, OSError) as err:
                    cause = f"Base branch unresolved for {target_repo or '.'}: {err}"
                    _stages_logger.error("%s", cause)
                    print(f"ERROR: {cause}", file=sys.stderr)
                    raise RuntimeError(cause) from err
            if not base_branch:
                cause = (
                    f"Could not resolve a base branch for {target_repo or '.'}; "
                    "refusing to carve implementation worktree from unknown HEAD"
                )
                _stages_logger.error("%s", cause)
                print(f"ERROR: {cause}", file=sys.stderr)
                raise RuntimeError(cause)
            add_cmd.append(commit_ish or base_branch)
            print(f"    Worktree base: {commit_ish or base_branch}")

            if state.get("resumed_from") == "impl":
                # #2867: the best MEASURED checkpoint first; the newest grave
                # (#2845) only when no grave carries a measurement.
                best = _best_measured_attempt(
                    target_repo, issue_number, base_branch,
                )
                recovered = None if best else _recoverable_attempt_branch(
                    target_repo, issue_number, base_branch,
                )
                start_from = ""
                if best:
                    recovered_branch = best.branch
                    start_from = best.commit_ish
                    qualifier = (
                        "" if best.is_newest
                        else "; newer preserved attempts did not measure higher"
                    )
                    print(
                        f"    Resuming from preserved attempt {best.branch} "
                        f"at {best.commit[:7]} ({best.measurement.describe()}, "
                        f"{best.commits} commit(s) beyond {base_branch}; the "
                        f"best measured checkpoint{qualifier})"
                    )
                elif recovered:
                    recovered_branch, recovered_commits = recovered
                    start_from = recovered_branch
                    print(
                        f"    Resuming from preserved attempt "
                        f"{recovered_branch} ({recovered_commits} commit(s) "
                        f"beyond {base_branch})"
                    )
                if start_from:
                    if add_cmd and add_cmd[-1] in (base_branch, commit_ish):
                        add_cmd[-1] = start_from
                    else:
                        add_cmd.append(start_from)
                else:
                    cause = (
                        f"No preserved attempt for #{issue_number} is resumable "
                        f"from '{base_branch}' in {target_repo or '.'} "
                        "(checked graveyard/issue-* branches)"
                    )
                    _stages_logger.error("%s", cause)
                    print(f"ERROR: {cause}", file=sys.stderr)
                    raise RuntimeError(cause)

            leftover = _classify_leftover_branch(
                target_repo, branch_name, base_branch,
            )
            if leftover.divergent:
                raise RuntimeError(
                    f"branch '{branch_name}' already exists and carries "
                    f"{leftover.describe_unique()} not on "
                    f"'{base_branch or 'the base'}'. It is not this roll's to "
                    f"reuse or delete. Archive or inspect '{branch_name}' with "
                    f"tools/speedrun_archive.py and resolve it before relaunching "
                    f"(ADR-0217 Option G' was withdrawn on 2026-11-15)."
                )
            if leftover.reusable:
                if recovered_branch:
                    cause = (
                        f"Cannot resume preserved attempt {recovered_branch}: "
                        f"leftover branch '{branch_name}' is blocking worktree "
                        "creation. Preserve or free that branch before resuming."
                    )
                    _stages_logger.error("%s", cause)
                    print(f"ERROR: {cause}", file=sys.stderr)
                    raise RuntimeError(cause)
                print(
                    f"    Reusing leftover branch '{branch_name}' "
                    f"(pointer-identical to {base_branch or 'the base'})"
                )
                add_cmd = ["git"]
                if target_repo:
                    add_cmd += ["-C", target_repo]
                add_cmd += [
                    "worktree", "add", "--relative-paths", str(worktree_path),
                    branch_name,
                ]

            run_command(
                add_cmd,
                check=True,
                capture_output=True,
                text=True,
            )
            # #1780 pushed the branch here to set an upstream, so that
            # checkpoint pushes would work. #2339 removed it, because
            # checkpoints no longer push.
            #
            # The push was the first line of run-issue7-192332 and it was
            # rejected: origin/issue-7 was a stale remote branch from an
            # earlier run, diverged from the new local one. No upstream was
            # set, so all four [[CP:*]] checkpoints then failed the same way
            # and each printed git's four-line set-upstream advice into the
            # run log.
            #
            # The operator's ruling: checkpoints are local crash resilience
            # and do not push. The evidence for it is in that same incident.
            # Every checkpoint commit survived without ever reaching origin,
            # preserved on graveyard/issue-7-20260814T002812Z by the #2310
            # disposal discipline, and that local chain is the only reason
            # the post-mortem had anything to measure.
            #
            # Nothing here needs a remote, so nothing here reconciles one.
            # The pr stage pushes the branch, and that push is the run's
            # product; its own stale-remote reconcile landed in #2349.

        # #1904, #4238: the worktree's environment, whether this entry cut the
        # worktree or found it on disk, before the sub-workflow is built.
        failed = _provision_impl_worktree(state, stage, worktree_path, start_time)
        if failed is not None:
            return failed

        # Run implementation workflow
        from assemblyzero.workflows.testing.graph import (
            build_testing_workflow as create_impl_graph,
        )
        from assemblyzero.workflows.testing.state import DEFAULT_MAX_ITERATIONS

        # #2790: this stage spent no step budget, so its ceiling was
        # LangGraph's default of 10007 -- ten thousand super-steps, in a stage
        # where a super-step can be a model call, ending on an exception with
        # no gate key. The budget is derived from the stage's own caps.
        from assemblyzero.workflows.testing.step_budget import (
            recursion_limit as impl_recursion_limit,
        )

        # #1440: Plumb orchestrator config into the sub-workflow state.
        config = state.get("config", {})
        stage_cfg = config.get("stages", {}).get("impl", {})

        graph = create_impl_graph()
        app = graph.compile()
        # Closes #1504: testing workflow writes files to repo_root. Plumb
        # the worktree path here so generated implementation + tests land
        # on the issue-{N} branch. original_repo_root stays as target_repo
        # so load_lld.py's fallback (Issue #380) can find the LLD that
        # lives on target_repo's main.
        # #2847: every key below is a declared channel of TestingWorkflowState,
        # and tests/unit/test_impl_invoke_payload_is_declared.py holds it so.
        # LangGraph discards an undeclared key at the invoke boundary without
        # a word (#2018, #2679); three keys here were being discarded, one of
        # them the retry_mode #1941 and #2845 both depended on. `spec_path`
        # was one of the three and is gone: the schema never declared it and
        # no testing node reads it -- N0 finds the spec through `lld_path`
        # and its own search (#2848).
        sub_result = app.invoke({
            "issue_number": issue_number,
            "worktree_path": str(worktree_path),
            "repo_root": str(worktree_path),
            "original_repo_root": target_repo,
            # #4436: what N5 measures the run's changes from. A merge-base with
            # this branch answers the same on a fresh cut, on a worktree
            # carved from a preserved attempt, and on a seed branch.
            "base_branch": state.get("base_branch", ""),
            # Issue #1627: suppress the AZ-internal 907/908 c/p docs when building
            # an external repo (target differs from the AssemblyZero root).
            "skip_cp_docs": bool(assemblyzero_root) and target_repo != assemblyzero_root,
            "config_drafter": stage_cfg.get("drafter", ""),
            "config_reviewer": stage_cfg.get("reviewer", ""),
            "config_effort": stage_cfg.get("effort", ""),
            # #3566: the run's model profile, so every seat in the stage
            # resolves under it; without one the seats fall to the legacy keys.
            **_profile_keys(state),
            # #1941: RESUMED lets the runner reuse a prior attempt's files;
            # REGENERATED forbids it. Absent on a first attempt, which reuses
            # nothing because there is nothing to reuse.
            #
            # #2845: a worktree carved from a preserved attempt IS a later
            # attempt, and must say so, or the red phase reads the surviving
            # implementation as green-at-red and halts the stage as fatal --
            # `_implementation_already_exists` consults no other signal on a
            # sub-workflow entering fresh, with retry_mode empty and
            # iteration_count zero. The recovery would otherwise turn a
            # from-zero rebuild into a halt, which is worse than the defect
            # it fixes.
            "retry_mode": (
                RESUMED if (recovered_branch or reused_existing)
                else state.get("retry_mode", "")
            ),
            # #2344: seed the iteration cap explicitly. Left absent, each
            # reader fell back to its own inline default -- 5 in N5's progress
            # message, 3 in the router's decision -- so the run announced a
            # budget it did not have and a freeze's loop-back was dropped at 3
            # without a word.
            "max_iterations": DEFAULT_MAX_ITERATIONS,
            # #2849: `mock_mode` is the TESTING schema's field and the name all
            # nine of its readers ask for. `config_mock_mode` is the spec
            # workflow's field -- the spec invoke above sends it to a schema
            # that declares it. Sent here it was undeclared, dropped, and a
            # --mock rehearsal ran this stage's nodes for real.
            "mock_mode": mock_mode(state),
        }, config={"recursion_limit": impl_recursion_limit(DEFAULT_MAX_ITERATIONS)})

        error_msg = sub_result.get("error_message", "")
        # #1779: the completeness gate's verdict must survive to the stage
        # result. The gate's stagnation halt routes the sub-workflow to END
        # without setting error_message — run 6 shipped a PR of BLOCKED,
        # untested code under a 'completed successfully' banner. A BLOCK
        # verdict IS a failure: no PR is opened from unverified code; the
        # work-in-progress stays on the pushed branch and in the
        # implementation report for a resume.
        if not error_msg and sub_result.get("completeness_verdict") == "BLOCK":
            issues = sub_result.get("completeness_issues", [])
            issue_lines = "; ".join(
                str(i.get("message", i)) if isinstance(i, dict) else str(i)
                for i in issues[:5]
            )
            error_msg = (
                "Completeness gate BLOCK — implementation halted with "
                f"unresolved issues: {issue_lines or 'see implementation report'}"
            )
        # #2677: COMPLETION MUST BE AS EXPLICIT AS FAILURE.
        #
        # Every check below this line runs on a workflow that claimed completion;
        # a workflow that never reached N7 finalize must always report that
        # primary diagnosis and name the phases that never ran.
        if not error_msg and sub_result.get("workflow_status") != "completed":
            error_msg = (
                "Testing workflow ended without reaching N7 finalize, so the "
                "implementation stage did not pass. "
                + _phases_not_run(sub_result)
            )

        # #2344 / #4602: a verdict must be MEASURED, not inferred from silence.
        if not error_msg:
            unresolved = _unresolved_test_failures(sub_result)
            if unresolved is None:
                error_msg = (
                    "Implementation stage ended with no readable green-phase "
                    "measurement (previous_green_failures / full_suite_regressions "
                    "missing); refusing to mark stage passed."
                )
            elif unresolved:
                error_msg = (
                    f"Implementation stage ended with {unresolved} failing "
                    f"test(s) and no further revision available. The last "
                    f"green-phase measurement did not pass, so the stage did "
                    f"not pass."
                )

        # #2926: what N7.5 did travels to the pr stage, whose body says
        # whether the adversarial review ran and, if not, why. A skipped
        # review used to reach the run log and nothing else.
        from assemblyzero.workflows.testing.nodes.adversarial_node import (
            adversarial_summary,
        )

        state["adversarial_summary"] = adversarial_summary(sub_result)

        if not error_msg:
            result = _make_stage_result(
                status="passed",
                artifact_path=str(worktree_path),
                duration_seconds=time.monotonic() - start_time,
                attempts=1,
            )
        else:
            result = _make_stage_result(
                status="failed",
                artifact_path=str(worktree_path),
                error_message=error_msg,
                duration_seconds=time.monotonic() - start_time,
                attempts=1,
                transient=_classify_halt_transience(sub_result),
            )
    except subprocess.CalledProcessError as exc:
        # #1873: stderr alone is empty when the git child dies before it can
        # write (the machine-pressure spawn failures of #1872), which left
        # the run record saying only "Git worktree error: ". Carry the
        # command, the exit code, and both streams so a blank-stderr death
        # is still diagnosable from the log.
        detail = (exc.stderr or "").strip() or (exc.stdout or "").strip() or "no output"
        result = _make_stage_result(
            status="failed",
            error_message=(
                f"Git worktree error (exit {exc.returncode}): {detail[:400]} "
                f"[cmd: {' '.join(str(a) for a in exc.cmd) if isinstance(exc.cmd, (list, tuple)) else exc.cmd}]"
            ),
            duration_seconds=time.monotonic() - start_time,
            attempts=1,
        )
    except Exception as exc:
        cause = f"Implementation stage error: {exc}"
        _stages_logger.exception("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what=f"run implementation stage for issue #{issue_number}",
            where="assemblyzero/workflows/orchestrator/stages.py run_impl_stage",
            cause=cause,
            consequence="implementation stage failed; routing to terminal halt",
        )
        result = _make_stage_result(
            status="failed",
            error_message=cause,
            duration_seconds=time.monotonic() - start_time,
            attempts=1,
            transient=False,
        )

    return update_stage_result(state, stage, result)


#: #2346: a non-fast-forward rejection cannot change between attempts. Same
#: rule as #2298/#2337, pr-stage edition -- the remote's divergence is not
#: something re-running the push can resolve.
NON_FAST_FORWARD = "non-fast-forward"


def _reconcile_stale_remote_branch(worktree_path, branch: str) -> str:
    """Clear a same-name remote branch out of the push's way (#2346, #4602).

    Returns a description of what was done, or '' when the remote branch is
    absent or fast-forwardable. Raises RuntimeError on git fetch/rev-parse/push
    errors rather than silently returning ''.
    """
    def _git(*args: str):
        return run_command(
            ["git", *args], check=False, capture_output=True, text=True,
            cwd=worktree_path,
        )

    fetched = _git("fetch", "origin", branch)
    if fetched.returncode != 0:
        stderr = (fetched.stderr or "").strip()
        if "couldn't find remote ref" in stderr.lower():
            return ""
        cause = (
            f"git fetch origin {branch} failed in {worktree_path} "
            f"(rc={fetched.returncode}): {stderr or 'no stderr'}"
        )
        _stages_logger.error("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        raise RuntimeError(cause)

    remote_tip = _git("rev-parse", "FETCH_HEAD")
    if remote_tip.returncode != 0:
        stderr = (remote_tip.stderr or "").strip()
        cause = (
            f"git rev-parse FETCH_HEAD failed in {worktree_path} "
            f"(rc={remote_tip.returncode}): {stderr or 'no stderr'}"
        )
        _stages_logger.error("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        raise RuntimeError(cause)
    local_tip = _git("rev-parse", "HEAD")
    if local_tip.returncode != 0:
        stderr = (local_tip.stderr or "").strip()
        cause = (
            f"git rev-parse HEAD failed in {worktree_path} "
            f"(rc={local_tip.returncode}): {stderr or 'no stderr'}"
        )
        _stages_logger.error("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        raise RuntimeError(cause)
    local_sha = local_tip.stdout.strip()
    remote_sha = remote_tip.stdout.strip()
    if not remote_sha or remote_sha == local_sha:
        return ""

    if _git("merge-base", "--is-ancestor", remote_sha, "HEAD").returncode == 0:
        return ""  # fast-forwardable; the ordinary push handles it

    cause = (
        f"Remote branch origin/{branch} ({remote_sha[:12]}) has diverged from "
        f"local HEAD ({local_sha[:12]}); ADR-0217 Option G' was withdrawn on "
        f"2026-11-15 (#4797, #4883) so diverged remote branches are not parked "
        f"under graveyard/ and are never force-pushed. Inspect or archive "
        f"origin/{branch} before retrying."
    )
    _stages_logger.error("%s", cause)
    print(f"ERROR: {cause}", file=sys.stderr)
    alert_operator(
        what=f"reconcile diverged remote branch origin/{branch}",
        where="assemblyzero/workflows/orchestrator/stages.py _reconcile_stale_remote_branch",
        cause=cause,
        consequence="failing PR stage rather than parking under graveyard/ or force-pushing over diverged remote",
    )
    raise RuntimeError(cause)


def impl_pr_body_path(target_repo: str | Path, issue_number: int) -> Path:
    """Where the implementation PR's body is written for the driver's
    --body-file (#3717): under the target's gitignored data/, beside the LLD's,
    never in the worktree the driver removes."""
    return Path(target_repo) / "data" / "assemblyzero" / "pr-bodies" / f"impl-{issue_number}.md"


def run_pr_stage(state: OrchestrationState) -> OrchestrationState:
    """Land the implementation through the fleet merge driver (#3717).

    This machine's gh wrapper refuses `gh pr create` and `gh pr merge` from
    any process that is not the driver, so the stage hands the worktree and
    branch to `merge_driver.land`, which pushes, opens the PR, waits for the
    checks, merges, verifies the squash, removes the worktree and deletes the
    branch. The stage records the PR and the squash SHA it reports.

    The head branch is derived from the branch actually checked out in the
    worktree (not a hardcoded ``issue-{N}``); both the PR title and body carry
    ``Closes #N`` so the fleet pr-sentinel accepts the PR.
    """
    from assemblyzero.core import merge_driver
    stage = "pr"
    issue_number = state["issue_number"]
    start_time = time.monotonic()

    import subprocess

    try:
        worktree_path = state.get("worktree_path", "")
        if not worktree_path:
            result = _make_stage_result(
                status="failed",
                error_message="No worktree path available for PR creation",
                duration_seconds=time.monotonic() - start_time,
                attempts=1,
            )
            return update_stage_result(state, stage, result)

        # Derive the branch actually checked out in the worktree rather than
        # assuming `issue-{N}`: the worktree may have been created on a
        # differently-named branch (e.g. `{N}-short-desc`), and pushing or
        # opening the PR against the wrong branch breaks the run.
        branch_result = run_command(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            cwd=worktree_path,
        )
        branch = branch_result.stdout.strip()

        # #2346: a same-name branch left on origin by an earlier run makes this
        # push fail non-fast-forward, and run-issue7-231606 died there on the
        # first pr stage the campaign ever reached. #2310/#2324/#2325 taught
        # RESTORE this discipline for the LOCAL branch; origin never learned
        # it, so leftovers outlive every run and collide with the next.
        reconcile_note = _reconcile_stale_remote_branch(worktree_path, branch)
        if reconcile_note:
            print(f"    {reconcile_note}")

        # #3717: nothing is pushed here; the driver pushes.
        # pr-sentinel validates the PR *body* for `Closes #N`
        # (commit message / title alone are not sufficient); the universal rule
        # also requires `Closes #N` in the title. Without it the PR is marked
        # action_required/blocked and never reaches `mergeable_state: clean`.
        pr_title = f"Resolve issue via orchestrated implementation (Closes #{issue_number})"
        # #2926: the adversarial review's outcome is on the PR, where the
        # work is judged, and so is the reason when it did not run.
        from assemblyzero.workflows.testing.nodes.adversarial_node import (
            adversarial_summary,
        )

        pr_body = (
            f"Closes #{issue_number}\n\n"
            "Automated PR generated by the orchestration workflow.\n\n"
            + (state.get("adversarial_summary") or adversarial_summary({}))
        )
        # #1755 attempt-branch model: the PR base is the integration branch
        # captured at pipeline start. Older persisted states predate the
        # key — detect from the target repo then (its checkout is still on
        # the integration branch). Never silently fall back to main.
        base_branch = state.get("base_branch", "")
        if not base_branch:
            base_branch = current_branch(state.get("target_repo", "."))

        target_repo = state.get("target_repo", "") or worktree_path
        body_file = impl_pr_body_path(target_repo, issue_number)
        body_file.parent.mkdir(parents=True, exist_ok=True)
        body_file.write_text(pr_body, encoding="utf-8")

        landing = merge_driver.land(
            worktree=worktree_path, branch=branch, title=pr_title,
            body_file=body_file, issue=issue_number, base=base_branch,
        )
        pr_url = _pr_url_for(target_repo, landing)
        # #2011: record the implementation PR so cleanup can say what landed.
        # #3717: the driver merged it already; the squash is what cleanup checks.
        state["impl_pr_url"] = pr_url
        state["impl_squash_sha"] = landing.squash_sha
        print(f"    Implementation PR landed by the merge driver: {pr_url} (squash {landing.squash_sha})")
        result = _make_stage_result(
            status="passed",
            artifact_path=pr_url,
            duration_seconds=time.monotonic() - start_time,
            attempts=1,
            notes=[f"squash {landing.squash_sha} on {base_branch}"],
        )
    except merge_driver.MergeDriverError as exc:
        # Fails loud (#3767): the refusal becomes this stage's failed result,
        # carrying the driver's output. transient=False skips the retry, and
        # _route_after_stage sends a failed stage to "terminal", the HALT
        # node, which alerts. The driver's refusals are decisions, not
        # weather: another attempt with the same inputs gets the same answer.
        result = _make_stage_result(
            status="failed",
            error_message=f"PR landing error: {exc}",
            duration_seconds=time.monotonic() - start_time,
            attempts=1,
            transient=False,
        )
    except subprocess.CalledProcessError as exc:
        stderr = exc.stderr or ""
        # #2346: a rejected push is deterministic -- the remote's divergence
        # is not something another attempt can resolve. run-issue7-231606
        # spent three attempts on one, ten seconds apart. Reconciliation above
        # should now prevent it; this is the guard for when it cannot (a
        # protected ref, a permissions failure, a race with another push).
        deterministic = NON_FAST_FORWARD in stderr.lower()
        result = _make_stage_result(
            status="failed",
            error_message=f"PR creation error: {stderr}",
            duration_seconds=time.monotonic() - start_time,
            attempts=1,
            transient=False if deterministic else None,
        )
    except Exception as exc:
        cause = f"PR stage error: {exc}"
        _stages_logger.exception("%s", cause)
        print(f"ERROR: {cause}", file=sys.stderr)
        alert_operator(
            what=f"run PR stage for issue #{issue_number}",
            where="assemblyzero/workflows/orchestrator/stages.py run_pr_stage",
            cause=cause,
            consequence="PR stage failed; routing to terminal halt",
        )
        result = _make_stage_result(
            status="failed",
            error_message=cause,
            duration_seconds=time.monotonic() - start_time,
            attempts=1,
            transient=False,
        )

    return update_stage_result(state, stage, result)


def _pr_url_for(target_repo: str | Path, landing) -> str:
    """The PR's URL from what the merge driver reported (#3717)."""
    from assemblyzero.workflows.requirements.git_operations import _resolve_repo_arg

    repo_arg = _resolve_repo_arg(Path(target_repo))
    if landing.pr_number and repo_arg:
        return f"https://github.com/{repo_arg}/pull/{landing.pr_number}"
    return landing.pr_url


def _squash_on_base(target_repo: str, squash_sha: str, base: str, notes: list[str]) -> bool:
    """Is the squash the merge driver reported on ``origin/<base>``? (#3717)

    The driver merges and verifies; this is the orchestrator's own check that
    the code it is about to call landed actually reached the branch the next
    phase builds on. Nothing here merges, and nothing here calls gh.
    """
    if not (target_repo and squash_sha and base):
        notes.append(
            f"cannot verify the implementation landed: squash={squash_sha or '<none>'}, "
            f"base={base or '<none>'}"
        )
        return False
    fetch = run_command(
        ["git", "fetch", "origin", base], cwd=target_repo, capture_output=True, text=True,
    )
    if fetch.returncode != 0:
        notes.append(f"fetch of origin/{base} failed: {(fetch.stderr or '').strip()[:160]}")
        return False
    check = run_command(
        ["git", "merge-base", "--is-ancestor", squash_sha, f"origin/{base}"],
        cwd=target_repo, capture_output=True, text=True,
    )
    if check.returncode != 0:
        notes.append(f"squash {squash_sha} is not on origin/{base}")
        return False
    notes.append(f"squash {squash_sha} verified on origin/{base}")
    return True


def _delete_landed_working_copies(target_repo: str, issue_number: int, notes: list[str]) -> None:
    """Closes #1624. Delete the LLD + spec working-tree copies from the target after
    they have landed on main via the merged LLD PR. Scoped to the LLD and spec
    artifacts only — never ``lld-status.json`` or anything else.
    """
    base = Path(target_repo)
    patterns = [
        f"docs/lld/active/LLD-{issue_number:03d}.md",
        f"docs/lld/active/LLD-{issue_number:03d}-*.md",
        f"docs/lld/active/LLD-{issue_number}.md",
        f"docs/lld/active/LLD-{issue_number}-*.md",
        f"docs/lld/drafts/spec-{issue_number:04d}.md",
        f"docs/lld/drafts/spec-{issue_number:04d}-*.md",
        f"docs/lld/drafts/spec-{issue_number}.md",
        f"docs/lld/drafts/spec-{issue_number}-*.md",
    ]
    matched = set()
    for pat in patterns:
        matched.update(base.glob(pat))
    removed = []
    for p in sorted(matched):
        try:
            if p.is_file():
                p.unlink()
                removed.append(str(p.relative_to(base)))
        except OSError as exc:
            cause = f"could not delete landed working-tree copy {p}: {exc}"
            _stages_logger.exception("%s", cause)
            print(f"ERROR: {cause}", file=sys.stderr)
            alert_operator(
                what=f"delete landed working-tree copy {p}",
                where="assemblyzero/workflows/orchestrator/stages.py _delete_landed_working_copies",
                cause=cause,
                consequence="failing cleanup stage because landed working copy could not be deleted",
            )
            raise RuntimeError(cause) from exc
    if removed:
        notes.append(f"removed landed working-tree copies: {', '.join(removed)}")


def _is_squash_orphan_refusal(exc: Exception) -> bool:
    """True only when `git branch -d` refused because the branch is not fully merged (#4302)."""
    if not isinstance(exc, subprocess.CalledProcessError):
        return False
    return "not fully merged" in (exc.stderr or "").lower()


def _remove_orchestrator_worktrees(
    target_repo: str, issue_number: int, lld_merged: bool, notes: list[str],
) -> None:
    """Closes #1628 / #4298 / #4302 / #4602. Remove the LLD and impl worktrees the
    orchestrator created, reusing cleanup_helpers (plain ``git -C <repo> worktree remove``,
    no ``--force``; ``git -C <repo> branch -d``, never ``-D``). Logs ERROR, alerts
    operator, and raises loudly on any branch read, non-orphan branch delete, or
    worktree removal failure.
    """
    from assemblyzero.workflows.requirements.git_operations import lld_worktree_path_for
    from assemblyzero.workflows.testing.nodes.cleanup_helpers import (
        delete_local_branch,
        get_worktree_branch,
        remove_worktree,
    )

    repo_for_git = target_repo or "."

    def _remove_with_retry(path, attempts: int = 5, base_delay_s: float = 2.0) -> None:
        for i in range(attempts):
            try:
                remove_worktree(repo_for_git, path)
                return
            except Exception:
                if i == attempts - 1:
                    raise
                time.sleep(base_delay_s * (2 ** i))

    if target_repo:
        lld_wt = lld_worktree_path_for(target_repo, issue_number)
        if Path(lld_wt).is_dir():
            try:
                branch = get_worktree_branch(target_repo, lld_wt)
            except Exception as exc:
                cause = (
                    f"Failed to read LLD worktree branch for {lld_wt} "
                    f"(LLD branch was not checked): {type(exc).__name__}: {exc}"
                )
                notes.append(cause)
                _stages_logger.exception("%s", cause)
                print(f"ERROR: {cause}", file=sys.stderr)
                alert_operator(
                    what=f"read LLD worktree branch for {lld_wt}",
                    where="assemblyzero/workflows/orchestrator/stages.py _remove_orchestrator_worktrees",
                    cause=cause,
                    consequence="failing cleanup stage rather than skipping branch cleanup blind",
                )
                raise RuntimeError(cause) from exc
            try:
                _remove_with_retry(lld_wt)
                notes.append(f"removed LLD worktree {lld_wt}")
            except Exception as exc:
                cause = f"LLD worktree {lld_wt} not removed after retries: {exc}"
                notes.append(cause)
                _stages_logger.exception("%s", cause)
                print(f"ERROR: {cause}", file=sys.stderr)
                alert_operator(
                    what=f"remove LLD worktree {lld_wt}",
                    where="assemblyzero/workflows/orchestrator/stages.py _remove_orchestrator_worktrees",
                    cause=cause,
                    consequence="failing cleanup stage because LLD worktree remains",
                )
                raise RuntimeError(cause) from exc
            if lld_merged:
                if branch:
                    try:
                        delete_local_branch(target_repo, branch)
                    except Exception as exc:
                        if _is_squash_orphan_refusal(exc):
                            notes.append(
                                f"LLD branch -d left for /cleanup (squash orphan): {exc}"
                            )
                        else:
                            cause = (
                                f"Failed to delete LLD branch '{branch}': "
                                f"{type(exc).__name__}: {exc}"
                            )
                            notes.append(cause)
                            _stages_logger.exception("%s", cause)
                            print(f"ERROR: {cause}", file=sys.stderr)
                            alert_operator(
                                what=f"delete landed LLD branch '{branch}'",
                                where="assemblyzero/workflows/orchestrator/stages.py _remove_orchestrator_worktrees",
                                cause=cause,
                                consequence="failing cleanup stage because LLD branch deletion failed",
                            )
                            raise RuntimeError(cause) from exc
                else:
                    notes.append(
                        f"no branch found for LLD worktree {lld_wt}; "
                        "LLD branch deletion skipped"
                    )

    impl_wt = worktree_path_for(issue_number, target_repo or None)
    if Path(impl_wt).is_dir():
        try:
            _remove_with_retry(impl_wt)
            notes.append(f"removed impl worktree {impl_wt}")
        except Exception as exc:
            cause = f"impl worktree {impl_wt} not removed after retries: {exc}"
            notes.append(cause)
            _stages_logger.exception("%s", cause)
            print(f"ERROR: {cause}", file=sys.stderr)
            alert_operator(
                what=f"remove impl worktree {impl_wt}",
                where="assemblyzero/workflows/orchestrator/stages.py _remove_orchestrator_worktrees",
                cause=cause,
                consequence="failing cleanup stage because impl worktree remains",
            )
            raise RuntimeError(cause) from exc


def run_cleanup_stage(state: OrchestrationState) -> OrchestrationState:
    """Terminal stage (#1531 + #1624 + #1628 + #3717 + #4602): confirm both LLD
    and implementation landed, delete redundant working-tree copies, and remove
    orchestrator worktrees. Fails loudly on unconfirmed landings or cleanup errors.
    """
    stage = "cleanup"
    issue_number = state["issue_number"]
    start_time = time.monotonic()

    target_repo = state.get("target_repo", "")
    lld_pr_url = state.get("lld_pr_url", "")
    base_branch = state.get("base_branch", "")
    notes: list[str] = []
    failure_reasons: list[str] = []

    # #3717 / #4602: confirm LLD landing unless verified on base.
    lld_merged = bool(lld_pr_url)
    if not lld_merged:
        reason = "LLD PR landing cannot be confirmed (no lld_pr_url in state)"
        notes.append(reason)
        failure_reasons.append(reason)

    impl_pr_url = state.get("impl_pr_url", "")
    pr_stage = state.get("stage_results", {}).get("pr", {})
    pr_stage_produced = pr_stage.get("status") == "passed" and state.get("pr_url", "")
    if not impl_pr_url and pr_stage_produced:
        impl_pr_url = state.get("pr_url", "")
        notes.append(
            f"implementation PR URL was missing from state; recovered the pr "
            f"stage's own artifact ({impl_pr_url})"
        )

    impl_merged = False
    if impl_pr_url:
        impl_merged = _squash_on_base(
            target_repo, state.get("impl_squash_sha", ""), base_branch, notes,
        )
    elif pr_stage_produced:
        notes.append("the pr stage passed but no implementation PR can be found")
    else:
        notes.append("the pr stage produced no implementation PR — nothing to land")

    impl_landed = impl_merged or not (impl_pr_url or pr_stage_produced)
    if not impl_landed:
        failure_reasons.append(
            f"implementation PR is not confirmed on the attempt branch "
            f"({impl_pr_url or 'URL missing from state'}); the arc cannot "
            f"accumulate without it"
        )

    # #1624: only delete the working-tree copies once the content is safely on main.
    if lld_merged and target_repo:
        _delete_landed_working_copies(target_repo, issue_number, notes)

    # #1628 / #4302: remove the worktrees (LLD branch -d attempted only if its PR merged).
    worktree_alerted = False
    try:
        _remove_orchestrator_worktrees(target_repo, issue_number, lld_merged, notes)
    except RuntimeError as exc:
        failure_reasons.append(str(exc))
        worktree_alerted = True
        alert_operator(
            what=f"clean up worktrees for issue #{issue_number}",
            where="assemblyzero/workflows/orchestrator/stages.py run_cleanup_stage",
            cause=str(exc),
            consequence="cleanup stage failed; routing to terminal halt",
        )

    for note in notes:
        print(f"    [cleanup] {note}")

    landed = not failure_reasons
    error_message = "" if landed else "; ".join(failure_reasons)
    if not landed:
        _stages_logger.error("Cleanup stage failed for issue #%s: %s", issue_number, error_message)
        print(f"ERROR: Cleanup stage failed for issue #{issue_number}: {error_message}", file=sys.stderr)
        if not worktree_alerted:
            alert_operator(
                what=f"confirm landings in cleanup stage for issue #{issue_number}",
                where="assemblyzero/workflows/orchestrator/stages.py run_cleanup_stage",
                cause=error_message,
                consequence="cleanup stage failed; routing to terminal halt",
            )

    result = _make_stage_result(
        status="passed" if landed else "failed",
        error_message=error_message,
        artifact_path=impl_pr_url if impl_merged else (lld_pr_url if lld_merged else ""),
        duration_seconds=time.monotonic() - start_time,
        attempts=1,
    )
    return update_stage_result(state, stage, result)


# Map stage names to their runner functions
STAGE_RUNNERS: dict[str, callable] = {
    "triage": run_triage_stage,
    "lld": run_lld_stage,
    "visual": run_visual_stage,
    "spec": run_spec_stage,
    "impl": run_impl_stage,
    "pr": run_pr_stage,
    "cleanup": run_cleanup_stage,
}
