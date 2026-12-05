"""Main implementation orchestrator — the LangGraph node and retry logic.

Contains implement_code() (the N4 node entry point) and supporting functions.
"""

import subprocess
import sys
from pathlib import Path
from typing import Any

from assemblyzero.core import alert, retry_gate
from assemblyzero.core.gate_registry import advised
from assemblyzero.core.llm_provider import get_cumulative_cost
from assemblyzero.core.retry_mode import is_regeneration
from assemblyzero.workflows.testing.nodes.implementation.edit_script_fix import (
    EDIT_SCRIPT_CODE_SYSTEM_PROMPT,
    EditScriptOutcome,
    apply_code_edit_script,
    build_code_edit_script_draft_prompt,
    build_code_edit_script_prompt,
    failures_for_file,
    is_attributed,
    is_large_file,
    previous_attempt_section,
    response_is_a_regeneration,
    should_use_edit_script,
    type_declarations_for,
)
from assemblyzero.hooks.file_write_validator import path_advisory
from assemblyzero.telemetry import emit
from assemblyzero.utils.cost_tracker import accumulate_node_cost
from assemblyzero.utils.lld_path_enforcer import (
    build_implementation_prompt_section,
    detect_scaffolded_test_files,
    extract_paths_from_lld,
)
from assemblyzero.workflows.requirements.audit import get_repo_structure
from assemblyzero.workflows.testing.audit import (
    gate_log,
    get_repo_root,
    log_workflow_execution,
    next_file_number,
    save_audit_file,
)
from assemblyzero.workflows.testing.changed_lines import ChangedLinesError, run_base_commit
from assemblyzero.workflows.testing.circuit_breaker import record_iteration_cost
from assemblyzero.workflows.testing.framework_detector import TestFramework
from assemblyzero.workflows.testing.framework_ownership import (
    TestFileOwnershipError,
    owner_of,
    run_frameworks,
)
from assemblyzero.workflows.testing.state import TestingWorkflowState
from assemblyzero.workflows.testing.test_locations import (
    ProjectTestMatcher,
    TestLocationError,
    build_test_matcher,
)

from .claude_client import (
    ImplementationError,
    ProgressReporter,
    call_claude_for_file,
)
from .context import estimate_context_tokens
from .decline_routing import (
    decline_note,
    declines_outside_plan_text,
    exercised_sources,
    files_named,
    is_test_path,
)
from .keep_passing_tests import (
    keep_passing_tests_as_written,
    passing_test_ids,
    release_spec_twins,
)
from .unrequested_changes import spec_hunks, spec_subsection, unrequested_lines
from .parsers import (
    detect_summary_response,
    extract_code_block,
    final_newline_as_before,
    parse_batch_response,
    validate_code_response,
)
from .prompts import (
    MAX_FILE_RETRIES,
    build_batch_file_prompt,
    build_retry_prompt,
    build_single_file_prompt,
    build_stable_system_prompt,
)
from .routing import SMALL_SEAT, select_seat_for_file

# Issue #644: Prompt size cap for code generation (chars)
CODE_GEN_PROMPT_CAP = 60_000

#: #3058: the cap on the whole request, in characters: the stable system
#: prompt (LLD, tests, repo tree, paths, context; #643) plus the per-file
#: message. 600,000 is the 150,000-token figure at which implement_code
#: already warns "approaching limit", at four characters a token, so the
#: prune begins where the warning does and the 180,000-token halt (720,000
#: characters) stays above it. Not measured on a real request: the [PRUNE]
#: line prints the figures to read. CODE_GEN_PROMPT_CAP keeps its value
#: because edit_script_fix.LARGE_FILE_CHARS is half of it.
CODE_GEN_REQUEST_CAP = 600_000

# Issue #647: Maximum files per batch call
BATCH_SIZE = 5

#: #3056: the most files one plan may hold. A plan over it is a runaway and
#: stops N4 naming the files past the cap; a plan of exactly this many proceeds.
MAX_PLAN_FILES: int = 50

#: The module, as an alert's ``where`` names it.
_WHERE = "assemblyzero/workflows/testing/nodes/implementation/orchestrator.py"


def _patch_fallback(
    filepath: str, outcome: EditScriptOutcome, repo: str, issue: int | None,
) -> dict:
    """The alert record for an edit script N4 could not use (standard 0034).

    The fallback is designed: an implementation file is regenerated whole, a
    test file is left as it is (#2866). It is still a failure, and the
    operator is told which file, why, and which of the two happens.
    """
    cause = "; ".join(outcome.failures) or "no edit blocks in response"
    if outcome.blocks:
        cause = f"{outcome.blocks} edit block(s) in the response: {cause}"
    return {
        "what": f"the edit-script patch of {filepath} could not be used",
        "where": f"{_WHERE} try_edit_script_fix (testing workflow, N4)",
        "cause": cause,
        "consequence": (
            f"{filepath} is not patched this iteration: an implementation "
            f"file is regenerated whole, a test file is left as it is"
        ),
        "repo": repo,
        "issue": issue,
    }


def _read_or_stop(path: Path, purpose: str) -> str:
    """Read a file N4 needs, or stop N4 with the reason on stderr.

    Every file N4 reads feeds what comes next: the prompt, the shrink gate,
    the edit script, or the context the later files are generated against. A
    read that fails stops the stage (standard 0034): an ERROR line names the
    file and what it was for, and the exception propagates. The runner
    (``tools/run_implement_from_lld.py`` ``main``) alerts the operator on it.
    Before #3585 each of these reads fell back to an empty string.
    """
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        print(
            f"ERROR [N4] could not read {path} ({purpose}): "
            f"{type(exc).__name__}: {exc}. N4 stops: what it would build from "
            f"this file cannot be built without it.",
            file=sys.stderr, flush=True,
        )
        raise


#: How much of the failure the stall quotes (#4515).
_STALL_FAILURE_QUOTE_CHARS = 1500


def _nothing_changed(
    iteration: int, failure: str, declined: list[tuple[str, str]], issue_number: int,
    outside_plan: list[tuple[str, str]] = (),
) -> str:
    """What a revision that changed no file has to say (#4515, #4514).

    A real run reran an identical tree until its budget was gone, then said
    only that a test was still failing. The run goes on, because the iteration
    cap is what ends this loop and a model can answer differently on the next
    pass (#2723), but this is printed at once and the cap's halt quotes it. A
    failing test in the spec's suite gets a word of its own: this run cannot
    change that file, so the spec may be what has to change.
    """
    reasons = "; ".join(f"{path}: NO-EDIT: {why}" for path, why in declined)
    quoted = failure.strip()[:_STALL_FAILURE_QUOTE_CHARS]
    spec_suite = f"test_issue_{issue_number}.py"
    points_at_spec = (
        f" The failure names {spec_suite}, which the spec's Section 10 writes "
        f"and this run cannot change, so if that test is wrong the spec must "
        f"change."
        if issue_number and spec_suite in failure else ""
    )
    return (
        f"N4 changed no file on iteration {iteration}, so the next test run "
        f"will repeat this failure.{points_at_spec}"
        + (f" {reasons}." if reasons else "")
        + (f" {declines_outside_plan_text(outside_plan)}" if outside_plan else "")
        + f" The failure: {quoted}"
    )


def try_edit_script_fix(
    filepath: str,
    existing_content: str,
    failure_context: str,
    seat: str = "",
    system_prompt: str = "",
    audit_dir: Path | None = None,
    spec_excerpt: str = "",
    repo: str = "",
    issue: int | None = None,
    run_files: list[str] | None = None,
    repo_root: Path | None = None,
) -> EditScriptOutcome:
    """One attempt to fix `filepath` with an edit script instead of a rewrite.

    Deliberately makes ONE call and never retries. A malformed edit script is
    not a transport failure, and the fallback -- full regeneration, with its
    own retry budget -- is right there. Retrying the patch first would spend
    twice to reach the same place, which is the habit #2423 exists to break.

    Any failure at any step returns an outcome whose `code` is None, and the
    caller falls back. Each such failure alerts the operator first, naming
    the file, the cause, and ``repo`` and ``issue`` (standard 0034).
    """
    scoped = failures_for_file(failure_context, filepath, repo_root)
    prompt = build_code_edit_script_prompt(
        filepath=filepath,
        existing_content=existing_content,
        failure_context=scoped,
        spec_excerpt=spec_excerpt,
        run_files=run_files,
        type_declarations=type_declarations_for(filepath, scoped, repo_root),
    )

    try:
        outcome = run_edit_script(prompt, filepath, existing_content, seat, audit_dir)
    except Exception as exc:  # noqa: BLE001 - alerted; the fallback regenerates
        outcome = EditScriptOutcome(
            None, failures=[f"edit-script call failed: {type(exc).__name__}: {exc}"]
        )
        alert.alert_operator(**_patch_fallback(filepath, outcome, repo, issue))
        return outcome

    if outcome.code is None:
        # An API error, a whole file sent back, no blocks, blocks that do not
        # apply, or edits that empty the file (run_edit_script): the fallback
        # is taken here.
        alert.alert_operator(**_patch_fallback(filepath, outcome, repo, issue))
    return outcome


