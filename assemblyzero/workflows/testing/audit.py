"""Audit trail utilities for TDD Testing Workflow.

Issue #101: Test Plan Reviewer
Issue #102: TDD Initialization

Provides functions for:
- Sequential file numbering (001, 002, 003...)
- Saving audit files (lld, test-plan, verdict, tests, etc.)
- Test report generation
- Workflow audit logging
"""

from assemblyzero.utils.shell import run_command
import json
import logging
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import TypedDict

# Module logger for GUARD messages
logger = logging.getLogger(__name__)


class WorkflowAuditError(RuntimeError):
    """An event could not be written to the workflow audit log (ADR 0236).
    Names the log, the event and the cause."""


def _loud(message: str) -> None:
    """One ERROR line on stderr and in the log (ADR 0236 property 1)."""
    logger.error("[AUDIT] %s", message)
    print(f"ERROR [AUDIT] {message}", file=sys.stderr, flush=True)


def gate_log(message: str) -> None:
    """Print a gate-level log message with wall-clock timestamp.

    Issue #372: Prefixes every gate transition with [HH:MM:SS] for timing.

    Args:
        message: The message to print (e.g., "[N4] Implementing code...").
    """
    now = datetime.now()
    timestamp = now.strftime("%H:%M:%S")
    print(f"[{timestamp}] {message}", flush=True)


class TestReportMetadata(TypedDict):
    __test__ = False
    """Schema for test-report.json metadata file."""

    issue_number: int
    lld_path: str
    completed_at: str  # ISO8601
    test_files: list[str]
    implementation_files: list[str]
    coverage_achieved: float
    coverage_target: int
    coverage_scope: str  # "changed lines", or "whole files, not judged" (#4436)
    total_iterations: int
    test_count: int
    passed_count: int
    failed_count: int
    # #3034: N6's verdict, "passed", "failed", "not_run", "skipped" or "".
    e2e_verdict: str


# #3034: the one word every document renders for an E2E verdict: the audit
# summary and the test report N7 writes, and the lessons file. A verdict no
# node wrote is "Unknown"; it is never guessed from pytest's output.
_E2E_STATUS_LABELS = {
    "passed": "Passed",
    "failed": "Failed",
    "not_run": "Not Run",
    "skipped": "Skipped",
}


def _e2e_status_label(verdict: str | None) -> str:
    """The label for an E2E verdict; "Unknown" when none was written."""
    return _E2E_STATUS_LABELS.get(verdict or "", "Unknown")


# Base directories relative to repo root
AUDIT_ACTIVE_DIR = Path("docs/lineage/active")
REPORTS_ACTIVE_DIR = Path("docs/reports/active")
# #1151: workflow audit log lives OUTSIDE any repo tree. Pre-#1151 this
# was `Path("docs/lineage/workflow-audit.jsonl")` -- a relative path that
# was joined onto target_repo by callers (line below), but resolves to
# cwd when called from a test/hook with cwd=worktree, dirtying every
# worktree the moment a workflow audit entry was written.
# Note for callers: `target_repo / WORKFLOW_AUDIT_FILE` now resolves to
# just the absolute path (Path semantics: joining onto an absolute path
# is a no-op), so workflow audit entries from ALL target_repos consolidate
# into one log. That's an architectural improvement -- each entry already
# carries `target_repo` as a field, so the consolidation loses no info.
WORKFLOW_AUDIT_FILE = Path.home() / ".claude" / "assemblyzero" / "workflow-audit.jsonl"


