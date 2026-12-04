"""Helper functions for N9 cleanup node.

Issue #180: N9 Cleanup Node - Worktree Removal, Lineage Archival, and Learning Summary

Pure-function helpers that are independently testable without mocking
LangGraph state machinery. All subprocess calls use SUBPROCESS_TIMEOUT
to prevent hanging.
"""

from __future__ import annotations

from assemblyzero.utils.shell import run_command
import logging
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

SUBPROCESS_TIMEOUT: int = 10  # seconds — max wait for gh/git CLI calls


class LineageReadError(RuntimeError):
    """A lineage artifact the learning summary needs cannot be read or does
    not parse (#3585). Raised, never returned: the summary would otherwise
    report a history missing an iteration, or one at 0.0% it never had."""


def _loud(message: str) -> None:
    """One ERROR line on stderr and in the log, at the point of failure."""
    import sys

    logger.error("[N9] %s", message)
    print(f"ERROR [N9] {message}", file=sys.stderr, flush=True)


@dataclass
class IterationSnapshot:
    """Captures coverage data from a single TDD iteration.

    ``coverage_pct`` is None when the artifact carries no coverage figure:
    nothing was measured, which is not 0.0% (#3018).
    """

    iteration: int
    coverage_pct: float | None
    missing_lines: list[str] = field(default_factory=list)
    root_cause: str = ""


@dataclass
class LearningSummaryData:
    """Structured data extracted from lineage artifacts before rendering to markdown."""

    issue_number: int
    outcome: str
    final_coverage: float
    target_coverage: float
    total_iterations: int
    stall_detected: bool
    stall_iteration: int | None
    iteration_snapshots: list[IterationSnapshot] = field(default_factory=list)
    key_artifacts: list[tuple[str, str]] = field(default_factory=list)
    what_worked: list[str] = field(default_factory=list)
    what_didnt_work: list[str] = field(default_factory=list)
    recommendations: list[str] = field(default_factory=list)


def check_pr_merged(pr_url: str) -> bool:
    """Check if a GitHub PR is merged using gh CLI.

    Args:
        pr_url: Full GitHub PR URL.

    Returns:
        True if PR state is MERGED, False otherwise.

    Raises:
        subprocess.CalledProcessError: If gh CLI invocation fails.
        subprocess.TimeoutExpired: If gh CLI exceeds SUBPROCESS_TIMEOUT.
        ValueError: If pr_url is empty or malformed.
    """
    if not pr_url:
        raise ValueError("pr_url cannot be empty")
    if "github.com" not in pr_url:
        raise ValueError(f"Malformed PR URL: {pr_url}")

    result = run_command(
        ["gh", "pr", "view", pr_url, "--json", "state", "--jq", ".state"],
        capture_output=True,
        text=True,
        timeout=SUBPROCESS_TIMEOUT,
    )
    if result.returncode != 0:
        raise subprocess.CalledProcessError(
            result.returncode, result.args, result.stdout, result.stderr
        )
    return result.stdout.strip() == "MERGED"


def _require_repo_root(repo_root: str | Path) -> Path:
    """Validate that a caller named the repository explicitly (#4298)."""
    if repo_root is None or not str(repo_root).strip():
        raise ValueError("repo_root is required and cannot be empty")
    return Path(repo_root)


def _normalize_worktree_path(path: str | Path) -> str:
    """Normalize a worktree path to match `git worktree list --porcelain` (#4298)."""
    raw = str(path).strip()
    if not raw:
        return ""
    return Path(raw).resolve(strict=False).as_posix()


def remove_worktree(repo_root: str | Path, worktree_path: str | Path) -> bool:
    """Remove a git worktree (without --force) belonging to ``repo_root``.

    Args:
        repo_root: Path to the repository that owns the worktree (#4298).
        worktree_path: Path to the worktree directory.

    Returns:
        True if worktree was removed successfully, False if it didn't exist.

    Raises:
        ValueError: If ``repo_root`` is empty.
        subprocess.CalledProcessError: If git worktree remove fails
            (e.g., dirty worktree).
        subprocess.TimeoutExpired: If git CLI exceeds SUBPROCESS_TIMEOUT.
    """
    repo = _require_repo_root(repo_root)
    worktree_path = Path(worktree_path)
    if not worktree_path.exists():
        logger.info("[N9] Worktree path does not exist: %s", worktree_path)
        return False

    result = run_command(
        ["git", "-C", str(repo), "worktree", "remove", str(worktree_path)],
        capture_output=True,
        text=True,
        timeout=SUBPROCESS_TIMEOUT,
    )
    if result.returncode != 0:
        raise subprocess.CalledProcessError(
            result.returncode, result.args, result.stdout, result.stderr
        )
    logger.info("[N9] Worktree removed: %s", worktree_path)
    return True