def run_edit_script(
    prompt: str,
    filepath: str,
    existing_content: str,
    seat: str = "",
    audit_dir: Path | None = None,
) -> EditScriptOutcome:
    """Send one edit-script prompt and apply the answer (#2407, #4683).

    A call that raises propagates, because its two callers mean different
    things by it: the fix path falls back to a rewrite
    (`try_edit_script_fix`), and a large file is retried and then stops
    (`edit_large_file`). Each catches it, and alerts in the handler. Every
    other failure is an outcome whose `code` is None and whose `failures` say
    why; the caller alerts on those too.
    """
    if audit_dir is not None and audit_dir.exists():
        save_audit_file(
            audit_dir, next_file_number(audit_dir),
            f"prompt-editscript-{filepath.replace('/', '-')}.md", prompt,
        )

    with ProgressReporter("Calling Claude (edit script)", interval=15):
        result = call_claude_for_file(
            prompt, file_path=filepath, seat=seat or None,
            # The stable system prompt describes whole-file output; a
            # patch engine needs the opposite instruction, and mixing them
            # is how a model ends up sending a file back.
            system_prompt=EDIT_SCRIPT_CODE_SYSTEM_PROMPT,
        )

    # #3036: the reply is (response, error, retryable); the verdict is not
    # used here (any error falls back), and a two-member reply is still read.
    if isinstance(result, tuple) and len(result) in (2, 3):
        response, api_error_raw = result[0], result[1]
    else:
        response, api_error_raw = result, ""
    if isinstance(api_error_raw, str) and api_error_raw:
        return EditScriptOutcome(None, failures=[f"API error: {api_error_raw}"])

    if audit_dir is not None and audit_dir.exists():
        save_audit_file(
            audit_dir, next_file_number(audit_dir),
            f"response-editscript-{filepath.replace('/', '-')}.md", response or "",
        )

    if response_is_a_regeneration(response or ""):
        return EditScriptOutcome(
            None, failures=["model returned a whole file instead of edit blocks"]
        )

    return apply_code_edit_script(response or "", existing_content)


def _large_file_failed(
    filepath: str, outcome: EditScriptOutcome, repo: str, issue: int | None,
    consequence: str,
) -> dict:
    """The alert record for a large file's edit script N4 could not use (#4683)."""
    return {
        "what": f"the edit script for the large file {filepath} could not be used",
        "where": f"{_WHERE} edit_large_file (testing workflow, N4)",
        "cause": "; ".join(outcome.failures) or "no edit blocks in response",
        "consequence": consequence,
        "repo": repo,
        "issue": issue,
    }


def edit_large_file(
    filepath: str,
    existing_content: str,
    failure_context: str,
    description: str = "",
    spec_text: str = "",
    seat: str = "",
    audit_dir: Path | None = None,
    repo: str = "",
    issue: int | None = None,
    run_files: list[str] | None = None,
    repo_root: Path | None = None,
    planned_paths: list[str] | None = None,
    leave_unchanged_on_failure: bool = False,
) -> EditScriptOutcome:
    """Change a large file by edit script, retried, and never rewritten whole (#4683).

    `is_large_file` decides which files come here. A first draft (no
    ``failure_context``) asks for the change the spec's Section 6 subsection
    describes for this file; a fix asks for the failures, as
    `try_edit_script_fix` does. The patched file must pass
    `validate_code_response` against the file it patches, so the size gate
    (#587), the syntax check and the schema-keyword check hold for it as they
    hold for a rewrite.

    An attempt that cannot be used is retried with its reason, up to
    MAX_FILE_RETRIES. There is no rewrite to fall back to: asked for a file
    this size, a model sends back a fragment, which the size gate refuses.
    When no attempt holds, a test file in a fix iteration
    (``leave_unchanged_on_failure``) is left as it is, as #2866 rules for every
    test file, and the operator is alerted. Any other file stops N4 with an
    ImplementationError that names every attempt's reason.
    """
    scoped = failures_for_file(failure_context, filepath, repo_root) if failure_context else ""
    section = spec_subsection(spec_text, filepath)
    reasons: list[str] = []
    for attempt in range(1, MAX_FILE_RETRIES + 1):
        previous = reasons[-1] if reasons else ""
        if failure_context:
            prompt = build_code_edit_script_prompt(
                filepath=filepath,
                existing_content=existing_content,
                failure_context=scoped,
                spec_excerpt=section,
                run_files=run_files,
                type_declarations=type_declarations_for(filepath, scoped, repo_root),
            )
            if previous:
                prompt += "\n\n" + previous_attempt_section(previous)
        else:
            prompt = build_code_edit_script_draft_prompt(
                filepath=filepath,
                existing_content=existing_content,
                description=description,
                spec_section=section,
                run_files=run_files,
                previous_failure=previous,
            )

        try:
            outcome = run_edit_script(prompt, filepath, existing_content, seat, audit_dir)
        except Exception as exc:  # noqa: BLE001 - alerted; retried, then stops below
            outcome = EditScriptOutcome(
                None, failures=[f"edit-script call failed: {type(exc).__name__}: {exc}"]
            )
            alert.alert_operator(**_large_file_failed(
                filepath, outcome, repo, issue,
                f"attempt {attempt} of {MAX_FILE_RETRIES} is lost; another is "
                f"made while any remain, and N4 stops when none holds (#4683)",
            ))

        if outcome.ok and outcome.no_edit is None:
            validation = validate_code_response(
                outcome.code, filepath, existing_content,
                repo_root=str(repo_root) if repo_root else "",
                planned_paths=planned_paths,
                spec_text=spec_text,
            )
            if isinstance(validation, tuple):
                valid, validation_error = validation
            else:
                valid = bool(validation)
                validation_error = "" if valid else "Unknown validation error"
            if not valid:
                outcome = EditScriptOutcome(
                    None, blocks=outcome.blocks,
                    failures=[f"Validation failed: {validation_error}"],
                )

        if outcome.ok:
            print(f"        {outcome.describe()} (large file, #4683)")
            return outcome
        reason = "; ".join(outcome.failures) or "no edit blocks in response"
        reasons.append(reason)
        print(
            f"        [LARGE-FILE {attempt}/{MAX_FILE_RETRIES}] edit script "
            f"not used: {reason[:200]}"
        )

    failed = EditScriptOutcome(None, failures=reasons)
    if leave_unchanged_on_failure:
        alert.alert_operator(**_large_file_failed(
            filepath, failed, repo, issue,
            f"{filepath} is left as it is this iteration: a test file is not "
            f"rewritten on a failed patch (#2866), and a file this large is "
            f"never rewritten (#4683)",
        ))
        return failed
    # #3055: repo_root, not the alert-name parameter `repo`, names the repo.
    emit("workflow.halt_and_plan", repo=str(repo_root) if repo_root else "", metadata={"filepath": filepath, "reason": "edit_script_failed"})
    raise ImplementationError(
        filepath=filepath,
        reason=(
            f"Edit script failed after {MAX_FILE_RETRIES} attempts on a file "
            f"too large to rewrite ({len(existing_content):,} characters, "
            f"#4683): "
            + " | ".join(f"attempt {n}: {r}" for n, r in enumerate(reasons, 1))
        ),
        response_preview=None,
    )


