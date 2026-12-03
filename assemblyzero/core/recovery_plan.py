"""Recovery plan generation for halted workflows.

Issue #486: Halt-and-Plan pattern — self-babysitting workflows.

When a workflow halts (pre-flight failure, capacity exhaustion, stagnation,
budget exceeded), this module generates a structured recovery plan that:
1. Captures what went wrong and where
2. Classifies the error as transient or permanent
3. Saves full state for later resumption
4. Provides actionable advice and CLI resume commands
"""

import json
import re
import shlex
from dataclasses import dataclass, asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from assemblyzero.core.errors import FRAMEWORK_UNRESOLVED, GATE_THAT_BLOCKED


# Error types classified as transient (will resolve on their own)
TRANSIENT_ERROR_TYPES = frozenset({"capacity_exhausted", "quota_exhausted"})

#: Workflow name -> the tool that resumes it, relative to the AssemblyZero
#: checkout. Every path here is asserted to exist by
#: `test_resume_commands_resolve.py`; a path string in a dict has no way to be
#: wrong loudly, and two of these were wrong for an unknown length of time
#: (#2663).
#:
#: `orchestrator` names the RELAUNCH rather than `orchestrate.py` directly.
#: The two are not equivalent and the relaunch is the one to hand an operator:
#: `speedrun_roll` computes the resume stage itself (`resume_plan`, and #2206's
#: ruling that a failure halts for diagnosis and the relaunch resumes from the
#: failed stage), so the operator does not have to name a stage; and it is what
#: carries the child environment (#2662's `_child_env`), the kill watch and the
#: run log. `orchestrate.py --resume-from <stage>` is the inner call it makes.
#:
#: All four accept `--issue` and `--repo`, which is what
#: `build_resume_command` relies on.
RESUME_COMMANDS = {
    "requirements": "tools/run_requirements_workflow.py",
    "implementation_spec": "tools/run_implementation_spec_workflow.py",
    "testing": "tools/run_implement_from_lld.py",
    "orchestrator": "tools/speedrun_roll.py",
}

#: State keys that can name the repo the run was against, best first. The
#: orchestrator carries `target_repo`; sub-workflows carry the impl worktree in
#: `repo_root` and the real repo in `original_repo_root`, and a resume must be
#: pointed at the repo, never at a worktree that the halt may have removed.
_REPO_KEYS = ("target_repo", "original_repo_root", "repo_root")


def build_resume_command(workflow: str, issue_number: int, state: dict) -> str:
    """The one command that actually resumes this workflow (#2663).

    Every orchestrator halt used to print `poetry run python
    tools/run_orchestrator.py --issue N` -- a file that exists in neither
    AssemblyZero nor any target repo -- and `testing` named a second file that
    does not exist either. A halt is where an operator arrives with the least
    context and the most urgency, and the resume line is the whole recovery
    affordance; it is also the one line nobody exercises, because a halt
    diagnosed by an agent never has its command typed. So it can be wrong
    indefinitely, and it was.

    Returns a command naming a file that exists, or -- when the workflow is
    one this map does not know -- says so plainly. The old fallback invented
    `tools/run_<workflow>_workflow.py` for any unknown name, which is the same
    defect generalised: a guess that reads exactly like a fact.

    A brief run has no issue number (#4443). It resumes by its brief, through
    the one tool that takes one; `--issue 0` names nothing that can be resumed.
    """
    tool = RESUME_COMMANDS.get(workflow)
    if not tool:
        return (
            f"(no resume command is defined for workflow {workflow!r} -- "
            f"see AssemblyZero RESUME_COMMANDS)"
        )

    brief = str(state.get("brief_file") or "")
    if issue_number:
        parts = [f"poetry run python {tool}"]
        # #4475: the requirements tool refuses any line without --type.
        if workflow == "requirements":
            parts.append("--type lld")
        parts.append(f"--issue {issue_number}")
    elif brief and workflow == "requirements":
        parts = [
            f"poetry run python {tool}",
            "--type issue",
            f"--resume {shlex.quote(brief)}",
        ]
    else:
        return (
            f"(no resume command for this {workflow} run: it has neither an "
            f"issue number nor a brief)"
        )
    repo = next(
        (str(state.get(key)) for key in _REPO_KEYS if state.get(key)), ""
    )
    if repo:
        parts.append(f"--repo {repo}")
    # #4524: the implementation tool resumes only under --resume. Without it
    # the line clears the checkpoint and starts the run again from nothing.
    if workflow == "testing" and issue_number:
        parts.append("--resume")
    return " ".join(parts)