def get_worktree_branch(
    repo_root: str | Path, worktree_path: str | Path
) -> str | None:
    """Extract the branch name associated with a worktree of ``repo_root``.

    Args:
        repo_root: Path to the repository that owns the worktree (#4298).
        worktree_path: Path to the worktree directory.

    Returns:
        Branch name string, or None if worktree not found in git worktree list.

    Raises:
        ValueError: If ``repo_root`` is empty.
        subprocess.CalledProcessError: If `git worktree list` fails (#3585,
            ledger 0908 line 144). It used to log a WARNING and return None,
            which N9 read as "no branch to delete".
        subprocess.TimeoutExpired: If git CLI exceeds SUBPROCESS_TIMEOUT.
    """
    repo = _require_repo_root(repo_root)
    worktree_str = str(worktree_path)
    wt_candidate = Path(worktree_path)
    if not wt_candidate.is_absolute():
        wt_candidate = repo / wt_candidate
    target_norm = _normalize_worktree_path(wt_candidate)

    result = run_command(
        ["git", "-C", str(repo), "worktree", "list", "--porcelain"],
        capture_output=True,
        text=True,
        check=False,
        timeout=SUBPROCESS_TIMEOUT,
    )

    if result.returncode != 0:
        _loud(
            f"`git -C {repo} worktree list` failed (exit {result.returncode}), so the "
            f"branch of {worktree_str} is unknown: {(result.stderr or '').strip()}"
        )
        raise subprocess.CalledProcessError(
            result.returncode, result.args, result.stdout, result.stderr
        )

    # Parse porcelain output: blocks separated by blank lines
    current_worktree = None
    for line in result.stdout.splitlines():
        if line.startswith("worktree "):
            current_worktree = line[len("worktree "):]
        elif line.startswith("branch ") and current_worktree is not None and (
            current_worktree == worktree_str
            or _normalize_worktree_path(current_worktree) == target_norm
        ):
            branch_ref = line[len("branch "):]
            # Strip refs/heads/ prefix
            if branch_ref.startswith("refs/heads/"):
                return branch_ref[len("refs/heads/"):]
            return branch_ref

    return None


def delete_local_branch(repo_root: str | Path, branch_name: str) -> bool:
    """Delete a local git branch in ``repo_root`` using safe ``-d`` (refuses unmerged).

    Uses ``git -C <repo_root> branch -d`` (NOT ``-D``): ``-D`` is on the banned-commands
    list. ``-d`` refuses to delete a branch not reachable from HEAD, which is
    the intended safety net. Squash-merge orphans that ``-d`` refuses are
    retired by the caller via the ADR-0217 graft recipe, never a force delete.

    Args:
        repo_root: Path to the repository owning the branch (#4298).
        branch_name: Name of the branch to delete.

    Whether the branch exists is asked first, by exit code, with
    ``git rev-parse --verify --quiet refs/heads/<name>`` (#3022): exit 1 is an
    absent branch, and no delete runs. git's stderr decides nothing; it is
    translated by locale, and its prose once decided this (#3585).

    Returns:
        True if deleted, False if branch didn't exist.

    Raises:
        ValueError: If ``repo_root`` is empty.
        subprocess.CalledProcessError: If ``rev-parse`` exits other than 0 or
            1 (exit 128: ``repo_root`` is not a repository, which is never
            "already deleted"), or if ``git branch -d`` refuses a branch that
            exists (e.g. it is not merged, or is checked out elsewhere).
        subprocess.TimeoutExpired: If git CLI exceeds SUBPROCESS_TIMEOUT.
    """
    repo = _require_repo_root(repo_root)
    exists = run_command(
        ["git", "-C", str(repo), "rev-parse", "--verify", "--quiet",
         f"refs/heads/{branch_name}"],
        capture_output=True,
        text=True,
        check=False,
        timeout=SUBPROCESS_TIMEOUT,
    )
    if exists.returncode == 1:
        logger.info("[N9] Branch already gone: %s", branch_name)
        return False
    if exists.returncode != 0:
        _loud(
            f"`git -C {repo} rev-parse --verify --quiet refs/heads/{branch_name}` "
            f"failed (exit {exists.returncode}): {(exists.stderr or '').strip()}"
        )
        raise subprocess.CalledProcessError(
            exists.returncode, exists.args, exists.stdout, exists.stderr
        )
    try:
        run_command(
            ["git", "-C", str(repo), "branch", "-d", branch_name],
            capture_output=True,
            text=True,
            check=True,
            timeout=SUBPROCESS_TIMEOUT,
        )
    except subprocess.CalledProcessError as exc:
        _loud(
            f"`git -C {repo} branch -d {branch_name}` failed (exit {exc.returncode}): "
            f"{(exc.stderr or '').strip()}"
        )
        raise
    logger.info("[N9] Deleted local branch: %s", branch_name)
    return True