def generate_file_with_retry(
    filepath: str,
    base_prompt: str,
    audit_dir: Path | None = None,
    max_retries: int = MAX_FILE_RETRIES,
    pruned_prompt: str = "",
    existing_content: str = "",
    estimated_line_count: int = 0,
    is_test_scaffold: bool = False,
    system_prompt: str = "",
    repo_root: Path | None = None,
    planned_paths: list[str] | None = None,
    spec_text: str = "",
) -> tuple[str, bool]:
    """Generate code for a single file with retry on validation failure and model routing.

    Issue #309: Retry up to max_retries times on API or validation errors,
    including error context in subsequent prompts.

    Calls select_seat_for_file() to pick the coder seat (#3563), then delegates
    to call_claude_for_file(), which resolves it under the run profile.

    Args:
        filepath: Path to the file being generated (used for routing).
        base_prompt: The initial prompt for code generation.
        audit_dir: Optional directory for audit logs.
        max_retries: Maximum number of attempts (default: 3).
        pruned_prompt: Pruned prompt for retries (no completed_files context).
        existing_content: Existing file content for modify operations.
        estimated_line_count: Expected line count; 0 = unknown.
        is_test_scaffold: True when generating a test scaffold (N2 node).
        system_prompt: Stable system prompt for caching (Issue #643).

    Returns:
        Tuple of (generated_code, success_flag).

    Raises:
        ImplementationError: Only after exhausting all retry attempts.
    """
    last_error = ""
    prompt = base_prompt
    # #3055: the repo every event below names. Taken from the parameter, never
    # from the audit directory's depth below the repository.
    repo = str(repo_root) if repo_root else ""

    # Issue #641: Route scaffolding/boilerplate files to Haiku
    seat = select_seat_for_file(filepath, estimated_line_count, is_test_scaffold)

    for attempt in range(max_retries):
        attempt_num = attempt + 1  # 1-indexed for display

        # Build retry prompt if this isn't the first attempt
        if attempt > 0:
            prompt = build_retry_prompt(pruned_prompt or base_prompt, last_error, attempt_num)
            # #2547: causal wording. The old line printed the PREVIOUS
            # attempt's error under the NEW attempt's number, so
            # "[RETRY 2/2] Validation failed: ..." followed by silence read
            # as an exhausted validator the pipeline ignored — a reading the
            # #2546/#2547 investigation spent real time refuting. The line
            # now says whose error it is and what happens next; the outcome
            # is always printed too ([SUCCESS] on recovery, the
            # ImplementationError halt on exhaustion — never a silent
            # proceed).
            print(
                f"        [RETRY {attempt_num}/{max_retries}] attempt "
                f"{attempt_num - 1} failed ({last_error[:80]}...) -- retrying"
            )
            if attempt_num == 2:
                emit("retry.strike_one", repo=repo, metadata={"filepath": filepath, "error": last_error[:200]})

        # Save prompt to audit
        if audit_dir and audit_dir.exists():
            file_num = next_file_number(audit_dir)
            suffix = f"-retry{attempt_num}" if attempt > 0 else ""
            save_audit_file(
                audit_dir,
                file_num,
                f"prompt-{filepath.replace('/', '-')}{suffix}.md",
                prompt
            )

        # Call Claude (Issue #447: pass filepath for file-type-aware system prompt)
        # Issue #641: pass the routed seat (#3563)
        # Issue #643: pass stable system prompt for caching
        result = call_claude_for_file(prompt, file_path=filepath, seat=seat, system_prompt=system_prompt)

        # Unpack result — call_claude_for_file returns (response, error_str,
        # retryable) (#3036), but callers may mock with (response, error_str)
        # or (response, usage_dict); only treat str as error. An error that
        # arrives with no verdict is retried through the gate, as it was
        # before the verdict was a value.
        retryable = True
        if isinstance(result, tuple) and len(result) == 3:
            response, api_error_raw, retryable = result
        elif isinstance(result, tuple) and len(result) == 2:
            response, api_error_raw = result
        else:
            response, api_error_raw = result, ""

        # Only string values are error indicators; dicts (e.g. usage stats) are not
        api_error = api_error_raw if isinstance(api_error_raw, str) else ""

        # Check for API error
        if api_error:
            last_error = f"API error: {api_error}"
            # Issue #546: Non-retryable errors (auth, billing) skip retry loop.
            # #3036: the provider's verdict decides, never the error's text.
            if not retryable:
                emit("workflow.halt_and_plan", repo=repo, metadata={"filepath": filepath, "reason": "non_retryable_api_error"})
                raise ImplementationError(
                    filepath=filepath,
                    reason=f"Non-retryable API error: {api_error}",
                    response_preview=None
                )
            # #2423: classify the TRANSPORT failure before paying again. This
            # loop is where the 2026-08-15 cost came from, and it came doubled:
            # it sits INSIDE the orchestrator's stage-retry loop, so its
            # attempts multiply rather than add. Counted from
            # run-issue1-090001: 7 payments of ~602s, 70.2 minutes, zero
            # artifacts. A ceiling kill halts here on the first one.
            #
            # Content failures below (a summary, no code block) are NOT gated:
            # the model answered and answered wrongly, which a retry can
            # genuinely fix. Only the transport class is deterministic.
            decision = retry_gate.should_retry(
                retry_gate.classify_failure(api_error),
                attempts_made=attempt_num,
                max_attempts=max_retries,
            )
            if decision.retry:
                print(retry_gate.retry_spend_line(
                    filepath, attempts_made=attempt_num, budget=max_retries,
                    failure_class=decision.failure_class,
                    cumulative_cost=get_cumulative_cost(),
                ))
                continue
            print(retry_gate.halt_line(
                filepath, decision, get_cumulative_cost(),
            ))
            emit("workflow.halt_and_plan", repo=repo, metadata={"filepath": filepath, "reason": "retry_gate_halt"})
            raise ImplementationError(
                filepath=filepath,
                # "API error after N attempts" is kept verbatim: two existing
                # tests pin that prefix, and it is the phrase a reader greps
                # for. The class and the reason are appended, not substituted.
                reason=(
                    f"API error after {attempt_num} attempts "
                    f"[{decision.failure_class}]: {api_error}. "
                    f"{decision.reason}"
                ),
                response_preview=None
            )

        # Save response to audit
        if audit_dir and audit_dir.exists():
            file_num = next_file_number(audit_dir)
            suffix = f"-retry{attempt_num}" if attempt > 0 else ""
            save_audit_file(
                audit_dir,
                file_num,
                f"response-{filepath.replace('/', '-')}{suffix}.md",
                response
            )

        # Detect summary response (fast rejection)
        if detect_summary_response(response):
            last_error = "Claude gave a summary instead of code"
            if attempt < max_retries - 1:
                continue
            else:
                emit("workflow.halt_and_plan", repo=repo, metadata={"filepath": filepath, "reason": "summary_response"})
                raise ImplementationError(
                    filepath=filepath,
                    reason=f"Summary response after {max_retries} attempts",
                    response_preview=response[:500]
                )

        # Extract code block (Issue #447: file-type-aware extraction)
        code = extract_code_block(response, file_path=filepath)

        if code is None:
            last_error = "No code block found in response"
            if attempt < max_retries - 1:
                continue
            else:
                emit("workflow.halt_and_plan", repo=repo, metadata={"filepath": filepath, "reason": "no_code_block"})
                raise ImplementationError(
                    filepath=filepath,
                    reason=f"No code block after {max_retries} attempts",
                    response_preview=response[:500]
                )

        # Validate code mechanically (Issue #842: pass repo_root for import
        # validation; #2883: and the plan, so a planned sibling's import is
        # not refused before the sibling is written)
        validation_result = validate_code_response(
            code, filepath, existing_content,
            repo_root=str(repo_root) if repo_root else "",
            planned_paths=planned_paths,
            spec_text=spec_text,
        )

        # Handle both tuple (valid, error_msg) and bare bool returns
        if isinstance(validation_result, tuple):
            valid, validation_error = validation_result
        else:
            valid = bool(validation_result)
            validation_error = "" if valid else "Unknown validation error"

        if not valid:
            last_error = f"Validation failed: {validation_error}"
            if attempt < max_retries - 1:
                continue
            else:
                emit("workflow.halt_and_plan", repo=repo, metadata={"filepath": filepath, "reason": "validation_failed"})
                raise ImplementationError(
                    filepath=filepath,
                    reason=f"Validation failed after {max_retries} attempts: {validation_error}",
                    response_preview=code[:500]
                )

        # Success!
        if attempt > 0:
            print(f"        [SUCCESS] Retry {attempt_num} succeeded")
        return code, True

    # Should not reach here, but just in case. #3055: its own reason, because
    # reaching it means the loop's control flow is wrong, not that a file failed.
    emit("workflow.halt_and_plan", repo=repo, metadata={"filepath": filepath, "reason": "loop_fell_through"})
    raise ImplementationError(
        filepath=filepath,
        reason=f"Failed after {max_retries} attempts: {last_error}",
        response_preview=None
    )


def validate_files_to_modify(
    files_to_modify: list[dict], repo_root: Path
) -> list[str]:
    """Validate that LLD file paths match the real repository structure.

    Issue #445: Pre-flight check before calling Claude — catches stale LLD
    paths immediately so we don't waste tokens on invalid paths.

    Rules:
    - Modify whose target is absent: implemented as an Add (#2879). The
      plan's change type is its guess about the base, and the truth is on
      disk -- the operator's #2736 ruling that the LLD's file list is a plan,
      not a contract, applied to the type as well as the path. This is the
      inverse of `resolve_change_type` (#2032/#2033), which turns an Add whose
      file the base ships into a Modify. On run-issue4-193821 the design
      called all five of #4's deliverables Modify against a from-seed base
      that had none of them, and this guard ended a run that had just cleared
      the gate, the design and the spec, in five seconds. The spec dict is
      coerced in place so the loop implements it as an Add, and the coercion
      is printed.
    - Delete: file must exist on disk (hard fail)
    - Add: auto-create parent directory if missing (Issue #468)

    Args:
        files_to_modify: List of file spec dicts with 'path' and 'change_type'.
        repo_root: Path to the repository root.

    Returns:
        List of error strings. Empty list means all paths valid.
    """
    errors: list[str] = []

    for file_spec in files_to_modify:
        file_path = file_spec.get("path", "")
        change_type = file_spec.get("change_type", "Add")
        full_path = repo_root / file_path

        if change_type.lower() == "modify" and not full_path.exists():
            print(
                f"    [PLAN] says Modify but the base has no {file_path}; "
                f"implementing as Add (#2736: the file list is a plan, not a "
                f"contract)"
            )
            file_spec["change_type"] = "Add"
            change_type = "Add"

        if change_type.lower() == "delete":
            if not full_path.exists():
                errors.append(
                    f"{change_type} target does not exist: {file_path}"
                )
        elif change_type.lower() == "add":
            # Issue #468: auto-create parent dirs for new files
            if not full_path.parent.exists():
                full_path.parent.mkdir(parents=True, exist_ok=True)

    return errors


#: #3054: the bound on came_from_base's git query, in seconds. The same value
#: as SUBPROCESS_TIMEOUT in nodes/cleanup_helpers.py, the bound on that
#: module's gh and git calls.
GIT_QUERY_TIMEOUT_SECONDS: int = 10


def came_from_base(repo_root: Path, filepath: str) -> bool:
    """Is this path TRACKED, i.e. inherited from the base branch? (#2032)

    The discriminator the skip-on-resume guard was missing. A pipeline worktree
    is cut from the integration branch, so a file present when a run starts is
    tracked and belongs to an earlier phase. A file a previous attempt of THIS
    run wrote is untracked, because nothing commits mid-stage.

    Same observation -- "the file is already there" -- with opposite correct
    responses: resume past our own half-written output, never past another
    phase's finished work.

    Exit 1 is git's own answer for an untracked path (``--error-unmatch``:
    "did not match any file(s) known to git"). Any other exit -- not a
    repository is 128 -- leaves the question unanswered, and
    reading it as "untracked" would resume past a base file (standard 0034):
    an ERROR line names the path and git's stderr, and CalledProcessError is
    raised.

    #3054: the call is bounded by GIT_QUERY_TIMEOUT_SECONDS, because a
    concurrent git holding the index lock on a shared checkout would otherwise
    stall N4 before any model call, with no output. A timeout, and a git that
    is not on PATH, leave the question unanswered for the same reason exit 128
    does: an ERROR line names the path and the cause, and the original
    exception is re-raised. Neither is answered False.
    """
    command = ["git", "ls-files", "--error-unmatch", "--", filepath]
    try:
        result = subprocess.run(
            command, cwd=str(repo_root), capture_output=True, text=True,
            check=False, timeout=GIT_QUERY_TIMEOUT_SECONDS,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError) as exc:
        cause = (
            f"timed out after {GIT_QUERY_TIMEOUT_SECONDS}s"
            if isinstance(exc, subprocess.TimeoutExpired)
            else f"git not found on PATH ({exc})"
        )
        print(
            f"ERROR [N4] git ls-files could not say whether {filepath} is tracked "
            f"in {repo_root} ({cause}). N4 stops: without the answer it "
            f"cannot tell the base's files from this run's own.",
            file=sys.stderr, flush=True,
        )
        raise
    if result.returncode == 0:
        return True
    if result.returncode == 1:
        return False
    print(
        f"ERROR [N4] git ls-files could not say whether {filepath} is tracked "
        f"in {repo_root} (exit {result.returncode}): "
        f"{(result.stderr or '').strip()}. N4 stops: without the answer it "
        f"cannot tell the base's files from this run's own.",
        file=sys.stderr, flush=True,
    )
    raise subprocess.CalledProcessError(
        result.returncode, command, output=result.stdout, stderr=result.stderr,
    )


