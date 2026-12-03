"""Finalize node for requirements workflow.

Updates GitHub issue with final draft, commits artifacts to git, and closes workflow.
For LLD workflows, saves LLD file with embedded review evidence.

Issue #513: First-pass acceptance rate tracking.

#3585 (ADR 0236): a finalize that cannot finish says so on standard error at
the point of failure, names what it was finishing, and sets ``error_message``,
which ``route_after_finalize`` sends to HALT, and HALT alerts the operator. A
missing audit trail stops the node before anything is filed or written, and an
LLD the reviewer did not approve is neither saved nor landed.
"""

from assemblyzero.utils.shell import run_command
import logging
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict

from assemblyzero.utils.git import GitBranchError, current_branch
from assemblyzero.workflows.requirements.audit import (
    embed_review_evidence,
    move_lineage_to_done,
    next_file_number,
    save_audit_file,
    update_lld_status,
)
from assemblyzero.workflows.testing.audit import log_workflow_execution
from ..git_operations import (
    GitOperationError,
    commit_and_pr,
    commit_and_push,
    lld_write_root,
    mock_output_root,
    setup_lld_worktree,
)
from assemblyzero.core.verdict_schema import (
    FinalizeQuestionsResult,
    scan_residual_questions,
)

logger = logging.getLogger(__name__)

# Constants
GH_TIMEOUT_SECONDS = 30


def _fail(message: str) -> str:
    """Say a finalize failure at ERROR, on stderr and in the log, and hand it
    back (#3585, ADR 0236 property 1).

    The caller puts the message in ``error_message``; ``route_after_finalize``
    sends it to HALT, which alerts the operator with it.
    """
    logger.error("[finalize] %s", message)
    print(f"ERROR [finalize] {message}", file=sys.stderr, flush=True)
    return message


def _halt(state: dict[str, Any], message: str) -> dict[str, Any]:
    """Set a loud ``error_message`` on ``state`` and return it, for HALT."""
    state["error_message"] = _fail(message)
    return state


def _audit_dir_problem(state: dict[str, Any], doing: str) -> str:
    """Why the run's audit directory cannot be written, or "" when it can.

    Every run's audit directory is made by N0 (``load_input``), so one that is
    unset or absent at N5 means the record of what finalize did would be lost.
    It used to be skipped without a word (#3510 stopped it writing into the
    cwd instead). #3585: it stops the node before ``doing`` happens.
    """
    audit_dir = str(state.get("audit_dir", "") or "")
    if not audit_dir:
        return (
            f"cannot {doing}: the run has no audit_dir, so what finalize did "
            f"could not be recorded in its lineage"
        )
    if not Path(audit_dir).is_dir():
        return (
            f"cannot {doing}: the audit_dir {audit_dir} does not exist, so what "
            f"finalize did could not be recorded in its lineage"
        )
    return ""


def cleanup_todo_placeholders(content: str) -> str:
    """Clean up TODO placeholders in table cells.

    Issue #273: Claude sometimes puts TODO in table Status columns.
    Replace with "Open" to pass validation while preserving intent.

    Args:
        content: LLD content with potential TODO placeholders.

    Returns:
        Content with | TODO | replaced by | Open |.
    """
    # Replace | TODO | with | Open | (case-insensitive)
    cleaned = re.sub(r"\|\s*TODO\s*\|", "| Open |", content, flags=re.IGNORECASE)
    return cleaned


def _parse_issue_content(draft: str) -> tuple:
    """Parse issue title and body from markdown draft.

    Expects draft in format:
    # Title Here

    Body content...

    Args:
        draft: Markdown draft content.

    Returns:
        Tuple of (title, body).
    """
    lines = draft.strip().split("\n")

    title = ""
    body_start = 0

    for i, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("# "):
            title = stripped[2:].strip()
            body_start = i + 1
            break

    # Skip blank lines after title
    while body_start < len(lines) and not lines[body_start].strip():
        body_start += 1

    body = "\n".join(lines[body_start:]).strip()

    return title, body


