#!/usr/bin/env python3
"""CLI entry point for Scout Workflow.

Issue #93: The Scout - External Intelligence Gathering Workflow

Usage:
    # Basic search
    python tools/run_scout_workflow.py --topic "langgraph"

    # With internal code comparison
    python tools/run_scout_workflow.py --topic "async" --internal src/core.py

    # Offline mode (uses fixtures)
    python tools/run_scout_workflow.py --topic "test" --offline --yes

    # Auto-confirm and specify output
    python tools/run_scout_workflow.py --topic "testing" --yes --output ideas/active/

    # JSON output format
    python tools/run_scout_workflow.py --topic "testing" --format json --yes
"""

import argparse
import atexit
import json
import sys
from pathlib import Path

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent))

# Issue #424: Telemetry instrumentation
from assemblyzero.core import alert
from assemblyzero.telemetry import flush, track_tool

atexit.register(flush)

from assemblyzero.workflows.scout.graph import create_initial_state
from assemblyzero.workflows.scout.nodes import (
    confirmation_node,
    explorer_node,
    extractor_node,
    gap_analyst_node,
    scribe_node,
)
from assemblyzero.workflows.scout.security import (
    get_safe_write_path,
    validate_read_path,
)
from assemblyzero.workflows.scout.templates import (
    generate_innovation_brief,
    generate_json_output,
)