def _should_skip_existing_file(
    change_type: str, target_path: Path, iteration_count: int,
    repo_root: Path | None = None, filepath: str = "",
    regenerate: bool = False,
) -> bool:
    """Issue #547 skip-on-resume, scoped by Issue #1842 to the first pass only.

    Retry iterations (iteration_count > 0) exist to REWRITE files with the
    test-failure feedback that build_single_file_prompt carries as
    previous_error. The unscoped guard skipped every already-on-disk Add file,
    so no retry ever called the model — N5 re-ran byte-identical files until
    the stagnation detector halted the run (hardening runs 8/10/11, boostgauge
    campaign 2026-07-28).

    #2032: a file that came from the BASE is never a resume. boostgauge #2
    skipped all five planned files -- #41 and #1 had landed them on the
    integration branch -- printed "5 files written" having written none, and
    died at pytest with nothing collected.
    """
    #1941: a clean-slate regeneration must not consult this path at all. The
    # whole point of regenerating is that the previous attempt's output is the
    # thing being discarded, so "it is already on disk" is not a reason to keep
    # it -- it is the reason to replace it.
    if regenerate:
        return False
    if iteration_count > 0:
        return False
    if repo_root is not None and filepath and came_from_base(repo_root, filepath):
        return False
    return (
        change_type.lower() == "add"
        and target_path.exists()
        and target_path.stat().st_size > 0
    )


def resolve_change_type(
    change_type: str, repo_root: Path, filepath: str, target_path: Path
) -> str:
    """An Add whose file the base already ships is really a Modify (#2032/#2033).

    The spec plans every file as Add because it is drafted against an empty tree
    rather than the base the worktree is cut from. Followed literally on a
    mid-arc phase that OVERWRITES an earlier phase: #2 would have replaced the
    telltale module #41 built instead of extending it.

    Coercing here makes the destructive case impossible while the plan is still
    wrong, and routes the file through the Modify prompt, which carries the
    current contents and asks for a change rather than a replacement.
    """
    if (
        change_type.lower() == "add"
        and target_path.exists()
        and came_from_base(repo_root, filepath)
    ):
        print(
            f"        Base already ships {filepath}; implementing as Modify so "
            f"the earlier phase's work is extended rather than replaced."
        )
        return "Modify"
    return change_type


def implement_code_under_profile(state: TestingWorkflowState) -> dict[str, Any]:
    """N4 as the graph registers it: ``implement_code`` under the run's profile.

    #3553/#3563: every coder call in N4 resolves `impl.code` or
    `impl.code.small` under the run's model profile. The profile is entered
    here, once, so the helpers ten calls down need not carry state, and
    ``implement_code`` keeps its name and its body, which the gate registry
    and the halt-site walker key on.
    """
    from assemblyzero.core.seats import profile_of, using_profile

    with using_profile(profile_of(state)):
        return implement_code(state)