def _finalize_issue(state: Dict[str, Any]) -> Dict[str, Any]:
    """Finalize issue workflow by filing GitHub issue.

    Args:
        state: Workflow state containing current_draft, target_repo, etc.

    Returns:
        Updated state with issue_url, filed_issue_number; or error_message,
        which routes to HALT (#3585), naming the repo and what failed. A mock
        run files nothing: it never calls gh, says what it would have filed,
        and records that in the lineage, with no issue URL or number.
    """
    target_repo = Path(state.get("target_repo", "."))
    current_draft = state.get("current_draft", "")

    # #3585: checked before filing, so an issue is never filed with no
    # record of it in the run's lineage.
    problem = _audit_dir_problem(state, f"file the issue in {target_repo}")
    if problem:
        return {"error_message": _fail(problem)}
    audit_dir = Path(state["audit_dir"])

    # Parse title and body from draft
    title, body = _parse_issue_content(current_draft)

    if not title:
        return {"error_message": _fail(
            f"cannot file the issue in {target_repo}: the draft has no '# ' "
            f"title line ({len(current_draft)} characters, from "
            f"{state.get('current_draft_path') or 'current_draft'})"
        )}

    # #3585: a mock run is a rehearsal and files no real issue. It used to
    # run `gh issue create` like a real run, so `--type issue --mock` filed
    # one on GitHub. The outward step stops here, as the LLD landing does
    # (#2288); the draft and its lineage are still written.
    if state.get("config_mock_mode"):
        print(
            f"    [mock] would file issue '{title}' in {target_repo} "
            f"({len(body)} characters of body); gh not called, nothing filed."
        )
        file_num = next_file_number(audit_dir)
        save_audit_file(
            audit_dir, file_num, "final.md",
            f"# Issue NOT filed (mock run)\n\nWould file: {title}\n\n---\n\n{current_draft}",
        )
        return {"issue_url": "", "filed_issue_number": 0, "error_message": ""}

    # File issue using gh CLI
    try:
        result = run_command(
            ["gh", "issue", "create", "--title", title, "--body", body],
            capture_output=True,
            text=True,
            encoding="utf-8",  # Fix for Unicode handling on Windows
            timeout=GH_TIMEOUT_SECONDS,
            cwd=str(target_repo),
        )
    except subprocess.TimeoutExpired:
        return {"error_message": _fail(
            f"gh issue create timed out after {GH_TIMEOUT_SECONDS}s in "
            f"{target_repo} for '{title}'; whether the issue was filed is unknown"
        )}
    except FileNotFoundError as e:
        return {"error_message": _fail(
            f"cannot run gh issue create in {target_repo} for '{title}': "
            f"{type(e).__name__}: {e}"
        )}

    if result.returncode != 0:
        return {"error_message": _fail(
            f"Failed to create issue in {target_repo} for '{title}' (gh exit "
            f"{result.returncode}): {result.stderr.strip()}"
        )}

    issue_url = result.stdout.strip()

    # Format: https://github.com/owner/repo/issues/123. #3585: a URL without
    # a number used to file "successfully" as issue 0.
    number_text = issue_url.rsplit("/issues/", 1)[-1] if "/issues/" in issue_url else ""
    if not number_text.isdigit():
        return {"error_message": _fail(
            f"gh issue create in {target_repo} for '{title}' printed "
            f"{issue_url!r}, which is not an issue URL ending in its number; "
            f"the issue may be filed, but which one cannot be told"
        )}
    issue_number = int(number_text)

    file_num = next_file_number(audit_dir)
    final_content = f"# Issue Filed\n\nURL: {issue_url}\n\n---\n\n{current_draft}"
    save_audit_file(audit_dir, file_num, "final.md", final_content)

    return {
        "issue_url": issue_url,
        "filed_issue_number": issue_number,
        "error_message": "",
    }


def durable_lld_path(target_repo: Path | str, issue_number: int) -> Path:
    """Where the approved LLD survives its own landing (#3750).

    The merge driver lands the LLD and removes the LLD worktree, so the copy
    inside that worktree is gone the moment the landing succeeds. This copy is
    in the target's gitignored lineage, beside the spec's handoff copy
    (`<N>-implspec/`, #2311), and is what `final_lld_path` names afterwards.
    """
    return (
        Path(target_repo) / "docs" / "lineage" / "active"
        / f"{issue_number}-lld-handoff" / f"LLD-{issue_number:03d}.md"
    )