@dataclass
class RecoveryPlan:
    """Structured recovery plan — the output of every halt."""

    issue_number: int
    workflow: str
    stage: str
    error_type: str
    error_message: str
    is_transient: bool
    state_path: str
    cost_spent_usd: float
    cost_budget_usd: float
    halted_at: str
    resume_command: str
    earliest_retry: str
    recommendation: str
    #: What names this run's files (#4292): the issue number, or for a brief
    #: run, which has none, the brief's key. Empty means the issue number.
    run_key: str = ""

    def save(self, directory: Path) -> Path:
        """Save recovery plan as JSON to the specified directory.

        Args:
            directory: Target directory (created if needed).

        Returns:
            Path to the saved JSON file.
        """
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        filename = f"recovery-{self.run_key or self.issue_number}-{self.workflow}.json"
        plan_path = directory / filename
        with open(plan_path, "w", encoding="utf-8") as f:
            json.dump(asdict(self), f, indent=2)
        return plan_path

    #: How much of the reason the halt block shows before pointing at the plan.
    ERROR_LINE_LIMIT = 400

    def _error_line(self) -> str:
        """The real reason, first line first, bounded so the block stays a block.

        Falls back to the classification only when there is genuinely no
        message -- and says so in words, because a bare "unknown" is what
        #2299 was filed about.
        """
        message = (self.error_message or "").strip()
        if not message:
            return f"(no reason recorded; classified as '{self.error_type}')"
        head = message.splitlines()[0].strip()
        if len(head) > self.ERROR_LINE_LIMIT:
            head = head[: self.ERROR_LINE_LIMIT].rstrip() + "..."
        return head

    def print_summary(self) -> None:
        """Print a human-readable summary to stdout."""
        border = "=" * 60
        print(f"\n{border}")
        print("  HALT — Workflow stopped")
        print(f"{border}")
        if self.issue_number:
            print(f"  Issue:     #{self.issue_number}")
        else:
            print(f"  Brief:     {self.run_key}")
        print(f"  Workflow:  {self.workflow}")
        print(f"  Stage:     {self.stage}")
        # #2299: this line printed `error_type` -- the CLASSIFIER's bucket --
        # under a label that reads as the error itself. `classify_error`
        # returns "unknown" for anything it has no bucket for, and an
        # iteration-cap message is exactly that, so every cap halt announced
        # "Error: unknown" while the real reason sat two lines below in the
        # recommendation. The message was never missing; the field was showing
        # a different quantity than its label promised.
        print(f"  Error:     {self._error_line()}")
        print(f"  Class:     {self.error_type}")
        print(f"  Transient: {'Yes' if self.is_transient else 'No'}")
        if self.cost_spent_usd > 0:
            print(f"  Cost:      ${self.cost_spent_usd:.2f} / ${self.cost_budget_usd:.2f}")
        print(f"  Halted at: {self.halted_at}")
        if self.earliest_retry:
            print(f"  Retry at:  {self.earliest_retry}")
        print(f"\n  {self.recommendation}")
        print(f"\n  Resume: {self.resume_command}")
        print(f"{border}\n")


def generate_recovery_plan(
    issue_number: int,
    workflow: str,
    stage: str,
    error_type: str,
    error_message: str,
    state: dict,
    cost_spent_usd: float = 0.0,
    cost_budget_usd: float = 0.0,
    state_path: str = "",
    run_key: str = "",
) -> RecoveryPlan:
    """Smart factory — infers is_transient, builds resume_command, writes recommendation.

    Args:
        issue_number: The issue being processed.
        workflow: Workflow name (requirements, implementation_spec, testing, orchestrator).
        stage: Node name where the halt occurred.
        error_type: Classified error type string.
        error_message: Raw error message.
        state: Current workflow state dict (for context).
        cost_spent_usd: How much has been spent so far.
        cost_budget_usd: Total budget for this run.
        run_key: What names the run's files (#4292); empty for the issue number.

    Returns:
        Populated RecoveryPlan ready to save/print.
    """
    is_transient = error_type in TRANSIENT_ERROR_TYPES
    halted_at = datetime.now(timezone.utc).isoformat()

    resume_command = build_resume_command(workflow, issue_number, state)

    # Earliest retry for transient errors
    earliest_retry = ""
    if is_transient:
        if error_type == "capacity_exhausted":
            retry_at = datetime.now(timezone.utc) + timedelta(minutes=15)
        else:
            retry_at = datetime.now(timezone.utc) + timedelta(hours=1)
        earliest_retry = retry_at.isoformat()

    # Generate recommendation
    recommendation = _build_recommendation(
        error_type, error_message, workflow, state,
    )

    return RecoveryPlan(
        issue_number=issue_number,
        workflow=workflow,
        stage=stage,
        error_type=error_type,
        error_message=error_message,
        is_transient=is_transient,
        state_path=state_path,
        cost_spent_usd=cost_spent_usd,
        cost_budget_usd=cost_budget_usd,
        halted_at=halted_at,
        resume_command=resume_command,
        earliest_retry=earliest_retry,
        recommendation=recommendation,
        run_key=run_key,
    )