def get_repo_root() -> Path:
    """Detect repository root via git rev-parse.

    Returns:
        Path to repository root.

    Raises:
        RuntimeError: If not in a git repository.
    """
    result = run_command(
        ["git", "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    if result.returncode != 0:
        raise RuntimeError(f"Not in a git repository: {result.stderr.strip()}")
    return Path(result.stdout.strip())


def create_testing_audit_dir(issue_number: int, repo_root: Path | None = None) -> Path:
    """Create audit directory for this testing workflow.

    Args:
        issue_number: GitHub issue number.
        repo_root: Repository root path. Auto-detected if None.

    Returns:
        Path to created directory (docs/lineage/active/{issue_number}-testing/).
    """
    root = repo_root or get_repo_root()
    audit_dir = root / AUDIT_ACTIVE_DIR / f"{issue_number}-testing"

    audit_dir.mkdir(parents=True, exist_ok=True)
    return audit_dir


def next_file_number(audit_dir: Path) -> int:
    """Get next sequential file number.

    Scans audit_dir for NNN-*.* files and returns max + 1.

    Args:
        audit_dir: Path to the audit directory.

    Returns:
        Next file number (starts at 1 if directory is empty).

    Raises:
        FileNotFoundError: naming the directory, after an ERROR line, when it
            does not exist (ADR 0236). It used to answer 1, as if the
            directory were empty, and the file saved under that number had
            nowhere to go. Callers check or create the directory first.
    """
    if not audit_dir.is_dir():
        message = (
            f"the audit directory {audit_dir} does not exist, so no audit file "
            f"can be numbered or saved in it"
        )
        _loud(message)
        raise FileNotFoundError(message)

    max_num = 0
    for f in audit_dir.iterdir():
        if f.is_file():
            match = re.match(r"^(\d{3})-", f.name)
            if match:
                num = int(match.group(1))
                max_num = max(max_num, num)

    return max_num + 1


def save_audit_file(
    audit_dir: Path,
    number: int,
    suffix: str,
    content: str,
) -> Path:
    """Save an audit file with sequential numbering.

    Args:
        audit_dir: Path to the audit directory.
        number: File number (1-999).
        suffix: File suffix (e.g., "lld.md", "test-plan.md", "verdict.md").
        content: File content.

    Returns:
        Path to the saved file.
    """
    filename = f"{number:03d}-{suffix}"
    file_path = audit_dir / filename
    file_path.write_text(content, encoding="utf-8")
    return file_path


def save_test_report_metadata(
    audit_dir: Path,
    number: int,
    metadata: TestReportMetadata,
) -> Path:
    """Save test report metadata file.

    Args:
        audit_dir: Path to the audit directory.
        number: File number.
        metadata: Test report metadata.

    Returns:
        Path to the saved test-report.json file.
    """
    filename = f"{number:03d}-test-report.json"
    file_path = audit_dir / filename
    file_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    return file_path


def generate_test_report(
    issue_number: int,
    metadata: TestReportMetadata,
    test_output: str,
    repo_root: Path | None = None,
    skipped_projects: list[str] | None = None,
) -> Path:
    """Generate test report markdown file.

    Args:
        issue_number: GitHub issue number.
        metadata: Test report metadata.
        test_output: Raw pytest output.
        repo_root: Repository root path. Auto-detected if None.

    Returns:
        Path to generated report file.
    """
    root = repo_root or get_repo_root()
    reports_dir = root / REPORTS_ACTIVE_DIR
    reports_dir.mkdir(parents=True, exist_ok=True)

    report_path = reports_dir / f"{issue_number}-test-report.md"

    skipped_block = ""
    if skipped_projects:
        bullets = "\n".join(f"- {note}" for note in skipped_projects)
        skipped_block = (
            "\n## Full-Suite Skipped Projects\n\n"
            f"{bullets}\n"
        )

    # Generate markdown report
    report_content = f"""# Test Report: Issue #{issue_number}

**Generated:** {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}
**LLD:** {metadata["lld_path"]}

## Summary

| Metric | Value |
|--------|-------|
| Total Tests | {metadata["test_count"]} |
| Passed | {metadata["passed_count"]} |
| Failed | {metadata["failed_count"]} |
| Coverage ({metadata["coverage_scope"]}) | {metadata["coverage_achieved"]:.1f}% |
| Target | {metadata["coverage_target"]}% |
| E2E Status | {_e2e_status_label(metadata["e2e_verdict"])} |
| Iterations | {metadata["total_iterations"]} |

## Test Files

{chr(10).join(f"- `{f}`" for f in metadata["test_files"])}

## Implementation Files

{chr(10).join(f"- `{f}`" for f in metadata["implementation_files"])}
{skipped_block}
## Test Output

```
{test_output[:5000]}{"..." if len(test_output) > 5000 else ""}
```

---

Generated by AssemblyZero Testing Workflow
"""

    report_path.write_text(report_content, encoding="utf-8")
    return report_path


def log_workflow_execution(
    target_repo: Path,
    issue_number: int,
    workflow_type: str,
    event: str,
    details: dict | None = None,
) -> None:
    """Log workflow execution to central audit file.

    Creates a JSONL (JSON Lines) audit trail of all workflow executions.
    This enables post-hoc analysis of workflow runs, failures, and patterns.

    Args:
        target_repo: Path to the target repository.
        issue_number: GitHub issue number being processed.
        workflow_type: Type of workflow ("testing", "lld", "issue").
        event: Event type ("start", "complete", "error", "phase_complete").
        details: Optional dict with additional event details.

    Raises:
        WorkflowAuditError: naming the log, the event and the cause, after an
            ERROR line, when the log's directory cannot be made or the line
            cannot be appended (ADR 0236). The failure used to be a WARNING
            and the run went on, so the log silently lost the event. The run
            ends through its entry point's handler, which alerts.
    """
    log_file = target_repo / WORKFLOW_AUDIT_FILE

    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "workflow_type": workflow_type,
        "issue_number": issue_number,
        "target_repo": str(target_repo),
        "event": event,
    }

    if details:
        entry["details"] = details

    try:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
    except OSError as e:
        message = (
            f"the {workflow_type} workflow's {event!r} event for issue "
            f"#{issue_number} could not be written to the workflow audit log "
            f"{log_file}: {type(e).__name__}: {e}"
        )
        _loud(message)
        raise WorkflowAuditError(message) from e


#: pytest's closing line: its counts, then how long the run took. pytest
#: writes it last, between rules of `=` under `-v` and bare under `-q`:
#: `===== 1 failed, 104 passed, 2 warnings in 3.21s =====`.
_SUMMARY_LINE = re.compile(
    r"^=*\s*(?P<counts>\d+ [a-z]+(?: [a-z]+)?(?:, \d+ [a-z]+(?: [a-z]+)?)*)"
    r"(?: in [\d.]+s\b.*?)?\s*=*$"
)

#: The words on that line this parser keeps, and the key each fills.
_SUMMARY_KEYS = {
    "passed": "passed", "failed": "failed", "error": "errors",
    "errors": "errors", "skipped": "skipped",
}


def pytest_summary_counts(output: str) -> dict[str, int]:
    """The counts on pytest's closing line, or {} when there is none (#4525).

    Only that line is read. The counts used to be taken from anywhere in the
    output, so a failed test whose message quoted ruff's closing `Found 10
    errors.` added ten errors to its one failure, and the full-suite gate
    reported eleven regressions. Output with no closing line, a run that was
    killed or never started, counts nothing, and the gate's exit check says it
    cannot be read as clean.
    """
    for line in reversed(output.splitlines()):
        stripped = line.strip().strip("=").strip()
        if stripped.startswith("no tests ran"):
            return {}
        match = _SUMMARY_LINE.match(line.strip())
        if not match:
            continue
        counts: dict[str, int] = {}
        for item in match.group("counts").split(", "):
            number, word = item.split(" ", 1)
            key = _SUMMARY_KEYS.get(word)
            if key:
                counts[key] = int(number)
        return counts
    return {}


def parse_pytest_output(output: str) -> dict:
    """Parse pytest output to extract test results.

    Args:
        output: Raw pytest output string.

    Returns:
        Dict with passed, failed, error counts and coverage.
    """
    result = {
        "passed": 0,
        "failed": 0,
        "errors": 0,
        "skipped": 0,
        "coverage": None,
        "test_names": [],
    }

    result.update(pytest_summary_counts(output))

    # Parse coverage percentage: "TOTAL ... 85%"
    coverage_pattern = re.compile(r"TOTAL\s+\d+\s+\d+\s+(\d+)%")
    match = coverage_pattern.search(output)
    if match:
        result["coverage"] = float(match.group(1))

    # Parse individual test names
    test_pattern = re.compile(r"(test_\w+)\s+(PASSED|FAILED|ERROR|SKIPPED)")
    for match in test_pattern.finditer(output):
        result["test_names"].append({
            "name": match.group(1),
            "status": match.group(2).lower(),
        })

    return result