def _commit_and_push_files(state: Dict[str, Any]) -> Dict[str, Any]:
    """Commit and push created files to git.

    Args:
        state: Current workflow state with created_files list

    Returns:
        Updated state with commit_sha if successful
    """
    created_files = state.get("created_files", [])
    if not created_files:
        return state

    # #2288: mock mode swaps the model providers, and until now swapped nothing
    # else -- a rehearsal would still cut a branch and open a real LLD PR. A
    # rehearsal that leaves a PR behind is not one, so the outward half stops
    # here. The files are still written, which is what the rehearsal exercises.
    if state.get("config_mock_mode"):
        print(
            f"    [mock] {len(created_files)} file(s) written; no branch cut, "
            f"no PR opened."
        )
        return state

    workflow_type = state.get("workflow_type", "lld")
    target_repo = state.get("target_repo", ".")
    issue_number = state.get("issue_number")
    slug = state.get("slug")

    try:
        if workflow_type == "lld" and issue_number:
            # Closes #1459: LLD outputs flow through a per-issue worktree + PR
            # instead of a direct push to the operator's checkout. Mirrors the
            # impl stage's pattern at orchestrator/stages.py:493-532.
            #
            # #1754 attempt-branch model: the PR targets the integration
            # branch captured at invocation (base_branch state key). If a
            # caller predates that key (e.g. the orchestrator's partial
            # invoke dict), detect it from the target repo now — the
            # operator's checkout is still on the integration branch at
            # this point. Never silently fall back to main.
            base_branch = state.get("base_branch", "") or current_branch(
                target_repo
            )
            # #2684: cut from the arc, not HEAD. analyze_codebase normally cut it
            # already (and is reused here); this is the cut when it did not.
            worktree_path, branch_name = setup_lld_worktree(
                target_repo=target_repo, issue_number=issue_number,
                base_branch=base_branch,
            )
            # Mirror each created_file from the target_repo working tree into
            # the worktree at its same relative path so the commit captures
            # them on the LLD branch (rather than the operator's main).
            worktree_files = _mirror_to_worktree(
                created_files=created_files,
                target_repo=Path(target_repo),
                worktree_path=worktree_path,
            )
            commit_sha, pr_url = commit_and_pr(
                created_files=worktree_files,
                worktree_path=worktree_path,
                target_repo=target_repo,
                issue_number=issue_number,
                branch_name=branch_name,
                base_branch=base_branch,
            )
            if commit_sha:
                state["commit_sha"] = commit_sha
            if pr_url:
                state["final_lld_pr_url"] = pr_url
                # #3704: the driver opened, merged and cleaned up; the LLD is
                # on the base branch and the worktree and branch are gone.
                print(f"    LLD PR landed by the merge driver: {pr_url}")

            # #3750 / #4263: always check that the durable copy exists on disk
            # after landing, whatever the driver returned, and report a missing
            # PR URL as a failure naming what the driver returned.
            durable = durable_lld_path(target_repo, issue_number)
            durable_exists = durable.is_file()
            problems: list[str] = []
            if not pr_url:
                problems.append(
                    f"the merge driver returned no PR URL for issue #{issue_number} "
                    f"(returned commit_sha={commit_sha!r}, pr_url={pr_url!r})"
                )
            if not durable_exists:
                landed_ref = f" ({pr_url})" if pr_url else " (with no PR URL)"
                problems.append(
                    f"the LLD for issue #{issue_number} landed{landed_ref} "
                    f"but its durable copy {durable} is not on disk, so no "
                    f"copy of the landed LLD survives on this machine "
                    f"for the stages after it"
                )
            if problems:
                return _halt(state, "; ".join(problems))
            state["final_lld_path"] = str(durable)
        else:
            # Issue workflow remains on the legacy direct-push path.
            commit_sha = commit_and_push(
                created_files=created_files,
                workflow_type=workflow_type,
                target_repo=target_repo,
                issue_number=issue_number,
                slug=slug,
            )
            if commit_sha:
                state["commit_sha"] = commit_sha

    except (GitOperationError, GitBranchError) as e:
        # The files are already saved, but nothing landed. commit_error is
        # what the orchestrator's lld stage fails on (#3740); #3585 adds
        # error_message, so the graph halts and HALT alerts, where it used to
        # end at END with the reason printed only to stdout.
        # GitBranchError (#1754): base-branch detection failed (e.g.
        # detached HEAD) — refusing beats silently PRing against main.
        state["commit_error"] = str(e)
        subject = f"issue #{issue_number}" if issue_number else f"'{slug}'"
        return _halt(
            state,
            f"the {workflow_type} output for {subject} in {target_repo} was "
            f"saved but NOT LANDED: {type(e).__name__}: {e}",
        )

    return state


