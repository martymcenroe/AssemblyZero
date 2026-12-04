#!/usr/bin/env python3
"""CLI entry point for the Janitor workflow.

Usage:
    python tools/run_janitor_workflow.py [OPTIONS]

Options:
    --scope {all|links|worktrees|harvest|todo}  Probes to run (default: all)
    --auto-fix {true|false}                     Apply auto-fixes (default: true)
    --dry-run                                   Preview mode, no modifications
    --silent                                    Suppress stdout on success
    --create-pr                                 Create PR instead of direct commit
    --reporter {github|local}                   Report backend (default: github)

Exit codes (#3234: each failure class has its own, so a caller can branch on it):
    0  every finding fixed, or none found
    1  unfixable findings remain
    2  fatal: the workflow halted or raised
    3  the working directory is not inside a git repository

Every failure message goes to stderr, --silent or not: --silent quiets only
the summary a successful run prints on stdout.

Issue #94: Lu-Tze: The Janitor
"""

from __future__ import annotations

import argparse
import subprocess
import sys

from assemblyzero.core import alert
from assemblyzero.workflows.janitor.graph import build_janitor_graph
from assemblyzero.workflows.janitor.state import JanitorState, ProbeScope

ALL_SCOPES: list[ProbeScope] = ["links", "worktrees", "harvest", "todo"]
VALID_SCOPES = ["all"] + ALL_SCOPES

# #3234: a wrong working directory and a crash inside the graph returned the
# same 2. The graph's own HALT node sets EXIT_FATAL, so a crash keeps it.
EXIT_CLEAN = 0
EXIT_UNFIXABLE = 1
EXIT_FATAL = 2
EXIT_NOT_A_GIT_REPO = 3


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(
        description="Janitor: Automated repository hygiene workflow"
    )
    parser.add_argument(
        "--scope",
        choices=VALID_SCOPES,
        default="all",
        help="Which probes to run (default: all)",
    )
    parser.add_argument(
        "--auto-fix",
        type=lambda v: v.lower() in ("true", "1", "yes"),
        default=True,
        help="Apply auto-fixes (default: true)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Preview mode — no file modifications or issue creation",
    )
    parser.add_argument(
        "--silent",
        action="store_true",
        default=False,
        help="Suppress stdout output on success",
    )
    parser.add_argument(
        "--create-pr",
        action="store_true",
        default=False,
        help="Create PR instead of direct commit",
    )
    parser.add_argument(
        "--reporter",
        choices=["github", "local"],
        default="github",
        help="Report backend (default: github)",
    )
    return parser.parse_args(argv)


def build_initial_state(args: argparse.Namespace) -> JanitorState:
    """Convert parsed CLI args into initial JanitorState."""
    # Determine repo root
    result = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        check=False,
    )
    repo_root = result.stdout.strip()
    if result.returncode != 0 or not repo_root:
        stderr_text = (result.stderr or "").strip()
        cause = (
            f"git rev-parse --show-toplevel failed (rc={result.returncode}): "
            f"{stderr_text or 'empty output'}"
        )
        alert.alert_operator(
            what="resolve git repository root for janitor workflow",
            where="tools/run_janitor_workflow.py build_initial_state",
            cause=cause,
            consequence="janitor workflow cannot initialize state; aborting",
        )
        raise RuntimeError(cause)

    # Determine scope
    scope: list[ProbeScope] = (
        ALL_SCOPES if args.scope == "all" else [args.scope]
    )

    return JanitorState(
        repo_root=repo_root,
        scope=scope,
        auto_fix=args.auto_fix,
        dry_run=args.dry_run,
        silent=args.silent,
        create_pr=args.create_pr,
        reporter_type=args.reporter,
        probe_results=[],
        all_findings=[],
        fix_actions=[],
        unfixable_findings=[],
        report_url=None,
        exit_code=0,
        halt_reason=None,
    )


def _print_summary(state: JanitorState) -> None:
    """Print a human-readable summary to stdout."""
    findings_count = len(state.get("all_findings", []))
    fix_count = len(state.get("fix_actions", []))
    unfixable_count = len(state.get("unfixable_findings", []))
    report_url = state.get("report_url")

    print("\n Janitor Summary:")
    print(f"   Findings:  {findings_count}")
    print(f"   Fixed:     {fix_count}")
    print(f"   Unfixable: {unfixable_count}")

    if report_url:
        print(f"   Report:    {report_url}")

    exit_code = state.get("exit_code", 0)
    halt_reason = state.get("halt_reason")
    if halt_reason or exit_code == 2:
        print(f"   Status:    [HALT] {halt_reason or 'Fatal error'}")
    elif exit_code == 0:
        print("   Status:    [PASS] All clean")
    else:
        print("   Status:    [WARN] Unfixable issues remain")


def _extract_exit_code(final_state: JanitorState) -> int:
    """Extract required exit_code from final_state; raise loudly if absent."""
    if "exit_code" not in final_state:
        alert.alert_operator(
            what="read janitor workflow exit code from final state",
            where="tools/run_janitor_workflow.py _extract_exit_code",
            cause="final_state dict missing required 'exit_code' key",
            consequence="refusing to default missing exit_code to 0",
        )
        raise KeyError("Janitor graph final_state missing required 'exit_code' key")
    return int(final_state["exit_code"])


def main(argv: list[str] | None = None) -> int:
    """Entry point. Build graph, execute, return exit code.

    Returns:
        EXIT_CLEAN (0) if all issues fixed or no issues found
        EXIT_UNFIXABLE (1) if unfixable issues remain
        EXIT_FATAL (2) if the workflow halted or raised
        EXIT_NOT_A_GIT_REPO (3) if the working directory is not inside a
            git repository

    Each failure writes its reason to stderr whether or not --silent is
    given (#3234).
    """
    args = parse_args(argv)

    # #3729 (ADR 0236): every failure alerts, so a run whose alert channel
    # cannot work refuses before its first node, --silent or not.
    alert.require_alert_channel("tools/run_janitor_workflow.py")

    # Validate git repo
    result = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        stderr_text = (result.stderr or "").strip()
        print(
            f"ERROR: not a git repository (rc={result.returncode}): {stderr_text}",
            file=sys.stderr,
        )
        alert.alert_operator(
            what="validate git repository before running janitor workflow",
            where="tools/run_janitor_workflow.py main",
            cause=f"git rev-parse failed (rc={result.returncode}): {stderr_text or 'not a git repository'}",
            consequence=f"janitor workflow aborted with exit code {EXIT_NOT_A_GIT_REPO}",
        )
        return EXIT_NOT_A_GIT_REPO

    try:
        initial_state = build_initial_state(args)
        graph = build_janitor_graph()
        final_state = graph.invoke(initial_state)

        if not args.silent:
            _print_summary(final_state)
    except Exception as e:  # noqa: BLE001
        print(f"ERROR: Fatal error ({type(e).__name__}): {e}", file=sys.stderr)
        alert.alert_operator(
            what="execute janitor workflow",
            where="tools/run_janitor_workflow.py main",
            cause=f"{type(e).__name__}: {e}",
            consequence=f"janitor workflow aborted with exit code {EXIT_FATAL}",
        )
        return EXIT_FATAL

    return _extract_exit_code(final_state)


if __name__ == "__main__":
    sys.exit(main())