def archive_lineage(
    repo_root: Path,
    issue_number: int,
    lineage_suffix: str = "testing",
) -> Path | None:
    """Move lineage directory from active/ to done/.

    Args:
        repo_root: Path to the repository root.
        issue_number: GitHub issue number.
        lineage_suffix: Subdirectory suffix (default "testing").

    Returns:
        Path to the new done/ directory, or None if active dir didn't exist.

    Raises:
        OSError: If move operation fails.
    """
    dir_name = f"{issue_number}-{lineage_suffix}"
    active_dir = repo_root / "docs" / "lineage" / "active" / dir_name
    done_base = repo_root / "docs" / "lineage" / "done"

    if not active_dir.exists():
        logger.info("[N9] Active lineage dir not found: %s", active_dir)
        return None

    done_base.mkdir(parents=True, exist_ok=True)
    done_dir = done_base / dir_name

    if done_dir.exists():
        # Collision: append timestamp suffix
        timestamp = int(time.time())
        dir_name_ts = f"{dir_name}-{timestamp}"
        done_dir = done_base / dir_name_ts
        logger.warning(
            "[N9] done/ directory already exists, using suffix: %s", dir_name_ts
        )

    shutil.move(str(active_dir), str(done_dir))
    logger.info("[N9] Lineage archived: %s -> %s", active_dir, done_dir)
    return done_dir


def _numeric_prefix(name: str) -> int | None:
    """The number before a lineage file's first ``-``, or None (#3019)."""
    head, dash, _ = name.partition("-")
    if dash and head.isascii() and head.isdigit():
        return int(head)
    return None


def _lineage_order(path: Path) -> tuple[int, int, str]:
    """Sort key for lineage files: by the numeric value of the ``NNN-`` prefix,
    so ``10-`` follows ``2-``; files with no numeric prefix after every
    prefixed one; then by name (#3019). A plain name sort put ``10-`` first."""
    number = _numeric_prefix(path.name)
    if number is None:
        return (1, 0, path.name)
    return (0, number, path.name)


def _is_llm_exchange(name: str) -> bool:
    """True for a per-file prompt or response artifact (``NNN-prompt-...``,
    ``NNN-response-...``). Its name carries the source file's name, so one
    about ``check_coverage.py`` matched the coverage test and counted as a
    TDD iteration (#3019)."""
    if _numeric_prefix(name) is None:
        return False
    rest = name.partition("-")[2].lower()
    return rest.startswith(("prompt-", "response-"))