def _mirror_to_worktree(
    created_files: list[str],
    target_repo: Path,
    worktree_path: Path,
) -> list[str]:
    """Copy each file from its target_repo location into the worktree at the
    same relative path. Returns the worktree-relative absolute paths.

    Closes #1459. Files that aren't under target_repo are passed through
    untouched (caller-supplied absolute paths outside the repo are unusual
    but tolerated).
    """
    import shutil
    out: list[str] = []
    for f in created_files:
        src = Path(f)
        # #3510: N5 now writes into the worktree itself. Such a file is where
        # it belongs; resolved against the checkout it would be copied to
        # <worktree>/data/worktrees/<issue>-lld/..., a second copy of itself.
        if src.resolve().is_relative_to(Path(worktree_path).resolve()):
            out.append(str(src))
            continue
        try:
            rel = src.relative_to(target_repo)
        except ValueError:
            out.append(str(src))
            continue
        dst = worktree_path / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        out.append(str(dst))
    return out


def _detect_open_questions(content: str) -> FinalizeQuestionsResult:
    """Detect unresolved questions/TODOs in content.

    Standard 0028: finalize validates its own already-generated artifact —
    a deterministic document scan, not a parse of model output, and never
    a "fallback." (The LLD Section 2.4 defined this with an LLM call; the
    local-scan deviation predates this change and stands.)
    """
    return scan_residual_questions(content)


#: Review-node statuses that mean "nothing is outstanding", so finalize's
#: unchecked-box scan has nothing left to protect.
_SETTLED_STATUSES = frozenset({"RESOLVED", "NONE"})


def open_questions_settled(status: str) -> bool:
    """Whether the review node's status means no question is outstanding.

    #259 built this escape hatch for the reviewer-answered case and wired it
    to RESOLVED alone. But the review node reports NONE when its own detector
    finds no real questions, and that detector already filters
    none-placeholders -- so the template's "- [ ] None" scaffold produces
    NONE. The semantically-correct verdict "this draft asks nothing"
    therefore failed to suppress a form-based block, and in
    run-issue7-234943 an APPROVED draft died on the difference between
    "- [ ] None" and "None." (#2232).

    An absent or empty status is NOT settled: a path that never reviewed is
    never waved through. A draft carrying a real unchecked question cannot
    reach NONE either -- the review detector returns UNANSWERED or
    HUMAN_REQUIRED for those -- so widening this does not weaken the gate.
    """
    return status in _SETTLED_STATUSES


def validate_lld_final(content: str, open_questions_resolved: bool = False) -> list[str]:
    """Final structural checks before LLD finalization.

    Issue #235: Mechanical validation gate to catch structural issues
    before saving the final LLD.

    Issue #245: Only checks the 'Open Questions' section for unchecked items,
    ignoring Definition of Done and other sections.

    Issue #259: Skip open questions check if reviewer already resolved them.
    The review node sets open_questions_status="RESOLVED" when Gemini answers
    all questions in the verdict. We trust that determination rather than
    re-checking the draft (which hasn't been updated with the resolutions yet).

    Args:
        content: LLD content to validate.
        open_questions_resolved: If True, skip checking for unchecked open questions
            because the reviewer already resolved them in the verdict.

    Returns:
        List of error messages. Empty list if validation passes.

    Raises:
        ValueError: the content is empty or only whitespace (#3585). It used
            to return no errors, which is a pass, for an LLD never written.
    """
    errors = []

    if not content or not content.strip():
        raise ValueError(
            "the LLD to validate is empty, so it cannot be shown to pass "
            "finalize's checks"
        )

    # Check for unresolved open questions ONLY in the Open Questions section
    # Skip this check if reviewer already resolved them (Issue #259)
    if not open_questions_resolved:
        # Pattern: from "### Open Questions" or "## Open Questions"
        # until the next "##" header or end of document
        pattern = r"(?:^##?#?\s*Open Questions\s*\n)(.*?)(?=^##|\Z)"
        match = re.search(pattern, content, re.MULTILINE | re.DOTALL)

        if match:
            open_questions_section = match.group(1)
            # Closes #1470: strip fenced code blocks so example syntax inside
            # backticks (`- [ ]` as documentation, not as a real checkbox) does
            # not trip the regex.
            section_no_blocks = re.sub(
                r"```[\s\S]*?```", "", open_questions_section
            )
            # Closes #1476: also strip CommonMark indented code blocks
            # (any line beginning with 4 spaces) so example checkbox syntax
            # shown in indented documentation does not trip the regex either.
            section_no_blocks = re.sub(
                r"^ {4}.*$", "", section_no_blocks, flags=re.MULTILINE
            )
            if re.search(r"^- \[ \]", section_no_blocks, re.MULTILINE):
                errors.append("Unresolved open questions remain")

    # Issue #775: Use structured detection for questions/TODOs (REQ-1)
    if not open_questions_resolved:
        detection = _detect_open_questions(content)
        if detection["has_open_questions"]:
            # Preserve original issue message format for backward compatibility
            has_questions = any(q.endswith("?") for q in detection["questions"])
            has_todos = any("TODO" in q.upper() for q in detection["questions"])
            if has_questions:
                errors.append("Content contains unresolved questions (lines ending with ?)")
            if has_todos:
                errors.append("Content contains TODO markers")
    else:
        # When open_questions_resolved=True, still check for TODOs (original behavior)
        detection = _detect_open_questions(content)
        has_todos = any("TODO" in q.upper() for q in detection["questions"])
        if has_todos:
            errors.append("Content contains TODO markers")

    # Check for unresolved TODO in table cells
    if re.search(r"\|\s*TODO\s*\|", content):
        errors.append("Unresolved TODO in table cell")

    return errors