def _node_error_detail(result: dict) -> str | None:
    """Return non-empty error description if a scout node reported failure."""
    if result.get("halt_reason"):
        return str(result["halt_reason"])
    if result.get("error_message"):
        return str(result["error_message"])
    errors = result.get("errors")
    if errors:
        return "; ".join(str(err) for err in errors)
    if result.get("error"):
        return str(result["error"])
    if result.get("search_failed"):
        return "search_failed flag set"
    if result.get("status") == "error":
        return "node status='error'"
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Scout Workflow - External Intelligence Gathering",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )

    # Required arguments
    parser.add_argument(
        "--topic",
        type=str,
        required=True,
        help="Search topic (e.g., 'langgraph', 'async patterns')",
    )

    # Optional arguments
    parser.add_argument(
        "--internal",
        type=str,
        help="Path to internal code file for comparison",
    )
    parser.add_argument(
        "--output",
        type=str,
        default="ideas/active",
        help="Output directory for Innovation Brief (default: ideas/active)",
    )
    parser.add_argument(
        "--min-stars",
        type=int,
        default=100,
        help="Minimum stars for repository search (default: 100)",
    )
    parser.add_argument(
        "--max-repos",
        type=int,
        default=3,
        help="Maximum repositories to analyze (default: 3)",
    )
    parser.add_argument(
        "--max-tokens",
        type=int,
        default=30000,
        help="Maximum token budget (default: 30000)",
    )
    parser.add_argument(
        "--format",
        choices=["markdown", "json"],
        default="markdown",
        help="Output format (default: markdown)",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Offline mode - use fixtures instead of API calls",
    )
    parser.add_argument(
        "--yes", "-y",
        action="store_true",
        help="Skip confirmation prompts (auto-confirm data privacy)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite existing output files",
    )
    parser.add_argument(
        "--verbose", "-v",
        action="store_true",
        help="Verbose output",
    )

    args = parser.parse_args(argv)

    # #3729 (ADR 0236): every failure alerts, so a run whose alert channel
    # cannot work refuses before its first node. Offline runs too.
    alert.require_alert_channel("tools/run_scout_workflow.py")

    print("Scout Workflow - External Intelligence Gathering")
    print("=" * 50)
    print(f"Topic: {args.topic}")
    print(f"Mode: {'offline' if args.offline else 'live'}")
    if args.internal:
        print(f"Internal file: {args.internal}")
    print()

    # Validate internal file if provided
    internal_code = None
    if args.internal:
        try:
            validated_path = validate_read_path(args.internal)
            internal_code = Path(validated_path).read_text(encoding="utf-8")
            print(f"[OK] Internal file loaded ({len(internal_code)} chars)")
        except (ValueError, FileNotFoundError, OSError) as e:
            print(f"ERROR: Error loading internal file: {e}", file=sys.stderr)
            alert.alert_operator(
                what=f"load internal comparison file {args.internal}",
                where="tools/run_scout_workflow.py main",
                cause=f"{type(e).__name__}: {e}",
                consequence="scout workflow aborted with exit code 1",
            )
            return 1

    # Check confirmation for internal code
    if internal_code and not args.yes:
        print()
        print("[WARNING]  DATA PRIVACY WARNING")
        print("The internal code will be sent to an external LLM for analysis.")
        print("This may expose sensitive information.")
        print()
        response = input("Continue? [y/N]: ").strip().lower()
        if response != "y":
            print("Aborted by user.")
            return 0

    # Create initial state
    state = create_initial_state(
        topic=args.topic,
        internal_file_path=args.internal,
        min_stars=args.min_stars,
        max_tokens=args.max_tokens,
        repo_limit=args.max_repos,
        offline_mode=args.offline,
        confirmed=args.yes,
    )

    if internal_code:
        state["internal_code_content"] = internal_code

    # Run workflow nodes
    print("\n[1/5] Checking confirmation...")
    result = confirmation_node(state)
    err = _node_error_detail(result)
    if err:
        print(f"ERROR: Confirmation failed: {err}", file=sys.stderr)
        alert.alert_operator(
            what="run scout confirmation node",
            where="tools/run_scout_workflow.py main",
            cause=err,
            consequence="scout workflow aborted with exit code 1",
        )
        return 1
    print("[OK] Confirmed")

    print("\n[2/5] Searching repositories...")
    result = explorer_node(state)
    err = _node_error_detail(result)
    if err:
        print(f"ERROR: Explorer failed: {err}", file=sys.stderr)
        alert.alert_operator(
            what=f"search repositories for topic {args.topic!r}",
            where="tools/run_scout_workflow.py main",
            cause=err,
            consequence="scout workflow aborted with exit code 1",
        )
        return 1
    if "found_repos" not in result:
        msg = "explorer_node returned neither errors nor 'found_repos'"
        print(f"ERROR: Explorer failed: {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"search repositories for topic {args.topic!r}",
            where="tools/run_scout_workflow.py main",
            cause=msg,
            consequence="scout workflow aborted with exit code 1",
        )
        return 1
    state["found_repos"] = result["found_repos"]
    print(f"[OK] Found {len(state['found_repos'])} repositories (limited to top {args.max_repos})")

    if args.verbose:
        for repo in state["found_repos"]:
            print(f"    - {repo['name']} (* {repo['stars']})")

    if not state["found_repos"]:
        print("[WARNING]  No repositories found. Try adjusting search parameters.")
        return 0

    print("\n[3/5] Extracting content...")
    result = extractor_node(state)
    err = _node_error_detail(result)
    if err:
        print(f"ERROR: Extractor failed: {err}", file=sys.stderr)
        alert.alert_operator(
            what=f"extract repository content for topic {args.topic!r}",
            where="tools/run_scout_workflow.py main",
            cause=err,
            consequence="scout workflow aborted with exit code 1",
        )
        return 1
    state.update(result)
    print(f"[OK] Extracted content from {len(state['found_repos'])} repositories")
    print(f"    Token usage: {state.get('current_token_usage', 0)}/{args.max_tokens}")

    print("\n[4/5] Analyzing gaps...")
    result = gap_analyst_node(state)
    err = _node_error_detail(result)
    if err:
        print(f"ERROR: Gap analysis failed: {err}", file=sys.stderr)
        alert.alert_operator(
            what=f"analyze gaps for topic {args.topic!r}",
            where="tools/run_scout_workflow.py main",
            cause=err,
            consequence="scout workflow aborted with exit code 1",
        )
        return 1
    state.update(result)
    if not state.get("gap_analysis"):
        msg = "gap_analyst_node produced empty gap_analysis"
        print(f"ERROR: Gap analysis failed: {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"analyze gaps for topic {args.topic!r}",
            where="tools/run_scout_workflow.py main",
            cause=msg,
            consequence="scout workflow aborted with exit code 1",
        )
        return 1
    print("[OK] Gap analysis complete")

    print("\n[5/5] Generating Innovation Brief...")
    result = scribe_node(state)
    err = _node_error_detail(result)
    if err:
        print(f"ERROR: Scribe failed: {err}", file=sys.stderr)
        alert.alert_operator(
            what=f"generate Innovation Brief for topic {args.topic!r}",
            where="tools/run_scout_workflow.py main",
            cause=err,
            consequence="scout workflow aborted without writing brief; exit code 1",
        )
        return 1
    state.update(result)

    # Determine output path
    output_dir = Path(args.output)
    output_dir.mkdir(parents=True, exist_ok=True)

    topic_slug = args.topic.lower().replace(" ", "-")[:30]
    if args.format == "json":
        filename = f"innovation-{topic_slug}.json"
    else:
        filename = f"innovation-{topic_slug}.md"

    output_path = get_safe_write_path(filename, str(output_dir), overwrite=args.force)

    # Generate output content
    if args.format == "json":
        content = json.dumps(
            generate_json_output(
                args.topic,
                state["found_repos"],
                state.get("gap_analysis", ""),
            ),
            indent=2,
        )
    else:
        content = generate_innovation_brief(
            args.topic,
            state["found_repos"],
            state.get("gap_analysis", ""),
        )

    # Write output
    Path(output_path).write_text(content, encoding="utf-8")
    print(f"[OK] Innovation Brief saved to: {output_path}")

    print()
    print("=" * 50)
    print("Scout workflow complete!")

    return 0


def _cli_entry(argv: list[str] | None = None) -> int:
    """Entry-point wrapper that alerts the operator on unhandled exceptions."""
    try:
        return main(argv)
    except Exception as exc:  # noqa: BLE001
        print(
            f"ERROR: Unhandled exception in run_scout_workflow: "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        alert.alert_operator(
            what="run scout workflow CLI",
            where="tools/run_scout_workflow.py _cli_entry",
            cause=f"{type(exc).__name__}: {exc}",
            consequence="scout workflow aborted with exit code 1",
        )
        return 1


if __name__ == "__main__":
    # #4913: exit after the block closes. A SystemExit raised inside it (the
    # alert-channel refusal, an argument error) is not an Exception, so
    # track_tool would record neither tool.complete nor the duration. The
    # exit is not swallowed: sys.exit raises it again with the same code. The
    # repo stays this one (#3232): the scout takes no --repo and targets no
    # repository; it searches public ones and writes a brief.
    with track_tool("run_scout_workflow", repo="AssemblyZero"):
        try:
            exit_code = _cli_entry()
        except SystemExit as exc:
            exit_code = exc.code
    sys.exit(exit_code)