def extract_iteration_data(lineage_dir: Path) -> list[IterationSnapshot]:
    """Parse lineage artifacts to extract per-iteration coverage data.

    Scans for files matching patterns like *green-phase*, *coverage*,
    *failed-response* to reconstruct the iteration history.

    Args:
        lineage_dir: Path to the lineage directory (active or done).

    Returns:
        List of IterationSnapshot in chronological order. An artifact with no
        coverage line records None, "not measured" (#3018); it used to record
        0.0, so two such artifacts read as a stall.

    Raises:
        LineageReadError: an artifact cannot be read, or its coverage figure
            does not parse (#3585, ledger 0908 lines 277 and 288). The first
            used to drop the iteration; the second recorded 0.0%.
    """
    if not lineage_dir.exists():
        return []

    coverage_pattern = re.compile(r"[Cc]overage:\s*([\d.]+)%")
    alt_coverage_pattern = re.compile(r"([\d.]+)%\s*coverage")
    missing_pattern = re.compile(r"[Mm]issing(?:\s+lines)?:\s*(.+)")

    snapshots: list[IterationSnapshot] = []
    iteration = 0

    # Chronological: by the numeric value of the NNN- prefix (#3019)
    files = sorted(lineage_dir.iterdir(), key=_lineage_order)

    for file_path in files:
        if not file_path.is_file():
            continue

        name_lower = file_path.name.lower()
        if "green-phase" not in name_lower and "coverage" not in name_lower:
            continue
        # An LLM exchange about a file named for coverage is not a round (#3019)
        if _is_llm_exchange(file_path.name):
            continue

        try:
            content = file_path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            message = (
                f"lineage artifact {file_path} cannot be read for the learning "
                f"summary: {type(exc).__name__}: {exc}"
            )
            _loud(message)
            raise LineageReadError(message) from exc

        # Extract coverage percentage; None when no figure is found (#3018)
        coverage_pct: float | None = None
        match = coverage_pattern.search(content)
        if not match:
            match = alt_coverage_pattern.search(content)
        if match:
            try:
                coverage_pct = float(match.group(1))
            except ValueError as exc:
                message = (
                    f"lineage artifact {file_path} has a coverage figure that "
                    f"does not parse: {match.group(0)!r}"
                )
                _loud(message)
                raise LineageReadError(message) from exc

        # Extract missing lines
        missing_lines: list[str] = []
        missing_match = missing_pattern.search(content)
        if missing_match:
            missing_lines = [
                line.strip()
                for line in missing_match.group(1).split(",")
                if line.strip()
            ]

        iteration += 1
        snapshots.append(
            IterationSnapshot(
                iteration=iteration,
                coverage_pct=coverage_pct,
                missing_lines=missing_lines,
                root_cause="",
            )
        )

    return snapshots


def detect_stall(snapshots: list[IterationSnapshot]) -> tuple[bool, int | None]:
    """Detect if coverage stalled (same coverage for 2+ consecutive iterations).

    Only adjacent measurements are compared: a pair where either side is
    None (not measured) is skipped, so a stall is never claimed from
    artifacts that carried no figure (#3018).

    Args:
        snapshots: Ordered list of iteration snapshots.

    Returns:
        Tuple of (stall_detected, stall_iteration_number).
        stall_iteration_number is None if no stall detected.
    """
    if len(snapshots) < 2:
        return (False, None)

    for i in range(1, len(snapshots)):
        previous = snapshots[i - 1].coverage_pct
        current = snapshots[i].coverage_pct
        if previous is None or current is None:
            continue
        if current == previous:
            return (True, snapshots[i].iteration)

    return (False, None)


def build_learning_summary(
    lineage_dir: Path,
    issue_number: int,
    outcome: str,
    final_coverage: float,
    target_coverage: float,
) -> LearningSummaryData:
    """Build structured learning summary data from lineage artifacts.

    Args:
        lineage_dir: Path to the lineage directory.
        issue_number: GitHub issue number.
        outcome: "SUCCESS" or "FAILURE".
        final_coverage: Final test coverage percentage.
        target_coverage: Target coverage percentage.

    Returns:
        Populated LearningSummaryData instance.
    """
    snapshots = extract_iteration_data(lineage_dir)
    stall_detected, stall_iteration = detect_stall(snapshots)

    # Collect key artifacts
    key_artifacts: list[tuple[str, str]] = []
    if lineage_dir.exists():
        for f in sorted(lineage_dir.iterdir(), key=_lineage_order):
            if f.is_file() and f.name != "learning-summary.md":
                # Infer description from filename
                name_lower = f.name.lower()
                if "lld" in name_lower:
                    desc = "LLD document"
                elif "scaffold" in name_lower or "test" in name_lower:
                    desc = "Test scaffold"
                elif "green" in name_lower:
                    desc = "Green phase output"
                elif "red" in name_lower:
                    desc = "Red phase output"
                elif "coverage" in name_lower:
                    desc = "Coverage report"
                elif "failed" in name_lower:
                    desc = "Failed response"
                else:
                    desc = "Artifact"
                key_artifacts.append((f.name, desc))

    # Generate what_worked / what_didnt_work / recommendations
    what_worked: list[str] = []
    what_didnt_work: list[str] = []
    recommendations: list[str] = []

    total_iterations = len(snapshots) if snapshots else 0

    if outcome == "SUCCESS":
        what_worked.append(
            f"Coverage target achieved ({final_coverage}% >= {target_coverage}%)"
        )
        if total_iterations > 0:
            what_worked.append(
                f"TDD loop converged in {total_iterations} iteration(s)"
            )
    else:
        what_didnt_work.append(
            f"Coverage target not met ({final_coverage}% < {target_coverage}%)"
        )

    if stall_detected and stall_iteration is not None:
        what_didnt_work.append(
            f"Coverage stalled at iteration {stall_iteration}"
        )
        recommendations.append(
            "Consider splitting complex functions for easier testing when coverage stalls"
        )

    if total_iterations >= 3:
        recommendations.append(
            "High iteration count — consider improving test scaffold specificity"
        )

    if not recommendations:
        recommendations.append(
            "No specific recommendations — workflow completed as expected"
        )

    return LearningSummaryData(
        issue_number=issue_number,
        outcome=outcome,
        final_coverage=final_coverage,
        target_coverage=target_coverage,
        total_iterations=total_iterations,
        stall_detected=stall_detected,
        stall_iteration=stall_iteration,
        iteration_snapshots=snapshots,
        key_artifacts=key_artifacts,
        what_worked=what_worked,
        what_didnt_work=what_didnt_work,
        recommendations=recommendations,
    )