#: Hard ceiling on finalize repairs, independent of the iteration cap.
#:
#: Two is what a repair loop should try, not what happened to fit.
#:
#: #2233 set this to 2 for two reasons at once: two repairs cost 21 super-steps
#: and fit both callers' limits, and two is enough to decide. #2245 removed the
#: first reason -- the step budget is now derived from the loop costs and the
#: caps that bound them (assemblyzero/workflows/requirements/step_budget.py), so
#: a third repair fits comfortably and would raise this loop's own halt rather
#: than a nameless GraphRecursionError. A test pins that, so the value below is
#: a judgment about repairs and provably not a constraint about steps.
#:
#: The judgment stands on its own: the repair is surgical -- finalize names the
#: exact validation errors and hands them back -- so a defect that survives two
#: repairs of named errors is systematic, and a third attempt at the same
#: surgery buys a round trip rather than a different answer. That is the case
#: #2233 was filed about.
MAX_FINALIZE_REPAIRS = 2


def _finalize_repair_budget(state: Dict[str, Any]) -> int:
    """How many times finalize may hand a draft back for repair.

    #2233 said the iteration cap still bounds the loop, so this reads the
    workflow's own cap — then clamps it to what the graph's step budget can
    actually carry (see MAX_FINALIZE_REPAIRS). At least one repair is always
    allowed: a cap of zero would reproduce the defect.

    An absent cap is the workflow's default of 3. A cap that is not a whole
    number raises, naming it (#3585); it used to be read as 3.
    """
    raw = state.get("max_iterations", 3) or 3
    try:
        cap = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"max_iterations is {raw!r}, which is not a whole number, so "
            f"finalize cannot size its repair budget"
        ) from exc
    return max(1, min(cap, MAX_FINALIZE_REPAIRS))


def _request_finalize_repair(
    state: Dict[str, Any], validation_errors: list
) -> Dict[str, Any]:
    """Hand a blocked finalize back to the revision node, or stop trying.

    #2233: a finalize validation failure is a mechanical property of a
    finished, and usually APPROVED, document. Failing the stage here made the
    orchestrator regenerate the whole attempt, discarding every validated
    stage and re-rolling all of its variance. In run-issue7-234943 that cost a
    requirements gate, an initial draft, a mechanical-fix revision and a
    review, and arrived at the identical block, because the defect was
    systematic rather than draft-specific.

    So the errors become revision feedback instead of a stage failure. The
    router reads ``finalize_repair_pending``; N1 sees ``validation_errors``,
    takes the edit-script path (#2200) and repairs the named defects in place.
    ``error_message`` is deliberately left empty here — that is the channel
    the orchestrator reads to decide a stage failed, and this stage has not
    failed.

    Once the budget is spent the run stops with the errors named, because a
    repair loop that will not converge is a defect to diagnose rather than one
    to re-pay for.
    """
    error_msg = "BLOCKED: " + "; ".join(validation_errors)
    print(f"    VALIDATION: {error_msg}")

    repairs_done = state.get("finalize_repair_count", 0) or 0
    budget = _finalize_repair_budget(state)

    if repairs_done >= budget:
        state["finalize_repair_pending"] = False
        # #3864 routes this to HALT, which alerts.
        return _halt(
            state,
            f"[FINALIZE] {error_msg}. {repairs_done} repair revision(s) were "
            f"already spent on this draft and finalize still blocks, so the "
            f"loop stops rather than regenerating (#2233). The draft is "
            f"unchanged on disk; fix the named defect and relaunch to resume "
            f"from this stage.",
        )

    state["finalize_repair_count"] = repairs_done + 1
    state["finalize_repair_pending"] = True
    state["validation_errors"] = list(validation_errors)
    state["error_message"] = ""
    print(
        f"    [FINALIZE] Repair {repairs_done + 1}/{budget}: sending the named "
        f"errors back as revision feedback, not regenerating (#2233)"
    )
    return state


