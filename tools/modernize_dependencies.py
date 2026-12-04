#!/usr/bin/env python3
"""Dependency Modernization Tool.

Issue #351: Automates the tedious cycle of checking outdated dependencies,
updating them one-by-one, running tests, and committing or rolling back.

Usage:
    poetry run python tools/modernize_dependencies.py [OPTIONS]

A bare run is a dry run: it lists what would be updated and writes the report,
and changes nothing (#3200). Only ``--apply`` runs ``poetry add``, reinstalls,
tests and commits, and it refuses before touching anything unless the
checked-out branch is the one ``--branch`` names, that branch is not a default
branch, and the working tree is clean (#3202). Cut a worktree for the run, for
example ``git worktree add --relative-paths -b <N>-deps ../<repo>-<N> origin/main``.

Options:
    --apply         Update, test and commit each package (default: dry run)
    --issue N       Required with --apply; each commit message ends (Closes #N)
    --branch NAME   Required with --apply; must be the checked-out branch
    --dry-run       The default; accepted for explicitness, refused with --apply
    --package NAME  Update only a specific package
    --report-only   Only generate the outdated report, don't update
    --report-file   Path for JSON report (default: docs/reports/dep-modernization-{timestamp}.json)
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import NoReturn

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from assemblyzero.core import alert


class ModernizationError(RuntimeError):
    """Raised when a modernization command fails loudly and has alerted."""


# The rollback reinstall's limit; a cold install that must resolve and download
# can approach it, so its expiry is handled, not left to propagate (#3203).
ROLLBACK_INSTALL_TIMEOUT_SECONDS = 300

# Branch names --apply refuses whatever the remote says; the remote's own
# default (origin/HEAD), when the clone records one, is refused as well (#3202).
DEFAULT_BRANCH_NAMES = ("main", "master")

# Where a run writes its report when --report-file is not given:
# docs/reports/dep-modernization-<timestamp>.json. That path is inside the
# tracked tree and not ignored, so the dirty-tree guard passes over untracked
# files of exactly this shape; otherwise a dry run would refuse the --apply
# that follows it in the same checkout (#4907).
REPORT_DIR = ("docs", "reports")
REPORT_PREFIX = "dep-modernization-"
REPORT_SUFFIX = ".json"


def _text(value: str | bytes | None) -> str:
    """Captured output as text: TimeoutExpired carries bytes on POSIX."""
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def discover_outdated(repo_root: Path) -> list[dict]:
    """Parse `poetry show --outdated --top-level` for outdated packages.

    Args:
        repo_root: Repository root (where pyproject.toml lives).

    Returns:
        List of dicts with keys: name, current, latest, description.
    """
    result = subprocess.run(
        ["poetry", "show", "--outdated", "--top-level"],
        check=False,
        capture_output=True,
        text=True,
        cwd=str(repo_root),
        timeout=120,
    )

    if result.returncode != 0:
        detail = (result.stderr or result.stdout or f"exit code {result.returncode}").strip()
        msg = f"ERROR: poetry show --outdated failed (rc={result.returncode}): {detail}"
        print(msg, file=sys.stderr)
        alert.alert_operator(
            what="poetry show --outdated failed",
            where="tools/modernize_dependencies.py:discover_outdated",
            cause=f"rc={result.returncode}: {detail}",
            consequence="stopped dependency modernization; will exit 1",
            repo=str(repo_root),
        )
        raise ModernizationError(msg)

    packages = []
    for line in result.stdout.strip().splitlines():
        # Format: "package-name    current    latest    description..."
        # Some lines may have (!) markers for semver-incompatible updates
        parts = line.split()
        if len(parts) >= 3:
            name = parts[0]
            # Skip header-like lines
            if name.startswith("-") or name == "name":
                continue
            current = parts[1]
            # Handle (!) marker: latest might be at index 2 or 3
            latest_idx = 2
            if parts[latest_idx] == "(!)":
                latest_idx = 3
            if latest_idx < len(parts):
                latest = parts[latest_idx]
            else:
                continue
            description = " ".join(parts[latest_idx + 1:]) if len(parts) > latest_idx + 1 else ""
            packages.append({
                "name": name,
                "current": current,
                "latest": latest,
                "description": description,
            })

    return packages


def save_lockfiles(repo_root: Path) -> tuple[str, str]:
    """Save current pyproject.toml and poetry.lock content for rollback.

    Returns:
        Tuple of (pyproject_content, lock_content).
    """
    pyproject = repo_root / "pyproject.toml"
    lock = repo_root / "poetry.lock"
    return (
        pyproject.read_text(encoding="utf-8"),
        lock.read_text(encoding="utf-8") if lock.exists() else "",
    )


def restore_lockfiles(repo_root: Path, pyproject_content: str, lock_content: str) -> None:
    """Restore pyproject.toml and poetry.lock from saved content."""
    (repo_root / "pyproject.toml").write_text(pyproject_content, encoding="utf-8")
    lock_path = repo_root / "poetry.lock"
    if lock_content:
        lock_path.write_text(lock_content, encoding="utf-8")

    # Reinstall to sync the venv with restored lockfile
    try:
        result = subprocess.run(
            ["poetry", "install", "--no-interaction"],
            check=False,
            capture_output=True,
            text=True,
            cwd=str(repo_root),
            timeout=ROLLBACK_INSTALL_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as exc:
        detail = (_text(exc.stderr) or _text(exc.stdout) or "no output captured").strip()
        msg = (
            f"ERROR: rollback poetry install timed out after {ROLLBACK_INSTALL_TIMEOUT_SECONDS}s: "
            f"{detail}"
        )
        print(msg, file=sys.stderr)
        alert.alert_operator(
            what="Rollback poetry install timed out after lockfile restore",
            where="tools/modernize_dependencies.py:restore_lockfiles",
            cause=f"timeout={ROLLBACK_INSTALL_TIMEOUT_SECONDS}s: {detail}",
            consequence="venv may not match restored lockfile; stopped dependency modernization",
            repo=str(repo_root),
        )
        raise ModernizationError(msg) from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or f"exit code {result.returncode}").strip()
        msg = f"ERROR: rollback poetry install failed (rc={result.returncode}): {detail}"
        print(msg, file=sys.stderr)
        alert.alert_operator(
            what="Rollback poetry install failed after lockfile restore",
            where="tools/modernize_dependencies.py:restore_lockfiles",
            cause=f"rc={result.returncode}: {detail}",
            consequence="venv may not match restored lockfile; stopped dependency modernization",
            repo=str(repo_root),
        )
        raise ModernizationError(msg)


def update_package(repo_root: Path, package_name: str) -> tuple[bool, str]:
    """Run `poetry add package@latest` for a single package.

    Returns:
        Tuple of (success, output_or_error).
    """
    result = subprocess.run(
        ["poetry", "add", f"{package_name}@latest", "--no-interaction"],
        check=False,
        capture_output=True,
        text=True,
        cwd=str(repo_root),
        timeout=300,
    )
    output = result.stdout + result.stderr
    return result.returncode == 0, output.strip()


def run_tests(repo_root: Path) -> tuple[bool, str]:
    """Run the test suite to verify the update didn't break anything.

    Returns:
        Tuple of (passed, output).
    """
    result = subprocess.run(
        ["poetry", "run", "pytest", "--tb=short", "-q"],
        check=False,
        capture_output=True,
        text=True,
        cwd=str(repo_root),
        timeout=600,
    )
    output = result.stdout + result.stderr
    return result.returncode == 0, output.strip()


def commit_update(
    repo_root: Path,
    package_name: str,
    old_version: str,
    new_version: str,
    *,
    issue: int,
) -> tuple[bool, str]:
    """Commit the updated pyproject.toml and poetry.lock, closing ``issue`` (#3201).

    Raises:
        ModernizationError: ``git add`` failed (after alerting); its stderr is
            in the message, which the caller writes into the report (#3204).

    Returns:
        Tuple of (committed, git's output when the commit failed).
    """
    # Stage files
    add_result = subprocess.run(
        ["git", "add", "pyproject.toml", "poetry.lock"],
        check=False,
        capture_output=True,
        text=True,
        cwd=str(repo_root),
    )
    if add_result.returncode != 0:
        detail = (add_result.stderr or add_result.stdout or f"exit code {add_result.returncode}").strip()
        msg = f"ERROR: git add failed for {package_name} (rc={add_result.returncode}): {detail}"
        print(msg, file=sys.stderr)
        alert.alert_operator(
            what=f"git add failed while committing {package_name}",
            where="tools/modernize_dependencies.py:commit_update",
            cause=f"rc={add_result.returncode}: {detail}",
            consequence="stopped dependency modernization before commit",
            repo=str(repo_root),
        )
        raise ModernizationError(msg)

    # Commit
    msg = f"deps: update {package_name} {old_version} -> {new_version} (Closes #{issue})"
    result = subprocess.run(
        ["git", "commit", "-m", msg],
        check=False,
        capture_output=True,
        text=True,
        cwd=str(repo_root),
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or f"exit code {result.returncode}").strip()
        print(
            f"ERROR: git commit failed for {package_name} (rc={result.returncode}): {detail}",
            file=sys.stderr,
        )
        return False, f"rc={result.returncode}: {detail}"
    return True, ""


def _git_read(repo_root: Path, *args: str) -> str:
    """Run a read-only git command; a failure alerts and stops the run."""
    result = subprocess.run(
        ["git", *args],
        check=False,
        capture_output=True,
        text=True,
        cwd=str(repo_root),
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or f"exit code {result.returncode}").strip()
        msg = f"ERROR: git {' '.join(args)} failed (rc={result.returncode}): {detail}"
        print(msg, file=sys.stderr)
        alert.alert_operator(
            what=f"git {' '.join(args)} failed before --apply",
            where="tools/modernize_dependencies.py:_git_read",
            cause=f"rc={result.returncode}: {detail}",
            consequence="refused --apply before any change; will exit 1",
            repo=str(repo_root),
        )
        raise ModernizationError(msg)
    return result.stdout


def _refuse(repo_root: Path, reason: str) -> NoReturn:
    """Refuse an --apply run before any change: print, alert, raise."""
    msg = f"ERROR: refusing --apply: {reason}"
    print(msg, file=sys.stderr)
    alert.alert_operator(
        what="modernize_dependencies refused --apply",
        where="tools/modernize_dependencies.py:check_apply_preconditions",
        cause=reason,
        consequence="nothing was changed; will exit 1",
        repo=str(repo_root),
    )
    raise ModernizationError(msg)


def _default_branches(repo_root: Path) -> set[str]:
    """``DEFAULT_BRANCH_NAMES`` plus the remote's recorded default, if any.

    ``git symbolic-ref`` exits 1 when the clone records no ``origin/HEAD``;
    the fixed names are still refused, so nothing is relaxed by its absence.
    """
    names = set(DEFAULT_BRANCH_NAMES)
    result = subprocess.run(
        ["git", "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"],
        check=False,
        capture_output=True,
        text=True,
        cwd=str(repo_root),
    )
    remote_head = result.stdout.strip()
    if result.returncode == 0 and remote_head.startswith("origin/"):
        names.add(remote_head.removeprefix("origin/"))
    return names


def _is_own_default_report(status_line: str) -> bool:
    """True for an untracked ``docs/reports/dep-modernization-*.json`` status line (#4907).

    Only an untracked file (``??``) directly in ``REPORT_DIR`` whose name has
    the default report's prefix and suffix qualifies. A modified or staged
    report, a report elsewhere, and a ``--report-file`` written inside the
    checkout under another name are ordinary dirty paths.
    """
    if not status_line.startswith("?? "):
        return False
    path = PurePosixPath(status_line[3:])
    return (
        path.parent == PurePosixPath(*REPORT_DIR)
        and path.name.startswith(REPORT_PREFIX)
        and path.name.endswith(REPORT_SUFFIX)
    )


def check_apply_preconditions(repo_root: Path, branch: str) -> None:
    """Refuse --apply unless the checkout is safe to commit on (#3202).

    The checked-out branch must be the one ``branch`` names, must not be a
    default branch, and the working tree must be clean. The tool creates no
    branch itself: a run belongs in a worktree cut for it.

    "Clean" passes over this tool's own untracked default reports
    (``docs/reports/dep-modernization-*.json``), so a dry run followed by
    ``--apply`` in the same checkout is not refused for the dry run's report;
    the default path stays where it was (#4907). Untracked files are listed
    one by one (``--untracked-files=all``), so a report in a new, untracked
    ``docs/reports`` is seen as itself rather than as ``docs/``. Every other
    untracked or modified path still refuses, each line named.

    Raises:
        ModernizationError: a precondition failed (after alerting).
    """
    current = _git_read(repo_root, "branch", "--show-current").strip()
    if not current:
        _refuse(repo_root, "HEAD is detached; check out the run's branch in a worktree")
    if current != branch:
        _refuse(
            repo_root,
            f"checked-out branch is {current!r}, but --branch names {branch!r}",
        )
    if current in _default_branches(repo_root):
        _refuse(
            repo_root,
            f"{current!r} is a default branch; cut a worktree on a branch for this run",
        )
    status = _git_read(repo_root, "status", "--short", "--untracked-files=all")
    dirty = [line for line in status.splitlines() if line and not _is_own_default_report(line)]
    if dirty:
        _refuse(repo_root, "working tree is not clean: " + "; ".join(dirty))


def _empty_summary(total: int) -> dict:
    return {"total": total, "updated": 0, "uncommitted": 0, "failed": 0, "skipped": 0}


def _print_summary(report: dict) -> None:
    s = report["summary"]
    print(
        f"\nSummary: {s['updated']} updated, {s['uncommitted']} uncommitted, "
        f"{s['failed']} failed, {s['skipped']} skipped out of {s['total']}"
    )


def modernize(
    repo_root: Path,
    *,
    apply: bool = False,
    issue: int | None = None,
    branch: str | None = None,
    package_filter: str | None = None,
    report_only: bool = False,
    report_file: Path | None = None,
) -> dict:
    """Main modernization loop.

    Args:
        repo_root: Repository root path.
        apply: If True, update, test and commit; otherwise a dry run (#3200).
        issue: Issue each commit closes; required with ``apply`` (#3201).
        branch: The checked-out branch to commit on; required with ``apply``
            and checked by ``check_apply_preconditions`` (#3202).
        package_filter: If set, only update this package.
        report_only: If True, only generate the report.
        report_file: Path for the JSON report.

    Raises:
        ValueError: ``apply`` without ``issue`` or ``branch``, or with ``report_only``.
        ModernizationError: a precondition refused the run, or the run stopped
            mid-loop; in the latter case the report is written first (#3203, #3204).

    Returns:
        Report dict with results.
    """
    if apply:
        if issue is None or branch is None:
            raise ValueError("apply=True requires both issue and branch")
        if report_only:
            raise ValueError("apply=True cannot be combined with report_only")
        check_apply_preconditions(repo_root, branch)

    print("Discovering outdated dependencies...")
    outdated = discover_outdated(repo_root)

    if package_filter:
        outdated = [p for p in outdated if p["name"] == package_filter]

    if not outdated:
        print("All dependencies are up to date!")
        return {"packages": [], "summary": _empty_summary(0)}

    print(f"Found {len(outdated)} outdated package(s):")
    for pkg in outdated:
        print(f"  {pkg['name']}: {pkg['current']} -> {pkg['latest']}")

    report = {
        "timestamp": datetime.now(UTC).isoformat(),
        "repo": str(repo_root),
        "packages": [],
        "summary": _empty_summary(len(outdated)),
    }

    if not apply:
        for pkg in outdated:
            report["packages"].append({
                "name": pkg["name"],
                "current": pkg["current"],
                "latest": pkg["latest"],
                "status": "report_only" if report_only else "dry_run",
            })
        report["summary"]["skipped"] = len(outdated)
        _save_report(report, repo_root, report_file)
        if not report_only:
            print("\nDry run: nothing was changed. Pass --apply --issue N --branch NAME to update.")
        return report

    try:
        _update_loop(repo_root, outdated, report, issue=issue)
    except ModernizationError:
        # The entry naming the package and stage is already in the report;
        # write it before the run stops so the operator learns where (#3203).
        _save_report(report, repo_root, report_file)
        _print_summary(report)
        raise

    _save_report(report, repo_root, report_file)
    _print_summary(report)
    return report


def _update_loop(repo_root: Path, outdated: list[dict], report: dict, *, issue: int) -> None:
    """Update, test and commit each package in turn, recording each outcome.

    A ``ModernizationError`` from a rollback or from ``git add`` is recorded as
    the package's entry (``rollback_failed`` or ``stage_failed``, with the
    error) before it propagates (#3203, #3204).
    """
    for pkg in outdated:
        name = pkg["name"]
        entry = {"name": name, "current": pkg["current"], "latest": pkg["latest"]}
        print(f"\nUpdating {name} ({pkg['current']} -> {pkg['latest']})...")

        # Save state for rollback
        saved = save_lockfiles(repo_root)

        # Try to update
        success, add_output = update_package(repo_root, name)
        if not success:
            print(f"ERROR: poetry add failed for {name}: {add_output[:200]}", file=sys.stderr)
            alert.alert_operator(
                what=f"poetry add failed for {name}",
                where="tools/modernize_dependencies.py:modernize",
                cause=add_output[:500] or "poetry add returned non-zero",
                consequence=f"rolled back {name} and recorded add_failed; run will exit 1",
                repo=str(repo_root),
            )
            _rollback(repo_root, saved, entry, report)
            report["packages"].append({**entry, "status": "add_failed", "error": add_output[:500]})
            report["summary"]["failed"] += 1
            continue

        # Run tests
        tests_passed, test_output = run_tests(repo_root)
        if not tests_passed:
            print(f"ERROR: tests failed after updating {name}; rolling back", file=sys.stderr)
            alert.alert_operator(
                what=f"Tests failed after updating {name}",
                where="tools/modernize_dependencies.py:modernize",
                cause=test_output[-500:] or "pytest returned non-zero",
                consequence=f"rolled back {name} and recorded tests_failed; run will exit 1",
                repo=str(repo_root),
            )
            _rollback(repo_root, saved, entry, report)
            report["packages"].append({**entry, "status": "tests_failed", "error": test_output[-500:]})
            report["summary"]["failed"] += 1
            continue

        # Commit
        try:
            committed, commit_detail = commit_update(
                repo_root, name, pkg["current"], pkg["latest"], issue=issue
            )
        except ModernizationError as exc:
            report["packages"].append({**entry, "status": "stage_failed", "error": str(exc)})
            report["summary"]["failed"] += 1
            raise
        if not committed:
            msg = (
                f"ERROR: git commit failed after updating {name} "
                f"({pkg['current']} -> {pkg['latest']}): {commit_detail}"
            )
            print(msg, file=sys.stderr)
            print(
                f"  NOT COMMITTED: {name} {pkg['latest']} passed tests; pyproject.toml "
                "and poetry.lock are left changed in the working tree"
            )
            alert.alert_operator(
                what=f"git commit failed after updating {name}",
                where="tools/modernize_dependencies.py:modernize",
                cause=commit_detail,
                consequence=(
                    "recorded commit_failed under 'uncommitted'; tested changes left in the "
                    "working tree; stopped remaining updates and will exit 1"
                ),
                repo=str(repo_root),
            )
            report["packages"].append({**entry, "status": "commit_failed", "error": commit_detail})
            report["summary"]["uncommitted"] += 1
            break

        print(f"  OK: {name} updated to {pkg['latest']}")
        report["packages"].append({**entry, "status": "updated"})
        report["summary"]["updated"] += 1


def _rollback(repo_root: Path, saved: tuple[str, str], entry: dict, report: dict) -> None:
    """Restore the saved lockfiles; a failed restore is recorded, then propagates (#3203)."""
    try:
        restore_lockfiles(repo_root, *saved)
    except ModernizationError as exc:
        report["packages"].append({**entry, "status": "rollback_failed", "error": str(exc)})
        report["summary"]["failed"] += 1
        raise


def _save_report(report: dict, repo_root: Path, report_file: Path | None) -> None:
    """Save the JSON report to disk."""
    if report_file is None:
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        reports_dir = repo_root.joinpath(*REPORT_DIR)
        reports_dir.mkdir(parents=True, exist_ok=True)
        report_file = reports_dir / f"{REPORT_PREFIX}{timestamp}{REPORT_SUFFIX}"

    report_file.parent.mkdir(parents=True, exist_ok=True)
    report_file.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"Report saved to: {report_file}")


def _issue_number(value: str) -> int:
    """argparse type for --issue: a positive issue number."""
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"--issue must be an issue number, got {value!r}") from None
    if number <= 0:
        raise argparse.ArgumentTypeError(f"--issue must be positive, got {number}")
    return number


def main(argv: list[str] | None = None) -> None:
    """CLI entry point."""
    parser = argparse.ArgumentParser(
        description="Dependency Modernization Tool (a dry run unless --apply is passed)"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--apply",
        action="store_true",
        help="Update, test and commit each package; needs --issue and --branch",
    )
    mode.add_argument(
        "--dry-run", action="store_true", help="Show what would be updated (the default)"
    )
    mode.add_argument("--report-only", action="store_true", help="Only generate outdated report")
    parser.add_argument(
        "--issue", type=_issue_number, help="Issue each commit closes; required with --apply"
    )
    parser.add_argument(
        "--branch", type=str, help="The checked-out branch to commit on; required with --apply"
    )
    parser.add_argument("--package", type=str, help="Update only this package")
    parser.add_argument("--report-file", type=Path, help="Path for JSON report")
    args = parser.parse_args(argv)
    if args.apply and args.issue is None:
        parser.error("--apply requires --issue N: every commit must close an issue (#3201)")
    if args.apply and not args.branch:
        parser.error(
            "--apply requires --branch NAME naming the checked-out, non-default branch (#3202)"
        )

    # Find repo root (assume we're running from it or a subdirectory)
    repo_root = Path.cwd()
    if not (repo_root / "pyproject.toml").exists():
        msg = f"ERROR: pyproject.toml not found in {repo_root}"
        print(msg, file=sys.stderr)
        alert.alert_operator(
            what="pyproject.toml not found",
            where="tools/modernize_dependencies.py:main",
            cause=msg,
            consequence="modernize_dependencies exited 1",
            repo=str(repo_root),
        )
        sys.exit(1)

    try:
        report = modernize(
            repo_root,
            apply=args.apply,
            issue=args.issue,
            branch=args.branch,
            package_filter=args.package,
            report_only=args.report_only,
            report_file=args.report_file,
        )
    except ModernizationError:
        sys.exit(1)
    except Exception as exc:  # noqa: BLE001
        cause = f"{type(exc).__name__}: {exc}"
        print(f"ERROR: modernize_dependencies failed: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="modernize_dependencies crashed with an unhandled exception",
            where="tools/modernize_dependencies.py:main",
            cause=cause,
            consequence="modernize_dependencies exited 1",
            repo=str(repo_root),
        )
        sys.exit(1)

    # Exit non-zero if any update failed or was left uncommitted (#3204)
    if report["summary"]["failed"] > 0 or report["summary"]["uncommitted"] > 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