def render_learning_summary(data: LearningSummaryData) -> str:
    """Render LearningSummaryData to markdown string.

    The output format is versioned (Format Version: 1.0) and documented
    for stable consumption by future learning agents.

    Args:
        data: Structured learning summary data.

    Returns:
        Complete markdown string for learning-summary.md.
    """
    lines: list[str] = []

    lines.append(f"# Learning Summary \u2014 Issue #{data.issue_number}")
    lines.append("")
    lines.append("## Format Version: 1.0")
    lines.append("")
    lines.append("## Outcome")
    lines.append("")
    lines.append(f"- **Result:** {data.outcome}")
    lines.append(f"- **Final Coverage:** {data.final_coverage}%")
    lines.append(f"- **Target Coverage:** {data.target_coverage}%")
    lines.append(f"- **Total Iterations:** {data.total_iterations}")
    lines.append("")

    # Coverage Gap Analysis
    lines.append("## Coverage Gap Analysis")
    lines.append("")
    if data.iteration_snapshots:
        lines.append("| Iteration | Coverage | Missing Lines |")
        lines.append("|-----------|----------|---------------|")
        for snap in data.iteration_snapshots:
            missing = ", ".join(snap.missing_lines) if snap.missing_lines else "\u2014"
            # Not measured is a dash, never "0.0%" or "None%" (#3018).
            coverage = "\u2014" if snap.coverage_pct is None else f"{snap.coverage_pct}%"
            lines.append(f"| {snap.iteration} | {coverage} | {missing} |")
    else:
        lines.append("No iteration data available.")
    lines.append("")

    # Stall Analysis
    lines.append("## Stall Analysis")
    lines.append("")
    lines.append(f"- **Stall detected:** {'Yes' if data.stall_detected else 'No'}")
    if data.stall_detected and data.stall_iteration is not None:
        lines.append(f"- **Stall iteration:** {data.stall_iteration}")
    lines.append("")

    # Key Artifacts
    lines.append("## Key Artifacts")
    lines.append("")
    if data.key_artifacts:
        lines.append("| File | Description |")
        lines.append("|------|-------------|")
        for filename, desc in data.key_artifacts:
            lines.append(f"| {filename} | {desc} |")
    else:
        lines.append("No artifacts found.")
    lines.append("")

    # What Worked
    lines.append("## What Worked")
    lines.append("")
    if data.what_worked:
        for item in data.what_worked:
            lines.append(f"- {item}")
    else:
        lines.append("- (none recorded)")
    lines.append("")

    # What Didn't Work
    lines.append("## What Didn't Work")
    lines.append("")
    if data.what_didnt_work:
        for item in data.what_didnt_work:
            lines.append(f"- {item}")
    else:
        lines.append("- (none recorded)")
    lines.append("")

    # Recommendations
    lines.append("## Recommendations")
    lines.append("")
    if data.recommendations:
        for item in data.recommendations:
            lines.append(f"- {item}")
    else:
        lines.append("- (none)")
    lines.append("")

    return "\n".join(lines)


def write_learning_summary(lineage_dir: Path, content: str) -> Path:
    """Write learning summary markdown to the lineage directory.

    Args:
        lineage_dir: Path to the lineage directory (active/ or done/).
        content: Markdown content string.

    Returns:
        Path to the written learning-summary.md file.
    """
    summary_path = lineage_dir / "learning-summary.md"
    # UTF-8, as this module reads its inputs (#3020): left to the locale, the
    # title's em dash is written as cp1252 0x97 on Windows.
    summary_path.write_text(content, encoding="utf-8")
    logger.info("[N9] Learning summary written to: %s", summary_path)
    return summary_path