def _save_lld_file(state: Dict[str, Any]) -> Dict[str, Any]:
    """Save LLD file with embedded review evidence.

    For workflow_type="lld", saves the draft to docs/lld/active/ with
    the actual Gemini verdict embedded. Also updates lld-status.json tracking.

    Args:
        state: Workflow state with current_draft, lld_status, etc.

    Returns:
        Updated state with created_files populated, or with error_message
        (#3585), which routes to HALT. Every precondition is checked before
        anything is written: the issue number, the audit_dir, a draft, and a
        review status of APPROVED.
    """
    workflow_type = state.get("workflow_type", "lld")
    if workflow_type != "lld":
        return state

    target_repo = Path(state.get("target_repo", "."))
    issue_number = state.get("issue_number")
    current_draft = state.get("current_draft", "")
    lld_status = state.get("lld_status", "BLOCKED")
    verdict_count = state.get("verdict_count", 0)

    # Validate issue_number
    if not issue_number:
        return _halt(
            state,
            f"cannot save the LLD in {target_repo}: the state has no issue number",
        )

    problem = _audit_dir_problem(
        state, f"save the LLD for issue #{issue_number} in {target_repo}"
    )
    if problem:
        return _halt(state, problem)
    audit_dir = Path(state["audit_dir"])

    if not current_draft:
        # #3585: this returned with no error, and finalize logged "complete".
        return _halt(
            state,
            f"cannot save the LLD for issue #{issue_number} in {target_repo}: "
            f"there is no draft to finalize",
        )

    # #3585: an LLD the reviewer did not approve used to be saved (with its
    # durable copy, which a later rebuild restores first, #3764), logged
    # "complete" and quietly not landed. It reaches here when a gate sends a
    # non-APPROVED verdict on; it is neither saved nor landed.
    if lld_status != "APPROVED":
        return _halt(
            state,
            f"the LLD for issue #{issue_number} in {target_repo} has review "
            f"status {lld_status!r}, not APPROVED, so it is not saved or "
            f"landed; the draft stays at "
            f"{state.get('current_draft_path') or 'current_draft'}",
        )

    open_questions_status = state.get("open_questions_status", "")
    open_questions_resolved = open_questions_settled(open_questions_status)

    # Issue #273: Clean up TODO placeholders in table cells before validation
    current_draft = cleanup_todo_placeholders(current_draft)

    # Gate 2: Validate LLD structure before finalization (Issue #235)
    validation_errors = validate_lld_final(current_draft, open_questions_resolved)
    if validation_errors:
        # #2233: route to a surgical revision instead of failing the stage.
        return _request_finalize_repair(state, validation_errors)

    # Embed review evidence with ACTUAL verdict (not hardcoded APPROVED!)
    review_date = datetime.now().strftime("%Y-%m-%d")
    # #3565: the stamp names the reviewer seat this run resolved, not an
    # environment default that may never have reviewed anything.
    from assemblyzero.core.seats import resolve

    reviewer_seat = resolve(state, "requirements.review")
    lld_content = embed_review_evidence(
        current_draft,
        verdict=lld_status,  # Use actual verdict from Gemini review
        review_date=review_date,
        review_count=verdict_count,
        reviewer_model=reviewer_seat.resolved_model_id,
        reviewer_spec=reviewer_seat.spec,
    )

    # #3510: the LLD and lld-status.json go into the LLD worktree (a mock
    # run: the mock output root), never the operator's checkout. They used to
    # be written into the checkout and copied to the worktree, so every run
    # left them behind as uncommitted changes.
    try:
        write_root = lld_write_root(state)
    except GitOperationError as exc:
        # error_message routes finalize to HALT (#3864), which alerts; nothing
        # is written into the checkout in the worktree's place.
        return _halt(
            state,
            f"LLD for issue #{issue_number} not saved: the LLD worktree could "
            f"not be cut ({exc}). Refusing to write into the checkout "
            f"({target_repo}) instead (#3510).",
        )

    # Save to docs/lld/active/LLD-{issue_number}.md
    lld_dir = write_root / "docs" / "lld" / "active"
    lld_dir.mkdir(parents=True, exist_ok=True)
    lld_path = lld_dir / f"LLD-{issue_number:03d}.md"
    lld_path.write_text(lld_content, encoding="utf-8")

    # Output verification guard
    if not lld_path.exists():
        return _halt(
            state,
            f"the LLD for issue #{issue_number} was written to {lld_path} "
            f"and is not there",
        )

    print(f"    Saved LLD to: {lld_path}")
    print(f"    Final Status: {lld_status}")

    # Update lld-status.json tracking
    review_info = {
        "has_gemini_review": verdict_count > 0,
        "final_verdict": lld_status,
        "last_review_date": datetime.now(timezone.utc).isoformat(),
        "review_count": verdict_count,
    }
    # #3510: not on a mock run. The approval cache resolves to the target's
    # MAIN worktree whatever path it is handed (audit.lld_status_path, #1970),
    # so a mock run recorded a mock APPROVED verdict for a real issue number
    # in the target's real cache -- a rehearsal marking a real LLD approved.
    if state.get("config_mock_mode"):
        print("    [mock] approval cache (data/assemblyzero/lld-status.json) not updated")
    else:
        update_lld_status(
            issue_number=issue_number,
            lld_path=str(lld_path),
            review_info=review_info,
            target_repo=write_root,
        )
        print("    Updated lld-status.json tracking")

    # Add to created_files for commit
    created_files = list(state.get("created_files", []))
    created_files.append(str(lld_path))

    # Lineage files are workflow audit data, not project history. Target repos
    # should gitignore docs/lineage/ and keep the audit trail on-disk only.
    # Closes #1458 (superseded #241 which committed lineage to target main).

    # Add lld-status.json to commit (Issue #279: was missing, causing stale status)
    lld_status_path = write_root / "docs" / "lld" / "lld-status.json"
    if lld_status_path.exists():
        created_files.append(str(lld_status_path))

    state["created_files"] = created_files
    state["final_lld_path"] = str(lld_path)

    # #3750: the durable copy, written before the landing removes the worktree
    # this LLD was saved into. A mock run lands nothing and keeps no copy.
    if not state.get("config_mock_mode"):
        durable = durable_lld_path(target_repo, issue_number)
        try:
            durable.parent.mkdir(parents=True, exist_ok=True)
            durable.write_text(lld_content, encoding="utf-8")
            print(f"    Handoff copy (survives the landing): {durable}")
        except OSError as e:
            # #3767: fails loud. The durable copy is the first source a
            # rebuild restores from (#3764), so a run without it would let a
            # later stage fall back to an older copy. error_message routes
            # finalize to HALT (#3864), which alerts.
            return _halt(
                state,
                f"could not write the durable LLD copy {durable} for issue "
                f"#{issue_number} ({type(e).__name__}: {e}); the run stops "
                f"before landing so no later stage restores an older LLD (#3750).",
            )

    # Save to audit trail. #3510: `Path("")` is the current directory, which
    # always exists, so a state with no audit_dir wrote NNN-final.md into
    # wherever the process happened to be running. #3585: the audit_dir was
    # checked before anything was written, above.
    file_num = next_file_number(audit_dir)
    save_audit_file(audit_dir, file_num, "final.md", lld_content)

    return state


