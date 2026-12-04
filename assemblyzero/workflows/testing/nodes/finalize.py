"""N7: Finalize node for TDD Testing Workflow.

Generates test report and archives the audit trail:
- Creates docs/reports/active/{issue}-test-report.md
- Saves metadata to audit trail
- Logs workflow completion
- Archives LLD and reports to done/ directories on success
"""

import logging
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from assemblyzero.workflows.requirements.audit import move_lineage_to_done
from assemblyzero.workflows.testing.audit import (
    TestReportMetadata,
    _e2e_status_label,
    gate_log,
    generate_test_report,
    get_repo_root,
    log_workflow_execution,
    next_file_number,
    parse_pytest_output,
    save_audit_file,
    save_test_report_metadata,
)
from assemblyzero.workflows.testing.circuit_breaker import budget_summary
from assemblyzero.workflows.testing.completeness.report_generator import (
    append_skipped_projects_to_implementation_report,
)
from assemblyzero.workflows.testing.state import TestingWorkflowState

logger = logging.getLogger(__name__)


class FinalizeError(RuntimeError):
    """N7 cannot record or archive what the run did (ADR 0236).

    Raised, never logged and passed over: N7's result is the run's record of
    completion, and a record built on a failure is a false one. The raise
    reaches the run's entry point, which reports and alerts it.
    """


def _fail(message: str) -> str:
    """N7's ERROR line on stderr, at the point of failure; returns the message."""
    print(f"ERROR [N7] {message}", file=sys.stderr)
    logger.error(message)
    return message


def archive_file_to_done(active_path: Path) -> Path | None:
    """
    Move a file from active/ to done/ directory.

    Args:
        active_path: Path to file in active/ directory

    Returns:
        The new path. None only when the file is not under an active/
        directory: there is nothing to archive, which is not a failure. A
        file already in done/ with no copy left in active/ is the file an
        earlier pass of N7 archived, and its done/ path is returned.

    Raises:
        FileNotFoundError: the file is in neither place (ledger 0908, line
            46). It was a WARNING and None, and the run reported COMPLETE.
        FinalizeError: the move failed, naming both paths and the cause
            (line 74).
    """
    # #3035: the guard and the destination come from one decomposition into
    # path segments. The guard was a text test ("active" in the path) and the
    # destination a "/active/" replacement, so `reactive-tests/x.md` passed
    # the guard, kept its own path as the destination and was renamed in
    # place by the collision branch. Only the innermost active/ becomes done/:
    # a checkout under a folder named active/ keeps its own path.
    parts = active_path.parts
    if "active" not in parts[:-1]:
        logger.info(f"File not in active/ directory, skipping archival: {active_path}")
        return None
    idx = len(parts) - 2 - parts[-2::-1].index("active")
    done_path = Path(*parts[:idx], "done", *parts[idx + 1:])

    if not active_path.exists():
        if done_path.exists():
            logger.info(f"Already archived: {done_path}")
            return done_path
        raise FileNotFoundError(_fail(
            f"the file to archive, {active_path}, does not exist, and "
            f"{done_path} does not either"
        ))

    # Handle name conflicts by appending timestamp
    if done_path.exists():
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        stem = done_path.stem
        suffix = done_path.suffix
        done_path = done_path.parent / f"{stem}-{timestamp}{suffix}"

    try:
        # Create done/ directory if it doesn't exist
        done_path.parent.mkdir(parents=True, exist_ok=True)
        # Move the file
        active_path.rename(done_path)
    except OSError as e:
        raise FinalizeError(_fail(
            f"could not archive {active_path} to {done_path}: "
            f"{type(e).__name__}: {e}"
        )) from e
    logger.info(f"Archived {active_path.name} to {done_path}")
    return done_path


def _archive_workflow_artifacts(
    state: TestingWorkflowState, failed_count: int = 0
) -> dict[str, list[str]]:
    """
    Archive LLD and report files from active/ to done/ directories.

    Args:
        state: Current workflow state
        failed_count: Failed plus errored tests in the green-phase output.
            The run succeeded only when this is 0 and state holds no
            error_message (#3033).

    Returns:
        Dict with 'archived' and 'skipped' lists of file paths. 'skipped'
        holds only files with nothing to archive: not under an active/
        directory, or every file when the workflow did not succeed. A file
        that fails to archive raises (`archive_file_to_done`) instead of
        joining the list, which nothing read (ledger 0908, line 216).
    """
    archived = []
    skipped = []
    
    # #3033: success is derived from what N7 holds. It used to be read from
    # a `workflow_success` key nothing wrote and the schema did not declare,
    # defaulted True, so every run that reached here archived; that key is
    # not read, and so cannot override this.
    workflow_success = (
        not (state.get("error_message") or "").strip() and failed_count == 0
    )
    if not workflow_success:
        logger.info("Workflow not successful, skipping artifact archival")
        lld_path = state.get("lld_path", "")
        if lld_path:
            skipped.append(lld_path)
        # Collect report paths from individual state fields
        for report_key in ["test_report_path", "implementation_report_path"]:
            report_path = state.get(report_key, "")
            if report_path:
                skipped.append(report_path)
        return {"archived": archived, "skipped": skipped}

    # Archive LLD if present
    lld_path = state.get("lld_path", "")
    if lld_path:
        result = archive_file_to_done(Path(lld_path))
        if result:
            archived.append(str(result))
        else:
            skipped.append(lld_path)

    # Archive reports if present (using individual state fields)
    for report_key in ["test_report_path", "implementation_report_path"]:
        report_path = state.get(report_key, "")
        if report_path:
            result = archive_file_to_done(Path(report_path))
            if result:
                archived.append(str(result))
            else:
                skipped.append(report_path)
    
    return {"archived": archived, "skipped": skipped}