def implement_code(state: TestingWorkflowState) -> dict[str, Any]:
    """N4: Generate implementation code file-by-file.

    Issue #272: File-by-file prompting with mechanical validation.
    """
    iteration_count = state.get("iteration_count", 0)
    # #1941: set when a stage retry classified the previous failure as
    # deterministic (or could not classify it). Discards that attempt's files
    # rather than resuming them, which is what made run11b's attempt 2 a
    # byte-identical replay of attempt 1.
    _regenerating = is_regeneration(state.get("retry_mode"))
    gate_log(f"[N4] Implementing code file-by-file (iteration {iteration_count})...")

    if state.get("mock_mode"):
        return _mock_implement_code(state)

    # Issue #511: Cost tracking — note: call_claude_for_file() bypasses
    # provider abstraction (uses subprocess/SDK directly), so
    # get_cumulative_cost() may not capture all costs here yet.
    cost_before = get_cumulative_cost()

    # Track estimated token cost for this iteration
    estimated_tokens_used = record_iteration_cost(state)

    # Get required state
    repo_root_str = state.get("repo_root", "")
    repo_root = Path(repo_root_str) if repo_root_str else get_repo_root()
    lld_content = state.get("lld_content", "")
    files_to_modify = state.get("files_to_modify", [])
    test_files = state.get("test_files", [])
    green_phase_output = state.get("green_phase_output", "")
    # Issue #498: Prefer structured failure summaries over raw pytest output
    test_failure_summary = state.get("test_failure_summary", "")
    e2e_failure_summary = state.get("e2e_failure_summary", "")
    audit_dir = Path(state.get("audit_dir", ""))

    if not files_to_modify:
        print("    [ERROR] No files_to_modify in state - LLD Section 2.1 not parsed?")
        return {
            "error_message": "Implementation failed: No files to implement - check LLD Section 2.1",
            "implementation_files": [],
        }

    # Issue #445: Pre-flight path validation — catch stale LLD paths before
    # calling Claude. Zero tokens wasted on bad paths.
    path_errors = validate_files_to_modify(files_to_modify, repo_root)
    if path_errors:
        for err in path_errors:
            print(f"    [GUARD] {err}")
        repo_tree = get_repo_structure(repo_root, max_depth=3)
        print(f"\n    Actual repository structure:\n{repo_tree}")
        return {
            "error_message": (
                f"GUARD: {len(path_errors)} file path(s) in LLD do not match "
                f"the repository structure. Errors:\n"
                + "\n".join(f"  - {e}" for e in path_errors)
            ),
            "implementation_files": [],
        }

    # #4697: determine each configured framework's test locations up front.
    # Never silently fall back to treating nothing as a test file; stop loudly
    # naming the framework if any framework's config cannot be resolved.
    try:
        test_matcher = build_test_matcher(state, repo_root)
    except TestLocationError as exc:
        message = (
            f"Implementation stopped: cannot determine test file locations: {exc} (#4697)"
        )
        print(f"    [ERROR] {message}", file=sys.stderr)
        return {
            "error_message": message,
            "implementation_files": [],
        }

    # Read test content for context (#4300): every listed test file is the
    # contract N5 grades against. A missing or unreadable file stops N4 loudly
    # with ERROR on stderr and error_message -> HALT, never emitting an orphan
    # `# From <file>` header.
    test_content = ""
    for tf in test_files:
        tf_path = Path(tf)
        if not tf_path.is_absolute() and not tf_path.exists():
            candidate = repo_root / tf_path
            if candidate.exists():
                tf_path = candidate
        if not tf_path.exists():
            message = (
                f"[N4] Listed test file does not exist: {tf}. "
                f"N4 stops: implementation cannot be written without its tests."
            )
            print(f"ERROR {message}", file=sys.stderr, flush=True)
            return {
                "error_message": message,
                "implementation_files": [],
            }
        try:
            content = tf_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            message = (
                f"[N4] could not read listed test file {tf}: "
                f"{type(exc).__name__}: {exc}. N4 stops: implementation cannot "
                f"be written without its tests."
            )
            print(f"ERROR {message}", file=sys.stderr, flush=True)
            return {
                "error_message": message,
                "implementation_files": [],
            }
        test_content += f"# From {tf}\n{content}\n\n"

    # Runaway guard (#3056): a plan over the cap stops N4, naming every file
    # past it. It used to be cut to its first fifty in silence, so the stage
    # reported success on part of the plan and the import validator refused
    # imports of the files it dropped. A plan of exactly the cap proceeds, so
    # planned_paths below is the whole plan.
    if len(files_to_modify) > MAX_PLAN_FILES:
        dropped = [f.get("path", "?") for f in files_to_modify[MAX_PLAN_FILES:]]
        message = (
            f"[N4] Plan has {len(files_to_modify)} files, over the "
            f"{MAX_PLAN_FILES} cap. Not implemented: {', '.join(dropped)}. "
            f"Split the issue."
        )
        print(f"ERROR {message}", file=sys.stderr, flush=True)
        return {
            "error_message": message,
            "implementation_files": [],
        }

    # #2883: the whole plan, captured before the batch split below, so the
    # validator can tell a planned sibling from a hallucination. Run 27 of
    # boostgauge #4 halted because collector.py -- file [1/5] -- imported
    # collectors/windows.py -- file [2/5] -- and the import validator only
    # knew what was on disk.
    planned_paths = [f["path"] for f in files_to_modify if f.get("path")]

    print(f"    Files to implement: {len(files_to_modify)}")
    for f in files_to_modify:
        print(f"      - {f['path']} ({f.get('change_type', 'Add')})")

    # Issue #188: Extract allowed paths from LLD and build prompt section
    path_spec = extract_paths_from_lld(lld_content)
    path_spec["scaffolded_test_files"] = detect_scaffolded_test_files(
        path_spec["test_files"], repo_root,
    )
    # Also add files_to_modify paths (from state) to allowed set
    for f in files_to_modify:
        path_spec["all_allowed_paths"].add(f["path"])
    path_enforcement_section = build_implementation_prompt_section(path_spec)
    if path_enforcement_section:
        print(f"    Path enforcement: {len(path_spec['all_allowed_paths'])} allowed paths")

    # Issue #445: Get repo structure once for prompt grounding
    repo_structure = get_repo_structure(repo_root, max_depth=3)

    # Issue #643: Build stable system prompt ONCE before the file loop.
    # This content is identical for every file and will be cached by Anthropic.
    stable_system_prompt = build_stable_system_prompt(
        lld_content=lld_content,
        repo_structure=repo_structure,
        path_enforcement_section=path_enforcement_section,
        test_content=test_content,
        context_content=state.get("context_content", ""),
    )

    # Accumulated context
    completed_files: list[tuple[str, str]] = []
    written_paths: list[str] = []

    # #4515: whether this iteration changed anything, and what the files that
    # did not change said. A revision that changes nothing cannot change the
    # next test run either.
    files_changed = False
    declined: list[tuple[str, str]] = []
    # #4512: every file of the run, before batching divides them.
    run_files = [spec["path"] for spec in files_to_modify]

    # Issue #647: Batch small Haiku-routed files to reduce API calls.
    # Partition files: batchable (Haiku-routed Add files that aren't fast-pathed)
    # vs regular (everything else).
    _trivial_extensions = (".json", ".yaml", ".yml", ".toml", ".txt", ".csv")
    _placeholder_names = {".gitkeep", ".gitignore_placeholder", ".keep"}
    batch_specs: list[dict] = []
    regular_specs: list[dict] = []

    for file_spec in files_to_modify:
        fp = file_spec["path"]
        ct = file_spec.get("change_type", "Add")
        fname = Path(fp).name
        desc = file_spec.get("description", "")
        target = repo_root / fp

        # Skip files that have fast paths (handled without Claude)
        is_fast_path = (
            ct.lower() == "delete"
            or fname in _placeholder_names
            or (
                (fname == "__init__.py" or fp.endswith(_trivial_extensions))
                and ct.lower() == "add"
                and len(desc) < 50
            )
            or (ct.lower() == "add" and target.exists() and target.stat().st_size > 0)
        )

        if is_fast_path:
            regular_specs.append(file_spec)
            continue

        # Only batch Add files routed to Haiku
        seat = select_seat_for_file(fp, file_spec.get("estimated_line_count", 0))
        if ct.lower() == "add" and seat == SMALL_SEAT:
            batch_specs.append(file_spec)
        else:
            regular_specs.append(file_spec)

    # Process batches
    batch_failed_specs: list[dict] = []
    if batch_specs:
        print(f"\n    [BATCH] {len(batch_specs)} small files eligible for batching")
        # #3057: the batch call asks for several files, so it gets the same
        # stable body under a several-files opening, built once for every
        # batch of the run. The per-file calls keep stable_system_prompt.
        batch_system_prompt = build_stable_system_prompt(
            lld_content=lld_content,
            repo_structure=repo_structure,
            path_enforcement_section=path_enforcement_section,
            test_content=test_content,
            context_content=state.get("context_content", ""),
            batch=True,
        )
        for batch_start in range(0, len(batch_specs), BATCH_SIZE):
            batch = batch_specs[batch_start:batch_start + BATCH_SIZE]
            batch_paths = [s["path"] for s in batch]
            print(f"    [BATCH] Processing {len(batch)} files: {', '.join(batch_paths)}")

            batch_prompt = build_batch_file_prompt(batch)

            with ProgressReporter("Batch generating", interval=15):
                # #3036: the third member (the verdict) is not used here; any
                # error falls back to individual calls. #3057: no file_path,
                # which describes one file; the system prompt is supplied.
                response, api_error, *_verdict = call_claude_for_file(
                    prompt=batch_prompt,
                    seat=SMALL_SEAT,
                    system_prompt=batch_system_prompt,
                )

            if api_error:
                print(f"    [BATCH] API error, falling back to individual: {api_error[:80]}")
                alert.alert_operator(
                    what=(
                        f"the batch generation call for {len(batch)} small "
                        f"file(s) failed: {', '.join(batch_paths)}"
                    ),
                    where=f"{_WHERE} implement_code (testing workflow, N4, batch)",
                    cause=f"API error: {api_error}",
                    consequence="each file of the batch is generated on its own, with retries",
                    repo=str(repo_root), issue=state.get("issue_number"),
                )
                batch_failed_specs.extend(batch)
                continue

            parsed = parse_batch_response(response, batch_paths)

            # Every file the batch response could not supply, with why; one
            # alert for the batch after the loop.
            unusable: list[str] = []
            for spec in batch:
                fp = spec["path"]
                code = parsed.get(fp)

                if code is None:
                    print(f"        [BATCH] Failed to parse {fp}, will retry individually")
                    unusable.append(f"{fp}: no code block for it in the batch response")
                    batch_failed_specs.append(spec)
                    continue

                # Validate. #2547: repo_root travels here too — the batch
                # path used to omit it, which silently skipped import (and
                # now conftest-option) validation for every batch-written
                # file. run-issue331-235455's killing conftest was written
                # exactly this way, validated for syntax alone.
                valid, val_error = validate_code_response(
                    code, fp, repo_root=str(repo_root),
                    planned_paths=planned_paths,
                    spec_text=lld_content,
                )
                if not valid:
                    print(
                        f"        [BATCH] Validation failed for {fp}: "
                        f"{val_error} -- falling back to individual "
                        f"generation with retries"
                    )
                    unusable.append(f"{fp}: validation failed: {val_error}")
                    batch_failed_specs.append(spec)
                    continue

                # Write file
                target_path = repo_root / fp
                target_path.parent.mkdir(parents=True, exist_ok=True)
                on_disk = (
                    _read_or_stop(target_path, "the file a batch reply replaces")
                    if target_path.is_file() else ""
                )
                code = final_newline_as_before(code, on_disk)
                if code != on_disk:
                    files_changed = True
                temp_path = target_path.with_suffix(target_path.suffix + ".tmp")
                temp_path.write_text(code, encoding="utf-8")
                temp_path.replace(target_path)
                print(f"        Written (batch): {target_path}")
                completed_files.append((fp, code))
                written_paths.append(str(target_path))

            if unusable:
                alert.alert_operator(
                    what=(
                        f"the batch response could not supply {len(unusable)} of "
                        f"{len(batch)} file(s)"
                    ),
                    where=f"{_WHERE} implement_code (testing workflow, N4, batch)",
                    cause="; ".join(unusable),
                    consequence="each of those files is generated on its own, with retries",
                    repo=str(repo_root), issue=state.get("issue_number"),
                )

    # Merge batch failures back into regular for individual processing
    if batch_failed_specs:
        print(f"    [BATCH] {len(batch_failed_specs)} files falling back to individual generation")
        regular_specs.extend(batch_failed_specs)

    # Replace files_to_modify with regular_specs for the main loop
    files_to_modify = regular_specs

    # #2064: symmetry-break for a repeated failing set. Tests and impl are both
    # regenerated from the same spec, so when they disagree, a deterministic
    # drafter reproduces the exact same failures every iteration -- six
    # boostgauge #2 runs repeated their counts to the digit. When N5 saw the
    # same set twice it froze the tests: they are the contract now (the passing
    # ones prove they run), and only the implementation may change.
    freeze_tests = bool(state.get("freeze_tests"))
    revision_error_context = (
        (test_failure_summary or e2e_failure_summary or green_phase_output)
        if iteration_count > 0 else ""
    )
    if freeze_tests and revision_error_context:
        revision_error_context = (
            "THE TESTS ARE A FROZEN CONTRACT. They will not be rewritten. "
            "Change the implementation so the tests pass exactly as written; "
            "read the failing assertions for the expected behavior.\n\n"
            + revision_error_context
        )
    if freeze_tests:
        print(
            "    [N4] tests are FROZEN this iteration (repeated failing set): "
            "rewriting implementation only, against the tests as written"
        )

    # #2851: which files the failures actually name, decided once per
    # iteration. On run-issue4-120049 every one of six files was handed all
    # four failures and told to fix all of them; the one file that owned three
    # of the fixes took 3 minutes, and the files that could not do what they
    # were told took 25-33 minutes each. When the corpus attributes to at
    # least one file, a file it does not name has nothing to fix this
    # iteration and is left as it is. When it attributes to none, every file
    # gets the whole corpus, as before -- narrowing to nothing is worse than a
    # prompt that is larger than it should be.
    attributed_paths: set[str] = set()
    if revision_error_context:
        # #2861: with repo_root, a failure raised inside a test body is
        # attributed by the names the test uses, not only by its frames.
        attributed_paths = {
            spec["path"] for spec in files_to_modify
            if is_attributed(revision_error_context, spec["path"], repo_root)
        }
        if attributed_paths:
            print(
                f"    [N4] failures attributed to {len(attributed_paths)} of "
                f"{len(files_to_modify)} file(s): "
                + ", ".join(sorted(attributed_paths))
            )
        else:
            print(
                "    [N4] failures attributed to no file by traceback or "
                "test body; every file receives the whole failure set"
            )

    loop_paths = [spec["path"] for spec in files_to_modify]
    # #4694 R1: a failed assertion is attributed by its frame, which is the
    # test file. When every file the failures name is a test file, the code
    # under test is the planned source those tests import, and #2851's skip
    # must not keep it from the edit.
    if attributed_paths and all(
        _is_test_file(p, repo_root, test_matcher) for p in attributed_paths
    ):
        exercised = exercised_sources(attributed_paths, loop_paths, repo_root) - attributed_paths
        if exercised:
            print(
                "    [N4] the failures name only test file(s); the planned "
                "source file(s) they import are offered the edit too: "
                + ", ".join(sorted(exercised)) + " (#4694)"
            )
            attributed_paths |= exercised

    # #4694 R2: a file a NO-EDIT named after this loop had already passed it
    # gets the failure, with the decline's reason, first in this iteration.
    # routed maps a planned path to (the declining file, its reason).
    routed: dict[str, tuple[str, str]] = {}
    if revision_error_context:
        for path, (who, why) in (state.get("declined_routes") or {}).items():
            if path in loop_paths:
                routed[path] = (who, why)
    if routed:
        files_to_modify = sorted(files_to_modify, key=lambda s: s["path"] not in routed)
        if attributed_paths:
            attributed_paths |= set(routed)
        print(
            "    [N4] last iteration's NO-EDIT named "
            + ", ".join(sorted(routed))
            + " as where the fix belongs; offered the failure first (#4694)"
        )
    processed: set[str] = set()
    next_routes: dict[str, tuple[str, str]] = {}
    outside_plan: list[tuple[str, str]] = []

    def _route_decline(declining: str, reason: str) -> None:
        """Send a NO-EDIT's failure to the planned file it names (#4694 R2, R3)."""
        inside, outside = files_named(reason, loop_paths)
        for path in inside:
            if path == declining:
                continue
            if path in processed:
                next_routes[path] = (declining, reason)
                print(
                    f"        [N4] the decline names {path}, already passed this "
                    f"iteration; it gets this failure first next iteration (#4694)"
                )
            else:
                routed[path] = (declining, reason)
                if attributed_paths:
                    attributed_paths.add(path)
                print(
                    f"        [N4] the decline names {path}; it gets this "
                    f"failure and the reason this iteration (#4694)"
                )
        for name in outside:
            if (declining, name) not in outside_plan:
                outside_plan.append((declining, name))
            print(
                f"        [N4] the decline names {name}, which is not in the "
                f"plan, so this run cannot change it (#4694)"
            )

    for i, file_spec in enumerate(files_to_modify):
        filepath = file_spec["path"]
        change_type = file_spec.get("change_type", "Add")
        processed.add(filepath)
        # The failure this file is shown: the iteration's corpus, led by a
        # routed decline's reason when one named this file (#4694 R2).
        file_error_context = revision_error_context
        if revision_error_context and filepath in routed:
            file_error_context = decline_note(*routed[filepath]) + revision_error_context

        if freeze_tests and test_matcher.is_protected_test_file(filepath):
            target_path = repo_root / filepath
            if target_path.is_file():
                completed_files.append(
                    (filepath, target_path.read_text(encoding="utf-8"))
                )
                written_paths.append(str(target_path))
                print(
                    f"\n    [{i+1}/{len(files_to_modify)}] {filepath} — frozen "
                    f"(contract; not rewritten)"
                )
                continue

        existing_content = ""
        target_path = repo_root / filepath
        if change_type.lower() == "modify" and target_path.exists():
            # The Modify base: the prompt's current file and the shrink gate's
            # yardstick (#587). Empty would disable the gate.
            existing_content = _read_or_stop(target_path, "the Modify target")

        print(f"\n    [{i+1}/{len(files_to_modify)}] {filepath} ({change_type})...")

        # Skip delete operations
        if change_type.lower() == "delete":
            target = repo_root / filepath
            if target.exists():
                target.unlink()
                files_changed = True
                print("        Deleted")
            continue

        # Handle empty placeholder files (e.g. .gitkeep) without calling Claude
        placeholder_names = {".gitkeep", ".gitignore_placeholder", ".keep"}
        if Path(filepath).name in placeholder_names:
            target_path = repo_root / filepath
            target_path.parent.mkdir(parents=True, exist_ok=True)
            target_path.write_text("", encoding="utf-8")
            print(f"        Written (placeholder): {target_path}")
            completed_files.append((filepath, ""))
            written_paths.append(str(target_path))
            continue

        # Issue #549: Fast-path for trivial data files — skip Claude entirely
        _trivial_extensions = (".json", ".yaml", ".yml", ".toml", ".txt", ".csv")
        _fname = Path(filepath).name
        _desc = file_spec.get("description", "")
        if (
            (_fname == "__init__.py" or filepath.endswith(_trivial_extensions))
            and change_type.lower() == "add"
            and len(_desc) < 50
        ):
            # __init__.py -> empty; data files -> use description as content
            content = "" if _fname == "__init__.py" else _desc
            target_path = repo_root / filepath
            target_path.parent.mkdir(parents=True, exist_ok=True)
            target_path.write_text(content + "\n" if content else "", encoding="utf-8")
            print(f"        Written (fast-path): {target_path}")
            completed_files.append((filepath, content))
            written_paths.append(str(target_path))
            continue

        # Issue #547: Skip-on-resume — don't re-call Claude for files already on disk
        target_path = repo_root / filepath
        if _should_skip_existing_file(
            change_type, target_path, iteration_count, repo_root, filepath,
            regenerate=_regenerating,
        ):
            existing_content = target_path.read_text(encoding="utf-8")
            print(f"        Skipped (already exists): {target_path}")
            completed_files.append((filepath, existing_content))
            written_paths.append(str(target_path))
            continue

        # #2032: the base already ships this file, so extend it rather than
        # overwriting an earlier phase. Must run AFTER the resume check, whose
        # subject is our own output, and BEFORE the validation below, which
        # reads change_type.
        change_type = resolve_change_type(
            change_type, repo_root, filepath, target_path
        )

        # #2644: the edit script's own view of the file, read AFTER the
        # resolution above.
        #
        # `existing_content` is read ~60 lines up, guarded by
        # `change_type.lower() == "modify"` -- and at that point change_type
        # still says whatever the LLD said. For a file the LLD calls "Add"
        # that the base already ships, it is "Add" there and "Modify" here, so
        # `existing_content` stays "" and `should_use_edit_script` sees an
        # empty file and declines. That is exactly the mid-arc case the edit
        # script exists for, and the case every Phase 2 run is in.
        #
        # Measured on run-issue331-092220: iteration 0 wrote stingray.py whole
        # in 67s; iteration 1, fixing 3 failing tests and a 3-point coverage
        # gap, ran the full-file path for 1200s and was killed
        # (ceiling_timeout). No `[EDIT-SCRIPT]` line appears anywhere in that
        # log -- the machinery #2407 landed two weeks earlier never engaged.
        #
        # Deliberately a SEPARATE name rather than repairing `existing_content`
        # in place. That value also reaches `validate_code_response`, where a
        # non-empty existing file activates #587's drastic-shrink gate; making
        # it non-empty here would add a refusal surface to the full-file path,
        # on the campaign's own route, as a side effect of a timeout fix.
        edit_script_content = existing_content
        if (
            not edit_script_content
            and change_type.lower() == "modify"
            and target_path.exists()
        ):
            # #3585: this fell through to the full-file path on a read error,
            # which regenerated a base file N4 could not see.
            edit_script_content = _read_or_stop(
                target_path, "the base file the edit script patches"
            )

        # Validate change type
        if change_type.lower() == "modify" and not target_path.exists():
            emit("workflow.halt_and_plan", repo=str(repo_root) if repo_root else "", metadata={"filepath": filepath, "reason": "modify_target_missing"})
            raise ImplementationError(
                filepath=filepath,
                reason=f"File marked as 'Modify' but does not exist at {target_path}",
                response_preview=None
            )
        if change_type.lower() == "add" and not target_path.parent.exists():
            # Create parent directories for new files
            target_path.parent.mkdir(parents=True, exist_ok=True)

        # Check context size. #3058: the system prompt is counted in place of
        # the LLD it holds, with the tests and repo tree beside it.
        token_estimate = estimate_context_tokens(lld_content, completed_files, stable_system_prompt)
        if token_estimate > 180000:
            emit("workflow.halt_and_plan", repo=str(repo_root) if repo_root else "", metadata={"filepath": filepath, "reason": "context_too_large"})
            raise ImplementationError(
                filepath=filepath,
                reason=f"Context too large ({token_estimate} tokens > 180K limit)",
                response_preview=None
            )
        if token_estimate > 150000:
            print(f"        [WARN] Context approaching limit ({token_estimate} tokens)")

        # Issue #188, softened by #2736: say what the plan did not name, then
        # write the file anyway. The operator ruled on 2026-09-04 that the
        # LLD's file list is a plan, not a contract. As a refusal this gate
        # rejected four of the seventeen files boostgauge's hand build shipped
        # for issue #4 -- three of them tests the design had not thought of.
        notice = path_advisory(filepath, path_spec["all_allowed_paths"])
        if notice:
            print(f"        [PATH] {notice}")

        # #4683: a file too large to ask for whole is changed by edit script on
        # every iteration, its first draft included (edit_large_file below).
        # The whole-file prompts are not built for it: nothing would send them.
        large = is_large_file(change_type, edit_script_content)
        prompt = pruned_prompt = ""
        if not large:
            # Build prompt for this single file
            # #3047: the LLD, tests, paths, context and repo tree ride in
            # stable_system_prompt; the per-file prompt takes none of them.
            prompt = build_single_file_prompt(
                filepath=filepath,
                file_spec=file_spec,
                completed_files=completed_files,
                repo_root=repo_root,
                # Issue #498: Use structured failure summary (targeted) over raw output (noisy)
                previous_error=file_error_context,
            )

            # Issue #588: Pruned prompt for retries (no completed_files context)
            pruned_prompt = build_single_file_prompt(
                filepath=filepath,
                file_spec=file_spec,
                completed_files=[],  # <-- PRUNED
                repo_root=repo_root,
                previous_error=file_error_context,
            )

            # Issue #644: Enforce prompt size cap — use pruned prompt if full exceeds cap.
            # #3058: the request is the system prompt plus this message; it is
            # measured against CODE_GEN_REQUEST_CAP beside the old message cap.
            request_chars = len(stable_system_prompt) + len(prompt)
            if len(prompt) > CODE_GEN_PROMPT_CAP or request_chars > CODE_GEN_REQUEST_CAP:
                pruned_request = len(stable_system_prompt) + len(pruned_prompt)
                print(
                    f"        [PRUNE] Request {request_chars:,} -> {pruned_request:,} chars "
                    f"(message {len(prompt):,} -> {len(pruned_prompt):,}; "
                    f"caps: message {CODE_GEN_PROMPT_CAP:,}, request {CODE_GEN_REQUEST_CAP:,})"
                )
                prompt = pruned_prompt
                if pruned_request > CODE_GEN_REQUEST_CAP:
                    print(
                        f"        [WARN] Request still {pruned_request:,} chars after pruning "
                        f"(cap {CODE_GEN_REQUEST_CAP:,}): the system prompt "
                        f"({len(stable_system_prompt):,} chars) is the bulk, and this "
                        f"guard cannot prune it (#3058)"
                    )

        # #2407: a fix asks for EDITS, not a rebirth. Measured in
        # run-issue1-090001: stingray.py drafted from nothing in 15.9s, then
        # its fix calls ran 602s and were killed, three times -- a factor of
        # thirty-eight on the same file, because a regeneration re-derives
        # everything including the parts that already pass. The spec stage
        # learned this in #1528; this is the implementation stage inheriting
        # it. Any failure returns None and falls through to the full-file path
        # below, so this is never worse than the behavior it replaces.
        # #2851: a file the failures do not name, in an iteration where they
        # do name some other file, is left unchanged -- no call at all. The
        # bookkeeping mirrors the skip-on-resume branch above so the file
        # still counts as this iteration's output.
        if (
            attributed_paths
            and filepath not in attributed_paths
            and target_path.exists()
        ):
            # Its text is the context the files after it are generated
            # against; an empty string in its place would mislead them.
            unchanged = _read_or_stop(
                target_path, "an unattributed file's text, the context for later files"
            )
            print(
                f"        [EDIT-SCRIPT] no failure attributed to {filepath}; "
                f"left unchanged this iteration"
            )
            completed_files.append((filepath, unchanged))
            written_paths.append(str(target_path))
            continue

        code = None
        if large:
            outcome = edit_large_file(
                filepath=filepath,
                existing_content=edit_script_content,
                failure_context=file_error_context,
                description=file_spec.get("description", ""),
                spec_text=lld_content,
                seat=select_seat_for_file(filepath, 0, False),
                audit_dir=audit_dir if audit_dir.exists() else None,
                repo=str(repo_root),
                issue=state.get("issue_number"),
                run_files=run_files,
                repo_root=repo_root,
                planned_paths=planned_paths,
                # #2866, #4697: a test file a fix cannot patch stays as it is.
                leave_unchanged_on_failure=bool(revision_error_context) and (
                    test_matcher.is_protected_test_file(filepath)
                ),
            )
            code = outcome.code
            if outcome.no_edit is not None:
                declined.append((filepath, outcome.no_edit))
                _route_decline(filepath, outcome.no_edit)
            if code is None:
                # Only that test file comes back without code; edit_large_file
                # raises for every other file.
                kept = _read_or_stop(
                    target_path, "a test file left as it is, the context for later files"
                )
                print(
                    "        [LARGE-FILE] patch failed on a test file; left "
                    "unchanged (#2866, #4683)"
                )
                completed_files.append((filepath, kept))
                written_paths.append(str(target_path))
                continue
        elif should_use_edit_script(
            change_type, edit_script_content, file_error_context
        ):
            outcome = try_edit_script_fix(
                filepath=filepath,
                existing_content=edit_script_content,
                failure_context=file_error_context,
                seat=select_seat_for_file(filepath, 0, False),
                system_prompt=stable_system_prompt,
                audit_dir=audit_dir if audit_dir.exists() else None,
                repo=str(repo_root),
                issue=state.get("issue_number"),
                run_files=run_files,
                repo_root=repo_root,
            )
            print(f"        {outcome.describe()}")
            code = outcome.code
            if outcome.no_edit is not None:
                declined.append((filepath, outcome.no_edit))
                _route_decline(filepath, outcome.no_edit)
            elif code is not None:
                # #4299: validate edit-script output with the same mechanical
                # checks the full-file path runs before anything reaches disk.
                validation_result = validate_code_response(
                    code,
                    filepath,
                    existing_content,
                    repo_root=str(repo_root) if repo_root else "",
                    planned_paths=planned_paths,
                    spec_text=lld_content,
                )
                if isinstance(validation_result, tuple):
                    valid, validation_error = validation_result
                else:
                    valid = bool(validation_result)
                    validation_error = "" if valid else "Unknown validation error"
                if not valid:
                    print(
                        f"        [EDIT-SCRIPT] validation failed for {filepath}: "
                        f"{validation_error}"
                    )
                    code = None

            # #2866: a failed patch on a planned TEST file is not a licence to
            # rewrite it. On boostgauge #4 the fallback below regenerated a
            # test file in two consecutive iterations after the model's
            # SEARCH anchors missed -- both times the anchor was the timing
            # loop of the CPU-budget test, pasted into a patch for another
            # file -- and the suite went 47 -> 44 -> 41 tests. The freeze rule
            # (#2064) never fired because the failing set kept changing. A
            # test file that exists is the contract the loop measures against;
            # a model that could not copy a line of it verbatim has not earned
            # a rewrite of it. Implementation files keep the fallback: there
            # the file is the loop's own output and a rewrite is the recovery.
            if (
                code is None
                and target_path.exists()
                and test_matcher.is_protected_test_file(filepath)
            ):
                kept = _read_or_stop(
                    target_path, "a test file left as it is, the context for later files"
                )
                print(
                    "        [EDIT-SCRIPT] patch failed on a test file; left "
                    "unchanged (tests are not regenerated on a failed patch)"
                )
                completed_files.append((filepath, kept))
                written_paths.append(str(target_path))
                continue

        if code is None:
            # Call Claude with retry logic (Issue #309)
            # Issue #267: Progress feedback during long API calls
            with ProgressReporter("Calling Claude", interval=15):
                code, success = generate_file_with_retry(
                    filepath=filepath,
                    base_prompt=prompt,
                    audit_dir=audit_dir if audit_dir.exists() else None,
                    max_retries=MAX_FILE_RETRIES,
                    pruned_prompt=pruned_prompt,
                    existing_content=existing_content,
                    system_prompt=stable_system_prompt,
                    repo_root=repo_root,
                    planned_paths=planned_paths,
                    spec_text=lld_content,
                )
            # Note: generate_file_with_retry raises ImplementationError on
            # failure, so if we get here, code is valid

        # #2905: a passing test is the contract. run-issue4-042724's patches to
        # the test file fixed two failing coverage tests and rewrote three
        # passing ones -- the loop then spent its iterations undoing its own
        # edits to its own contract. In a revision, every test that passed at
        # the measurement the worktree reflects keeps its prior text; the
        # failing tests and any new ones are the patch's to change.
        prior_text = edit_script_content or existing_content
        if (
            iteration_count > 0
            and prior_text
            and filepath.endswith(".py")
            and test_matcher.is_protected_test_file(filepath)
        ):
            # Node ids, `file::Class::test` (#3041): `filepath` is the
            # repo-relative path pytest's ids start with when it runs from
            # the repository root.
            contract = set(state.get("contract_tests") or []) or passing_test_ids(
                green_phase_output
            )
            # #2910: the spec suite governs a name both files carry. On
            # run-issue4-131639 the plan file's copy of test_req_13 asserted
            # OSError against the spec's NotImplementedError; held as the
            # contract, the copy walled the loop at the cap raising neither.
            # #3059: where N2 writes it, by the one function that says.
            # Imported here: the nodes package imports this module while it loads.
            from assemblyzero.workflows.testing.nodes.scaffold_tests import (
                scaffold_path_for,
            )

            spec_suite = scaffold_path_for(state.get("issue_number", 0), repo_root)
            if spec_suite.is_file() and target_path.resolve() != spec_suite.resolve():
                spec_source = _read_or_stop(
                    spec_suite, "the spec suite, which decides the contract (#2910)"
                )
                contract, released = release_spec_twins(contract, spec_source,
                                                        path=str(spec_suite), plan_path=filepath)
                if released:
                    print(
                        f"        [N4] {len(released)} test(s) also in the spec suite "
                        f"are the spec's to define; this file's copy is free to "
                        f"change: {', '.join(sorted(released))} (#2910)"
                    )
            kept = keep_passing_tests_as_written(prior_text, code, contract, path=filepath)
            if kept.restored or kept.returned:
                code = kept.source
                names = ", ".join(sorted(kept.restored + kept.returned))
                print(
                    f"        [N4] kept {len(kept.restored) + len(kept.returned)} "
                    f"passing test(s) as written in {filepath}: {names} (#2905)"
                )

        on_disk = (
            _read_or_stop(target_path, "the file this write replaces")
            if target_path.is_file() else ""
        )
        code = final_newline_as_before(code, on_disk)
        if code != on_disk:
            files_changed = True

        # Write file (atomic: write to temp, then rename)
        temp_path = target_path.with_suffix(target_path.suffix + ".tmp")
        try:
            temp_path.write_text(code, encoding="utf-8")
            temp_path.replace(target_path)
        except Exception as e:
            emit("workflow.halt_and_plan", repo=str(repo_root) if repo_root else "", metadata={"filepath": filepath, "reason": "write_failed"})
            raise ImplementationError(
                filepath=filepath,
                reason=f"Failed to write file: {e}",
                response_preview=None
            )

        print(f"        Written: {target_path}")

        # Add to accumulated context
        completed_files.append((filepath, code))
        written_paths.append(str(target_path))

    nothing_changed = ""
    if revision_error_context and not files_changed:
        nothing_changed = _nothing_changed(
            iteration_count, revision_error_context, declined,
            state.get("issue_number", 0), outside_plan,
        )
        print("    [STAGNANT] " + advised("impl.stagnation.nothing_changed", nothing_changed))

    print(f"\n    Implementation complete: {len(written_paths)} files written")

    # #4522: a Modify file's lines outside the spec's hunks are reported.
    unrequested = _report_unrequested_changes(
        state, repo_root, state.get("files_to_modify", []),
    )

    # Issue #460 replaced the scaffold with the implementer's test files. Since
    # #2316 the scaffold is the spec's own suite -- the contract -- and it
    # stays (#2709). One helper decides, so the rule has one home.
    # #4245: every test file N4 wrote, of every framework of the run, by the
    # ownership rule the phases use; it used to be Python tests alone.
    # #3059: by the one rule `_is_test_file` keeps, on the repo-relative path.
    real_test_files = [p for p in written_paths if _is_test_file(p, repo_root, test_matcher)]
    try:
        test_files_after = registered_test_files(state, real_test_files, repo_root)
    except TestFileOwnershipError as e:
        return _halt_test_file_unowned(e)

    # Log to audit
    log_workflow_execution(
        target_repo=repo_root,
        issue_number=state.get("issue_number", 0),
        workflow_type="testing",
        event="implementation_generated",
        details={
            "files": written_paths,
            "iteration": iteration_count,
            "method": "file-by-file",
        },
    )

    # Issue #511: Accumulate per-node cost
    node_cost_usd = get_cumulative_cost() - cost_before
    node_costs = accumulate_node_cost(
        dict(state.get("node_costs", {})), "implement_code", node_cost_usd,
    )

    return {
        "implementation_files": written_paths,
        "completed_files": completed_files,
        "estimated_tokens_used": estimated_tokens_used,
        "error_message": "",
        "test_files": test_files_after,
        "node_costs": node_costs,  # Issue #511
        "nothing_changed": nothing_changed,
        "unrequested_changes": unrequested,
        # #4694: declines whose named file this loop had already passed, for
        # the next iteration to offer first; and declines that named a file
        # outside the plan, for the halt to report.
        "declined_routes": next_routes,
        "declines_outside_plan": outside_plan,
    }