def _cleanup_source_idea(state: Dict[str, Any]) -> None:
    """Move source idea to ideas/done/ after successful issue creation.

    Issue #219: Ideas file not moved to done/ after issue creation.

    Args:
        state: Workflow state with source_idea, filed_issue_number, error_message.

    No declared idea is an answer, not a failure: a workflow started from a
    brief or an issue has nothing to move. A declared idea that is not on
    disk sets error_message (#3585), which routes to HALT: it used to return
    without a word, and the idea was never moved to done.
    """
    source_idea = state.get("source_idea", "")
    if not source_idea:
        return

    # Only cleanup on success (no error and issue was filed)
    if state.get("error_message"):
        return

    source_path = Path(source_idea)
    if not source_path.exists():
        state["error_message"] = _fail(
            f"the issue was filed ({state.get('issue_url', '')}) but its "
            f"source idea {source_path} is not on disk, so it cannot be moved "
            f"to ideas/done/"
        )
        return

    # Get issue number from filed_issue_number
    issue_number = state.get("filed_issue_number", 0)
    if not issue_number:
        return

    # Ensure ideas/done/ exists
    done_dir = source_path.parent.parent / "done"
    done_dir.mkdir(exist_ok=True)

    # Move with issue number prefix
    new_name = f"{issue_number}-{source_path.name}"
    dest_path = done_dir / new_name

    shutil.move(str(source_path), str(dest_path))
    print(f"  Moved idea to: {dest_path}")