def finalize(state: TestingWorkflowState) -> dict[str, Any]:
    """N7: Generate test report and complete workflow.

    Args:
        state: Current workflow state.

    Returns:
        State updates with report paths.
    """
    gate_log("[N7] Finalizing workflow...")

    issue_number = state.get("issue_number", 0)

    # #4303: `Path("")` is the working directory, which exists, so an unset
    # audit_dir used to pass every check below and reach the lineage move. N0
    # sets it on every route here, so its absence stops the run first.
    audit_dir_named = state.get("audit_dir") or ""
    if not audit_dir_named:
        return {"error_message": _fail(
            f"issue #{issue_number}: the run's state names no audit_dir, so N7 "
            f"has no audit trail to write to and no lineage to archive. N7 "
            f"stops; nothing is written or moved."
        )}
    audit_dir = Path(audit_dir_named)

    repo_root_str = state.get("repo_root", "")
    repo_root = Path(repo_root_str) if repo_root_str else get_repo_root()

    # Gather metrics
    test_files = state.get("test_files", [])
    implementation_files = state.get("implementation_files", [])
    coverage_achieved = state.get("coverage_achieved", 0.0)
    coverage_target = state.get("coverage_target", 90)
    iteration_count = state.get("iteration_count", 0)
    lld_path = state.get("lld_path", "")

    # Parse test output for counts
    green_output = state.get("green_phase_output", "")
    parsed = parse_pytest_output(green_output)
    test_count = parsed.get("passed", 0) + parsed.get("failed", 0) + parsed.get("errors", 0)
    if test_count == 0:
        # Ledger 0908, line 152: an empty or unreadable green-phase output
        # was reported as 0 of 0 tests passed, and the run as COMPLETE. N5
        # halts a run that collects nothing, so no counts here means the
        # output that reached N7 cannot say what the tests did.
        excerpt = (green_output or "").strip().replace("\n", " ")[:160]
        raise FinalizeError(_fail(
            f"issue #{issue_number}: the green-phase output carries no test "
            f"counts, so the test report cannot say what ran (output begins: "
            f"{excerpt!r}). N7 stops; nothing is reported or archived."
        ))
    passed_count = parsed.get("passed", 0)
    failed_count = parsed.get("failed", 0) + parsed.get("errors", 0)

    # E2E status. #3034: N6 sets the verdict from pytest's return code, and it
    # is rendered, never re-derived from the output's prose. N5 routes a
    # skip_e2e run straight here, past N6, so the flag is read here as well.
    e2e_verdict = (
        "skipped" if state.get("skip_e2e") else (state.get("e2e_verdict") or "")
    )

    print(f"    Issue: #{issue_number}")
    print(f"    Tests: {passed_count}/{test_count} passed")
    # #4436: N5 judges changed lines. With none to judge the number is the
    # whole-file figure, which decided nothing, and the report says so.
    coverage_scope = (
        "changed lines" if state.get("coverage_judged", True)
        else "whole files, not judged"
    )
    print(f"    Coverage ({coverage_scope}): {coverage_achieved:.1f}%")
    print(f"    Iterations: {iteration_count}")

    # Create metadata
    metadata: TestReportMetadata = {
        "issue_number": issue_number,
        "lld_path": lld_path,
        "completed_at": datetime.now().isoformat(),
        "test_files": test_files,
        "implementation_files": implementation_files,
        "coverage_achieved": coverage_achieved,
        "coverage_target": coverage_target,
        "coverage_scope": coverage_scope,
        "total_iterations": iteration_count,
        "test_count": test_count,
        "passed_count": passed_count,
        "failed_count": failed_count,
        "e2e_verdict": e2e_verdict,
    }

    skipped_projects = list(state.get("full_suite_skipped_projects") or [])
    if skipped_projects:
        impl_report_str = state.get("implementation_report_path") or ""
        if impl_report_str:
            append_skipped_projects_to_implementation_report(
                Path(impl_report_str),
                skipped_projects,
            )

    # Generate test report
    report_path = generate_test_report(
        issue_number=issue_number,
        metadata=metadata,
        test_output=green_output,
        repo_root=repo_root,
        skipped_projects=skipped_projects or None,
    )
    print(f"    Test report: {report_path}")

    # Save to audit trail
    if audit_dir.exists():
        file_num = next_file_number(audit_dir)
        save_test_report_metadata(audit_dir, file_num, metadata)

        # Save summary
        file_num = next_file_number(audit_dir)
        summary = _generate_summary(metadata)
        save_audit_file(audit_dir, file_num, "summary.md", summary)

    # Print token budget summary if applicable
    token_summary = budget_summary(state)
    if token_summary:
        print(f"\n    {token_summary.replace(chr(10), chr(10) + '    ')}")

        # Save budget summary to audit trail
        if audit_dir.exists():
            file_num = next_file_number(audit_dir)
            save_audit_file(audit_dir, file_num, "token-budget.md", token_summary)

    # Archive workflow artifacts (LLD and reports)
    archival_result = _archive_workflow_artifacts(state, failed_count)
    archived_files = archival_result["archived"]

    if archived_files:
        print("\n    Archived artifacts:")
        for file_path in archived_files:
            print(f"      - {file_path}")
    if archival_result["skipped"]:
        print("\n    Not archived (not under an active/ directory):")
        for file_path in archival_result["skipped"]:
            print(f"      - {file_path}")

    # Issue #100: Move lineage from active/ to done/
    # #4526: and the state follows it. Every node after this one, and a HALT,
    # reads audit_dir: N8 recreated the old path, and a halt could not write
    # its evidence or its contract into a folder that had moved. #4259: an
    # existing done/ folder is merged non-destructively and active/ removed;
    # the guard still checks `not audit_dir.exists()` before redirecting state.
    moved: dict[str, str] = {}
    if audit_dir.exists():
        done_dir = move_lineage_to_done(audit_dir, repo_root)
        if not audit_dir.exists():
            moved["audit_dir"] = str(done_dir)

    # Issue #511: Include cost data in completion event
    # Issue #513: First-pass = all tests pass on iteration 1
    first_pass = iteration_count <= 1 and passed_count == test_count and test_count > 0
    node_costs = dict(state.get("node_costs", {}))
    cost_details: dict = {
        "first_pass": first_pass,
        "test_count": test_count,
        "passed_count": passed_count,
        "coverage": coverage_achieved,
        "iterations": iteration_count,
        "report_path": str(report_path),
        "archived_files": archived_files,
    }
    if node_costs:
        cost_details["total_cost_usd"] = round(sum(node_costs.values()), 6)
        cost_details["cost_by_node"] = {k: round(v, 6) for k, v in node_costs.items()}

    # Log workflow completion
    log_workflow_execution(
        target_repo=repo_root,
        issue_number=issue_number,
        workflow_type="testing",
        event="complete",
        details=cost_details,
    )

    print(f"\n    Testing workflow COMPLETE for issue #{issue_number}!")
    print(f"    Report: {report_path}")

    return {
        "test_report_path": str(report_path),
        "archived_files": archived_files,
        # #2677: the only place this is ever set. The line above prints
        # "Testing workflow COMPLETE"; this is that same claim in a field the
        # orchestrator can read, so a run that never reached N7 cannot be
        # recorded as a passed impl stage however quietly it ended.
        "workflow_status": "completed",
        "error_message": "",
        **moved,
    }


def _generate_summary(metadata: TestReportMetadata) -> str:
    """Generate a summary markdown for the audit trail.

    Args:
        metadata: Test report metadata.

    Returns:
        Summary markdown string.
    """
    e2e_status = _e2e_status_label(metadata["e2e_verdict"])

    return f"""# Testing Workflow Summary

## Issue #{metadata["issue_number"]}

**Completed:** {metadata["completed_at"]}

## Results

| Metric | Value |
|--------|-------|
| Total Tests | {metadata["test_count"]} |
| Passed | {metadata["passed_count"]} |
| Failed | {metadata["failed_count"]} |
| Coverage ({metadata["coverage_scope"]}) | {metadata["coverage_achieved"]:.1f}% |
| Target | {metadata["coverage_target"]}% |
| E2E Status | {e2e_status} |
| Iterations | {metadata["total_iterations"]} |

## Files

### Test Files
{chr(10).join(f"- {f}" for f in metadata["test_files"])}

### Implementation Files
{chr(10).join(f"- {f}" for f in metadata["implementation_files"])}

## LLD

{metadata["lld_path"]}

---

Generated by AssemblyZero TDD Testing Workflow
"""