def _never_passed(error_message: str) -> bool:
    """True when the halt message reports 0 tests passing out of N (#2321).

    Mechanically derived from the message the stagnation guard already
    writes, so this needs no new plumbing and cannot disagree with the
    number the operator is reading two lines above it.
    """
    match = re.search(r"\b0\s*/\s*(\d+)\s+passed", error_message)
    return bool(match) and int(match.group(1)) > 0


def _build_recommendation(
    error_type: str,
    error_message: str,
    workflow: str,
    state: dict[str, Any] | None = None,
) -> str:
    """Generate human-readable advice based on error type."""
    # #2546: a zero-collection halt names its own cause, whatever class the
    # classifier assigned it — the one wrong reading is the old stagnation
    # advice pointing at the LLD/spec, which run-issue331-235455 received
    # while the actual defect was one line in a generated conftest.
    if "collected 0 tests" in (error_message or ""):
        return (
            "Non-transient: pytest collected ZERO tests — the suite fails at "
            "collection/conftest load, so no coverage or pass count means "
            "anything. Fix the collection error named in the halt (typically "
            "an import or a conftest defect in the generated files); the LLD "
            "and spec are not implicated."
        )
    if error_type == "capacity_exhausted":
        return (
            "Transient error: Gemini is overloaded (503/529). "
            "Wait 15 minutes and retry."
        )
    elif error_type == "quota_exhausted":
        # #2441: this used to send the operator to
        # ~/.assemblyzero/gemini-rotation-state.json for reset times. That file
        # belonged to the API-key rotation retired in the agy migration
        # (#1595/#1605). #4291: never advise seating Claude (#3615).
        return (
            "Transient error: the Gemini subscription is out of quota. "
            "Wait for its limit to reset and retry."
        )
    elif error_type == "transport_missing":
        # #4290: missing agy binary is non-transient; waiting does not help.
        return (
            "Non-transient: the agy CLI is not installed where the client looks "
            "(~/.local/bin/agy, then PATH, on Linux; inside WSL on Windows). "
            "Install agy or put it on PATH before retrying — nothing is gained "
            "by waiting."
        )
    elif error_type == "transport_error":
        # #4290: transport probe failure (logged out, refused model, probe
        # raised, or empty answer) is non-transient transport breakage.
        return (
            "Non-transient: the agy transport preflight probe failed. "
            "Verify that agy is signed in and answering probes before retrying; "
            f"detail: {error_message[:300]}"
        )
    elif error_type == "stagnation":
        # #2321: this is the pipeline's last word before a human picks the run
        # up, and it used to aim at the two most expensive artifacts to
        # regenerate. On boostgauge #7 the LLD (282s) and spec (699s) were both
        # correct -- the spec's own tests pass against the implementation the
        # run discarded -- while the broken artifact was the 2s generated test
        # file, which the message never mentioned. Acting on it as written
        # would have burned another 16 minutes regenerating good documents.
        #
        # When no test has EVER passed, the suite is the first suspect: a suite
        # that cannot pass makes the loop unable to converge whatever the
        # implementation does. A partial-pass stagnation is a genuinely
        # different situation and keeps the original advice.
        if _never_passed(error_message):
            test_file = ""
            for candidate in (state or {}).get("test_files", []) or []:
                test_file = str(candidate)
                break
            where = f" Inspect {test_file}." if test_file else ""
            return (
                "Non-transient: no test has passed in any iteration. When the "
                "pass count never leaves zero, suspect the GENERATED TEST FILE "
                "before the LLD or spec — a suite that cannot pass makes the "
                f"implementation loop unable to converge.{where} Check whether "
                "its tests have real bodies, or are placeholders that fail "
                "unconditionally."
            )
        return (
            "Non-transient: Two consecutive iterations with same blocking issues. "
            "The LLD or spec likely needs manual editing before retry."
        )
    elif error_type == "budget":
        return (
            "Non-transient: Cost budget exceeded. "
            "Increase --budget or review why iterations are costly."
        )
    elif error_type == "auth":
        return (
            "Non-transient: Authentication failed. "
            "Check that agy is signed in to the subscription."
        )
    elif error_type == "requirements_unverified":
        # #2474: deliberately not filed as transient, even when a storm caused
        # it. A transient classification tells the launcher it may retry on
        # its own, and the point of this halt is that a human learns the
        # requirements were never checked before anything spends again.
        # #4485: a storm is named only when the detector reported one during
        # the gate's attempts. Otherwise the cause is in the answers, and this
        # text blamed a storm under a halt that printed `Transient: No`.
        if (state or {}).get("requirements_storm_seen"):
            cause = (
                "The storm detector reported a capacity storm during the "
                "attempts, and the gate waited it out across its backoff and "
                "still got nothing."
            )
        else:
            cause = (
                "The cause is in what came back: read the reason above, and "
                "the recorded answers where the halt says they are."
            )
        return (
            "Non-transient: the requirements gate never reached a verdict, so "
            "NOTHING about the issue text was checked -- this is not a clean "
            f"check and not a conflict (#2474). {cause} Re-run the gate on its "
            "own with tools/check_requirements.py --repo <repo> --issue <N>; "
            "relaunch the roll only once that returns a verdict."
        )
    elif error_type == "edit_script_rejected":
        # #4503: the halt used to say a relaunch resumes this stage. For the
        # LLD it drafts again from the start, and the line below says so.
        relaunch = (
            "There is no resume from this point: the command below drafts the "
            "LLD again from the start, and asks before it moves this lineage "
            "to its -n1 copy (--yes answers YES)."
            if workflow == "requirements" else
            "Run the command below to try the stage again."
        )
        return (
            "Non-transient: the drafter's revision could not be applied as "
            "SEARCH/REPLACE edits, and the prior draft is unchanged. "
            f"{relaunch} Reason: {error_message[:300]}"
        )
    elif error_type == "requirements_conflict":
        return (
            "Non-transient: the ISSUE's requirements contradict each other — "
            "no spec can satisfy both readings, so re-rolling burns tokens on "
            "an unwinnable draft (#1899/#1900). Read the named conflict in the "
            "error message, rule on the correct reading, edit the issue's "
            "acceptance criteria to say it, then re-run."
        )
    elif error_type == "iterations_exhausted":
        return (
            "Non-transient: the implementer spent its iterations and the "
            "suite still fails. Read the failure in the reason and the run's "
            f"last green-phase output before re-running: {error_message[:300]}"
        )
    elif error_type == "completeness_recurrence_under_pinning":
        # #4551: the cap message names the gate that blocked progress; the
        # recommendation repeats it, because a relaunch replays the same
        # draft into the same check and the same pinning.
        message = error_message or ""
        start = message.find(GATE_THAT_BLOCKED)
        ends = [
            at for at in (
                message.find(" NOTE", start), message.find(" Unfixed:", start),
            ) if at >= 0
        ]
        blocked = (
            message[start:min(ends) if ends else None].strip()
            if start >= 0 else f"{GATE_THAT_BLOCKED} not recorded in the halt."
        )
        return (
            "Non-transient: a completeness check drew the same complaint on "
            "every revision while pinning reverted revision content. "
            f"{blocked} Read the [PINNING] events and the complaint in the "
            "halt evidence before a relaunch: a relaunch puts the same draft "
            "in front of the same check."
        )
    elif error_type == "framework_unresolved":
        # #4555: N0's halt when it cannot say which runner tests a file the
        # spec names, or where. It was `unknown`.
        reason = (error_message or "").split(FRAMEWORK_UNRESOLVED, 1)[-1].strip()
        return (
            "Non-transient: N0 could not say which runner tests a file the "
            "spec names, or where it runs, so nothing was tested. If the path "
            "the reason names is right, its project must declare the runner "
            "(a config, a test script or the runner as a dependency) in a "
            "directory that holds it; if the path is wrong, the spec is the "
            "defect. A resume reads the same spec and tree and halts the same "
            f"way until one of them changes. Reason: {reason[:400]}"
        )
    else:
        return f"Workflow {workflow} halted: {error_message[:200]}"