#: What the run does after an unrequested change is reported (#4522).
UNREQUESTED_CONTINUES = (
    "The file is written and the run continues; a person reading the diff "
    "decides whether the change stays."
)


def _report_unrequested_changes(
    state: TestingWorkflowState, repo_root: Path, files: list[dict],
) -> dict[str, list[str]]:
    """Each Modify file's changed lines that the spec's hunks do not cover,
    against the run's base, said at the advisory and in the audit log (#4522).

    Returns {path: ["line N: text", ...]} for the files that have any. A file
    the spec gives no diff for, or that the base does not have, is not judged.
    A base that cannot be found, or a base file git cannot show, raises
    ChangedLinesError naming it, as N5's coverage gate does on the same base.
    """
    hunks = spec_hunks(state.get("lld_content", "") or "")
    targets = [
        f["path"] for f in files
        if str(f.get("change_type", "")).lower() == "modify" and f.get("path") in hunks
    ]
    if not targets:
        return {}
    base = run_base_commit(
        repo_root, state.get("base_branch", ""), state.get("base_commit", ""),
    )
    found: dict[str, list[str]] = {}
    for path in targets:
        target = repo_root / path
        on_base = subprocess.run(
            ["git", "cat-file", "-e", f"{base}:{path}"], cwd=str(repo_root),
            capture_output=True, check=False,
        )
        if on_base.returncode != 0 or not target.is_file():
            continue  # new since the base, or not written: nothing it replaced
        shown = subprocess.run(
            ["git", "show", f"{base}:{path}"], cwd=str(repo_root),
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            check=False,
        )
        if shown.returncode != 0:
            raise ChangedLinesError(
                f"git cannot show {path} at the run's base {base[:12]}, so its "
                f"lines cannot be held against the spec's hunks (#4522): "
                f"{shown.stderr.strip()}"
            )
        lines = unrequested_lines(
            shown.stdout, target.read_text(encoding="utf-8"), hunks[path],
        )
        if not lines:
            continue
        found[path] = [f"line {u.line}: {u.text}" for u in lines]
        named = "; ".join(
            f"{path} line {u.line} {'removed' if u.kind == 'removed' else 'reads'} {u.text}"
            for u in lines[:5]
        )
        more = f" (and {len(lines) - 5} more)" if len(lines) > 5 else ""
        print("    [UNREQUESTED] " + advised(
            "impl.unrequested_change",
            f"{len(lines)} changed line(s) outside the spec's hunks: {named}{more}.",
            continues=UNREQUESTED_CONTINUES,
        ))
    if found:
        log_workflow_execution(
            target_repo=repo_root,
            issue_number=state.get("issue_number", 0),
            workflow_type="testing",
            event="unrequested_changes",
            details=found,
        )
    return found