def finalize(state: Dict[str, Any]) -> Dict[str, Any]:
    """Public interface for finalize node.

    Finalizes the issue (if applicable), saves LLD file (if LLD workflow),
    and commits artifacts to git.

    Args:
        state: Workflow state

    Returns:
        Updated state with finalization status
    """
    workflow_type = state.get("workflow_type", "lld")

    if workflow_type == "lld":
        # For LLD workflow: save LLD file with embedded review evidence
        state = _save_lld_file(state)
        # #2233: a blocked finalize is a repair request, not a finished stage.
        # Return before the completion log, the lineage move and the commit —
        # none of them describe what happened, and nothing was saved. The
        # graph sends this draft to the revision node next.
        if state.get("finalize_repair_pending"):
            return state
    else:
        # For issue workflow: post comment to GitHub issue
        # _finalize_issue returns only updates, merge them into state
        updates = _finalize_issue(state)
        state.update(updates)

    # Closes #1457: move-to-done runs BEFORE the commit. Previously the commit
    # captured lineage in active/ then this move relocated those files to done/,
    # leaving the working tree dirty after every successful workflow run. With
    # AZ #1458 (lineage no longer in created_files) the dirty-state was mostly
    # defused, but the order is still wrong: post-commit working-tree mutation
    # is incoherent. Moving first ensures that whatever lineage is committed —
    # if any — lives at its final on-disk location.
    if not state.get("error_message"):
        target_repo = Path(state.get("target_repo", "."))
        # #3510: a mock run's lineage lives under the mock output root, and
        # moves to done/ there; resolved against the checkout it would fall
        # through to the legacy branch and land in the checkout's docs/.
        lineage_root = (
            mock_output_root(target_repo, int(state.get("issue_number") or 0))
            if state.get("config_mock_mode") and workflow_type == "lld"
            else target_repo
        )
        # #3585: the move was skipped without a word when the audit_dir was
        # gone; the lineage then stayed in active/ and nothing landed it.
        problem = _audit_dir_problem(state, "move the run's lineage to done/")
        if problem:
            state["error_message"] = _fail(problem)
        else:
            move_lineage_to_done(Path(state["audit_dir"]), lineage_root)

    # For LLD workflow, commit only on APPROVED — REVISE / BLOCKED outputs
    # are not project history and must not land on target main (#1456).
    # #3585: _save_lld_file now sets error_message for a non-APPROVED LLD,
    # so the error check is the gate. Issue workflow commits unconditionally
    # (no per-verdict gate exists for that path).
    if not state.get("error_message"):
        state = _commit_and_push_files(state)

    # Cleanup source idea after successful issue creation. #3585: a mock run
    # filed nothing, so its idea stays where it is.
    if workflow_type == "issue" and not state.get("error_message"):
        if state.get("config_mock_mode"):
            print("    [mock] source idea not moved to ideas/done/: nothing was filed.")
        else:
            _cleanup_source_idea(state)

    # Issue #513: Log workflow completion with first-pass tracking. #3585:
    # last, so a landing or an idea move that fails is never logged complete.
    if not state.get("error_message"):
        verdict_count = state.get("verdict_count", 0)
        draft_count = state.get("draft_count", 0)
        lld_status = state.get("lld_status", "")
        target_repo = Path(state.get("target_repo", "."))
        issue_number = state.get("issue_number", 0)

        # First-pass = approved on the very first review (one draft, one verdict)
        first_pass = (
            verdict_count == 1
            and draft_count <= 1
            and lld_status == "APPROVED"
        )

        completion_details: Dict[str, Any] = {
            "first_pass": first_pass,
            "verdict_count": verdict_count,
            "draft_count": draft_count,
            "final_verdict": lld_status,
        }

        # Include cost info if available
        node_costs = state.get("node_costs")
        if node_costs:
            completion_details["total_cost_usd"] = round(
                sum(node_costs.values()), 6
            )
            completion_details["cost_by_node"] = {
                k: round(v, 6) for k, v in node_costs.items()
            }

        if state.get("final_lld_path"):
            completion_details["final_lld_path"] = state["final_lld_path"]

        log_workflow_execution(
            target_repo=target_repo,
            issue_number=issue_number,
            workflow_type=workflow_type,
            event="complete",
            details=completion_details,
        )

    return state