#!/usr/bin/env python3
"""CLI entry point for the Janitor workflow.

Usage:
    python tools/run_janitor_workflow.py [OPTIONS]

Options:
    --scope {all|links|worktrees|harvest|todo}  Probes to run (default: all)
    --apply                                     Write the fixes and commit them
                                                (default: a dry run that writes,
                                                commits and files nothing)
    --auto-fix {true|false}                     Plan auto-fixes at all (default:
                                                true; any other value is refused)
    --silent                                    Suppress stdout on success
    --create-pr                                 With --apply: open a PR instead
                                                of committing directly
    --reporter {github|local}                   Report backend (default: github)

A mutating tool defaults to a dry run (#3235): without --apply no file is
changed, no worktree is pruned and nothing is committed. --dry-run is retired
and refused. A dry run files no report either: it prints the report of
unfixable findings on stdout instead (#4930).

--apply without --create-pr commits on the checked-out branch, so it refuses
the default branch (the one origin/HEAD names, and main or master whatever
the remote says) and a detached HEAD before it writes anything (#4932).

Exit codes (#3234: each failure class has its own, so a caller can branch on it):
    0  every finding fixed, or none found
    1  unfixable findings remain
    2  fatal: the workflow halted or raised
    3  the working directory is not inside a git repository
    4  refused: --apply without --create-pr on the default branch or a
       detached HEAD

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
EXIT_REFUSED_BRANCH = 4

# #4932: --apply without --create-pr commits on the checked-out branch. These
# names are refused whatever the remote says; origin/HEAD adds the remote's own.
_ALWAYS_DEFAULT_BRANCHES = ("main", "master")

# #3235: --auto-fix took any string and read every unknown one as false, so
# "--auto-fix ture" silently turned fixing off. Only these spellings count.
_TRUE_WORDS = ("true", "1", "yes")
_FALSE_WORDS = ("false", "0", "no")


def _parse_bool(value: str) -> bool:
    """Read a true/false flag value; refuse anything else (#3235)."""
    word = value.strip().lower()
    if word in _TRUE_WORDS:
        return True
    if word in _FALSE_WORDS:
        return False
    raise argparse.ArgumentTypeError(
        f"invalid value {value!r}: use one of "
        f"{', '.join(_TRUE_WORDS + _FALSE_WORDS)}"
    )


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
        "--apply",
        action="store_true",
        default=False,
        help=(
            "Write the auto-fixes and commit them (or open a PR with "
            "--create-pr). Without --create-pr it refuses the default "
            "branch and a detached HEAD (#4932). Without --apply the run is "
            "a dry run: no file is changed, no worktree pruned, nothing "
            "committed and no report filed; the report of unfixable "
            "findings is printed instead (#3235, #4930)."
        ),
    )
    parser.add_argument(
        "--auto-fix",
        type=_parse_bool,
        default=True,
        metavar="{true,false}",
        help=(
            "Plan auto-fixes for fixable findings (default: true); "
            "accepts true/false, 1/0, yes/no and refuses anything else"
        ),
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
        help="With --apply: open a PR instead of committing directly",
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
        # #3235: writing and committing are opt-in; the dry run is the default.
        dry_run=not args.apply,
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


def default_branch_refusal(repo_root: str) -> str | None:
    """Say why --apply may not commit in repo_root, or None when it may (#4932).

    The commit lands on the checked-out branch. It is refused on a detached
    HEAD, on main or master, and on the branch origin/HEAD names. A repository
    with no origin/HEAD is judged on the two names alone.
    """
    current = subprocess.run(
        ["git", "symbolic-ref", "--quiet", "--short", "HEAD"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    if current.returncode == 1:
        return "a detached HEAD names no branch for the commit to land on"
    if current.returncode != 0:
        stderr_text = (current.stderr or "").strip()
        return (
            f"git symbolic-ref HEAD failed (rc={current.returncode}): "
            f"{stderr_text or 'no stderr'}; the branch cannot be checked"
        )
    branch = current.stdout.strip()

    defaults = set(_ALWAYS_DEFAULT_BRANCHES)
    remote_head = subprocess.run(
        ["git", "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    remote_default = remote_head.stdout.strip()
    if remote_head.returncode == 0 and remote_default.startswith("origin/"):
        defaults.add(remote_default[len("origin/"):])

    if branch in defaults:
        return f"'{branch}' is the default branch"
    return None


def _print_summary(state: JanitorState) -> None:
    """Print a human-readable summary to stdout."""
    findings_count = len(state.get("all_findings", []))
    fix_count = len(state.get("fix_actions", []))
    unfixable_count = len(state.get("unfixable_findings", []))
    report_url = state.get("report_url")
    dry_run = state.get("dry_run", False)

    print("\n Janitor Summary:")
    if dry_run:
        print("   Mode:      dry run (nothing written or committed; pass --apply)")
    print(f"   Findings:  {findings_count}")
    print(f"   {'Would fix:' if dry_run else 'Fixed:    '} {fix_count}")
    print(f"   Unfixable: {unfixable_count}")

    if report_url:
        print(f"   Report:    {report_url}")

    exit_code = state.get("exit_code", 0)
    halt_reason = state.get("halt_reason")
    if halt_reason or exit_code == 2:
        print(f"   Status:    [HALT] {halt_reason or 'Fatal error'}")
    elif dry_run and fix_count:
        print(f"   Status:    [DRY RUN] {fix_count} fix(es) not applied; pass --apply")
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
        EXIT_REFUSED_BRANCH (4) if --apply without --create-pr would commit
            on the default branch or a detached HEAD (#4932)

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

    # #4932: without --create-pr the fixes are committed on the checked-out
    # branch, so refuse the default branch before any file is written.
    if args.apply and not args.create_pr:
        refusal = default_branch_refusal(result.stdout.strip())
        if refusal:
            print(
                f"ERROR: refusing --apply: {refusal}. Run it on a feature "
                "branch, or add --create-pr to open a pull request instead "
                "(#4932). Nothing was written or committed.",
                file=sys.stderr,
            )
            alert.alert_operator(
                what="check the branch janitor --apply would commit on",
                where="tools/run_janitor_workflow.py main",
                cause=refusal,
                consequence=(
                    f"janitor workflow refused with exit code "
                    f"{EXIT_REFUSED_BRANCH}; nothing written or committed"
                ),
            )
            return EXIT_REFUSED_BRANCH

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