def _is_test_file(path: str, repo_root: Path, test_matcher: ProjectTestMatcher) -> bool:
    """Whether a file N4 wrote, or a path it was shown, is a test file (#3059).

    One rule for every place `implement_code` asks: a test file of the run's
    frameworks' configured locations or the spec's own list (#4697's
    matcher), or one by the ownership rule the phases split the run's files
    with (`is_test_path`: a `test_*.py` under a `tests/` directory, or a
    JavaScript test suffix, #4245). It is judged on the repo-relative path,
    so the checkout's own location cannot change the answer: a repository
    checked out under a folder named `tests` writes no source file that
    counts as a test. An absolute path outside `repo_root`, or a relative
    one, is judged as given.
    """
    relative = path
    candidate = Path(path)
    if candidate.is_absolute() and candidate.is_relative_to(repo_root):
        relative = candidate.relative_to(repo_root).as_posix()
    return test_matcher.is_protected_test_file(path) or is_test_path(relative)


def merge_test_files(
    scaffold_path: Path,
    scaffold_is_spec_suite: bool,
    real_test_files: list[str],
    prior_test_files: list[str],
) -> list[str]:
    """What the green phase runs after N4 (#2709).

    #460 deleted the scaffold and ran the implementer's test files instead,
    because the scaffold was ``assert False`` stubs no implementation could
    satisfy. #2316 changed what the scaffold is: the spec's own executable
    functions, emitted verbatim, verified by #2706/#2707 before the spec was
    approved. Measured on boostgauge run-issue4-172600: nine validated spec
    tests were unlinked one node after validation and the green phase graded
    three tests the implementer wrote for its own code -- the #2677 shape.

    So: when the scaffold carries the spec's suite it stays and runs FIRST;
    the implementer's files are additions after it. A stub scaffold (no spec
    functions) is still replaced, exactly as #460 intended. With no
    implementer test files at all, the prior list stands.
    """
    if not real_test_files:
        return list(prior_test_files)

    scaffold = str(scaffold_path)
    if scaffold_is_spec_suite and scaffold_path.exists():
        print(f"    Kept the spec's suite as the contract: {scaffold_path} (#2709)")
        return [scaffold] + [p for p in real_test_files if Path(p) != scaffold_path]

    if scaffold_path.exists():
        scaffold_path.unlink()
        print(f"    Deleted scaffold: {scaffold_path}")
    return list(real_test_files)


def registered_test_files(
    state: TestingWorkflowState, real_test_files: list[str], repo_root: Path,
) -> list[str]:
    """What the green phase runs after N4, for every framework of the run
    (#2709, #4245).

    Each test file N4 wrote goes to the framework that owns it, by the rule
    the red and green phases split the run's files with
    (`framework_ownership.owner_of`). Then each framework's files are merged
    by `merge_test_files`, with that framework's own scaffold: pytest's is
    `tests/test_issue_<N>.py`, kept when it is the spec's suite (#2709), and a
    JavaScript framework's is its stub in its own directory (#4243), replaced
    by N4's tests for it as #460 replaced pytest's. A framework N4 wrote no
    test for keeps its files. With one framework this is exactly the one
    `merge_test_files` call it was.

    Raises TestFileOwnershipError, naming the file, when a written test file
    belongs to no framework of the run or to two: nothing would run it.
    """
    from assemblyzero.workflows.testing.nodes.scaffold_tests import scaffold_path_for

    frameworks = run_frameworks(state)
    root = str(repo_root)
    written: list[list[str]] = [[] for _ in frameworks]
    for path in real_test_files:
        written[owner_of(path, frameworks, root)].append(path)
    prior_files = [str(p) for p in (state.get("test_files", []) or [])]
    prior: list[list[str]] = [[] for _ in frameworks]
    for path in prior_files:
        prior[owner_of(path, frameworks, root) if len(frameworks) > 1 else 0].append(path)

    spec_suite = bool((state.get("spec_test_suite") or {}).get("functions"))
    issue_number = state.get("issue_number", 0)
    merged: list[str] = []
    for index, run in enumerate(frameworks):
        merged.extend(merge_test_files(
            scaffold_path=scaffold_path_for(issue_number, repo_root, run.config),
            scaffold_is_spec_suite=spec_suite and run.framework == TestFramework.PYTEST,
            real_test_files=written[index],
            prior_test_files=prior[index],
        ))
    return merged


def _halt_test_file_unowned(error: Exception) -> dict[str, Any]:
    """N4's halt when a test file it wrote belongs to no framework of the run
    (#4245). Routed to HALT by `route_after_implement`, which alerts. The
    plan named the path, so the same plan halts the same way again."""
    # Imported here: the nodes package imports this module while it loads.
    from assemblyzero.workflows.testing.nodes.validate_tests_mechanical import (
        DETERMINISTIC_FAILURE,
    )

    message = (
        f"{DETERMINISTIC_FAILURE}: [N4] {error}. A test file N4 wrote that no "
        f"framework of the run runs would never be graded, so the run stops "
        f"here (#4245)."
    )
    print(f"ERROR [N4] {message}", file=sys.stderr)
    return {"error_message": message}


def _mock_implement_code(state: TestingWorkflowState) -> dict[str, Any]:
    """Mock implementation for testing."""
    issue_number = state.get("issue_number", 42)
    repo_root_str = state.get("repo_root", "")
    repo_root = Path(repo_root_str) if repo_root_str else get_repo_root()

    mock_content = f'''"""Mock implementation for Issue #{issue_number}."""

def example_function():
    """Example function."""
    return True
'''

    impl_path = repo_root / "assemblyzero" / f"issue_{issue_number}_impl.py"
    impl_path.parent.mkdir(parents=True, exist_ok=True)
    impl_path.write_text(mock_content, encoding="utf-8")

    print(f"    [MOCK] Generated: {impl_path}")

    # #3060: the path is the one written, so the two keys cannot drift.
    rel = impl_path.relative_to(repo_root).as_posix()

    return {
        "implementation_files": [str(impl_path)],
        "completed_files": [(rel, mock_content)],
        "error_message": "",
        "test_files": state.get("test_files", []),
    }