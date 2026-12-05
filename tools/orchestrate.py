#!/usr/bin/env python3
"""CLI entry point for orchestration workflow.

Issue #305: End-to-End Orchestration Workflow (Issue → Code)

Usage:
    poetry run python tools/orchestrate.py --issue 305
    poetry run python tools/orchestrate.py --issue 305 --dry-run
    poetry run python tools/orchestrate.py --issue 305 --resume-from spec
    poetry run python tools/orchestrate.py --issue 305 --skip-lld --no-gate-pr
"""

import argparse
import sys
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# #2040: installed before anything can spawn. A detached roll has no console to
# inherit, so every child -- git, gh, poetry, pytest, claude -- would otherwise
# open its own window on the operator's desktop.
from assemblyzero.core.no_console import install as _install_no_console

_install_no_console()

# #2662: installed before anything can PRINT, for the same reason and in the
# same place. #2367 built this installer and wired it into ten report tools;
# the pipeline entry point -- the one process whose whole job is moving issue,
# contract and model text -- never called it. boostgauge #379 died three
# attempts out of three when N0c printed the conflict it had just found:
# 'charmap' codec can't encode character U+2265, the gate killed by the text it
# exists to process, sixth in the cp1252 class.
#
# Load-bearing over the PYTHONUTF8 the launcher also sets, and not redundant
# with it. Measured both ways: an inherited PYTHONIOENCODING=cp1252 defeats
# PYTHONUTF8=1 completely -- same crash, same position -- while a stream
# reconfigure beats PYTHONIOENCODING because it is the last word. This also
# covers every invocation that bypasses the launcher, and orchestrate.py is a
# documented CLI that halt banners hand the operator directly. What it does NOT
# cover is default-encoding `open()`, which is the env var's half.
from assemblyzero.core.utf8_console import install as _install_utf8_console

_install_utf8_console()

from assemblyzero.core import alert, provider_storm
from assemblyzero.core.recovery_plan import (
    build_resume_command,
)
from assemblyzero.workflows.orchestrator.graph import (
    ConcurrentOrchestrationError,
    OrchestrationResult,
    orchestrate,
)
from assemblyzero.workflows.orchestrator.state import (
    STAGE_ORDER,
    OrchestrationState,
    StageResult,
)


def report_progress(state: OrchestrationState) -> None:
    """Report current stage, duration, and artifacts to stdout."""
    from datetime import datetime

    issue_number = state.get("issue_number", "?")
    current_stage = state.get("current_stage", "unknown")
    started_at = state.get("started_at", "")

    elapsed = ""
    if started_at:
        try:
            start_dt = datetime.fromisoformat(started_at)
            elapsed_s = (datetime.now(start_dt.tzinfo) - start_dt).total_seconds()
            minutes = int(elapsed_s // 60)
            seconds = int(elapsed_s % 60)
            elapsed = f"{minutes}m {seconds}s"
        except (ValueError, TypeError):
            elapsed = "?"

    print(f"\n[ORCHESTRATOR] Issue #{issue_number} | Stage: {current_stage} | Elapsed: {elapsed}")

    stage_results = state.get("stage_results", {})
    for stage in STAGE_ORDER:
        result = stage_results.get(stage, {})
        status = result.get("status", "")
        artifact = result.get("artifact_path", "")

        if status == "passed":
            print(f"  [PASS] {stage} -> {artifact}")
        elif status == "skipped":
            print(f"  [SKIP] {stage} -> {artifact} (skipped)")
        elif status == "failed":
            print(f"  [FAIL] {stage} -- {result.get('error_message', 'unknown error')}")
        elif status == "blocked":
            print(f"  [BLOCK] {stage} -- BLOCKED: {result.get('error_message', '')}")
        elif stage == current_stage:
            print(f"  [....] {stage} (in progress)")
        else:
            print(f"  [    ] {stage}")

    print()


def format_error_message(
    stage: str,
    stage_result: StageResult,
    issue_number: int = 0,
    target_repo: str = "",
) -> str:
    """Format actionable error message with context.

    #2663: the resume line comes from `recovery_plan.build_resume_command`,
    the same producer the halt banner uses, so an operator reading one failure
    gets one instruction. This function used to print `Resume: orchestrate
    --issue N --resume-from <stage>` with a LITERAL `N` and a command name
    (`orchestrate`) that is not runnable, while the halt banner printed a
    different and also-broken command from a separate map -- two contradictory
    lines, neither copy-pasteable.
    """
    error = stage_result.get("error_message", "Unknown error")
    attempts = stage_result.get("attempts", 0)
    duration = stage_result.get("duration_seconds", 0)

    minutes = int(duration // 60)
    seconds = int(duration % 60)

    # #1941: a replayed attempt must be legible as such without reading
    # transcripts. Diagnosing run11b -- where attempt 2 resumed attempt 1's
    # artifacts verbatim and reproduced its outcome exactly -- required exactly
    # that archaeology.
    retry_mode = stage_result.get("retry_mode", "")
    attempts_line = f"  Attempts: {attempts} | Duration: {minutes}m {seconds}s"
    if attempts > 1 and retry_mode:
        attempts_line += f" | Retries: {retry_mode}"

    lines = [
        "",
        "=" * 58,
        f"  ORCHESTRATION FAILED at stage: {stage}",
        "=" * 58,
        f"  Error: {error}",
        attempts_line,
        "",
        f"  Resume: {_resume_line(issue_number, target_repo)}",
        f"          (resumes from '{stage}', the failed stage, automatically)",
        "=" * 58,
        "",
    ]

    return "\n".join(lines)


def _resume_line(issue_number: int, target_repo: str) -> str:
    """The single resume instruction, from the single producer (#2663).

    The relaunch works out which stage to resume from on its own
    (`speedrun_roll.resume_plan`, per #2206) and takes no `--resume-from`, so
    the command carries no stage. The line above it still NAMES the failed
    stage, because the property #2372 pinned is that the operator is never
    pointed past the failure -- told to resume from `impl` when `spec` was the
    stage that died, straight back into the same wall. That protection is
    preserved twice over: the banner states the stage, and `resume_plan`
    derives it from the same recorded stage results the old string was built
    from. What is gone is the literal `N` and the literal `<stage>`.
    """
    state = {"target_repo": target_repo} if target_repo else {}
    return build_resume_command("orchestrator", issue_number, state)


def main() -> None:
    """Main CLI entry point."""
    parser = argparse.ArgumentParser(
        description="Orchestrate end-to-end pipeline from GitHub issue to PR",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  %(prog)s --issue 305              Run full pipeline
  %(prog)s --issue 305 --dry-run    Show plan without executing
  %(prog)s --issue 305 --resume-from spec  Resume from spec stage
  %(prog)s --issue 305 --no-gate-pr Skip human gate before PR
        """,
    )
    parser.add_argument("--issue", type=int, required=True, help="GitHub issue number")
    parser.add_argument("--repo", type=str, default=None, help="Target repository path to build (default: AssemblyZero)")
    parser.add_argument("--dry-run", action="store_true", help="Show planned stages without execution")
    parser.add_argument(
        "--mock",
        action="store_true",
        help=(
            "Rehearse: mock model providers for the lld, spec and impl stages, "
            "no branch cut, no PR opened or merged. Exercises the graph wiring "
            "without spending a roll"
        ),
    )
    # #3566: the model profile every stage's seats resolve under, and the
    # per-seat override (#3563). The roll forwards --models to every child.
    from assemblyzero.core.seats import add_profile_arguments

    add_profile_arguments(parser)
    parser.add_argument("--resume-from", type=str, default=None, choices=STAGE_ORDER, help="Stage to resume from")
    # #3214: each pair is mutually exclusive, so a contradictory invocation is
    # refused by argparse (exit 2) before anything runs, and
    # `--gate-pr --no-gate-pr` can no longer resolve silently to no human gate.
    lld_pair = parser.add_mutually_exclusive_group()
    lld_pair.add_argument("--skip-lld", action="store_true", help="Skip LLD stage if artifact exists")
    lld_pair.add_argument("--no-skip-lld", action="store_true", help="Force LLD regeneration")
    spec_pair = parser.add_mutually_exclusive_group()
    spec_pair.add_argument("--skip-spec", action="store_true", help="Skip spec stage if artifact exists")
    spec_pair.add_argument("--no-skip-spec", action="store_true", help="Force spec regeneration")
    gate_pair = parser.add_mutually_exclusive_group()
    gate_pair.add_argument("--gate-pr", action="store_true", default=None, help="Enable human gate before PR")
    gate_pair.add_argument("--no-gate-pr", action="store_true", help="Disable human gate before PR")
    parser.add_argument(
        "--ignore-capacity",
        action="store_true",
        help=(
            "Start even when a provider is recorded as exhausted (#1883). "
            "The record may be stale if the quota window ended early."
        ),
    )
    parser.add_argument(
        "--base-branch",
        type=str,
        default=None,
        dest="base_branch",
        help=(
            "Integration branch every pipeline PR targets (#1755 "
            "attempt-branch model). Default: the branch the target repo "
            "is checked out on."
        ),
    )

    args = parser.parse_args()

    # #3729 (ADR 0236): every failure alerts, so a run whose alert channel
    # cannot work refuses before its first stage. Mock and dry runs too.
    alert.require_alert_channel("tools/orchestrate.py")

    # Build config overrides from CLI args
    overrides: dict = {}
    if args.skip_lld:
        overrides["skip_existing_lld"] = True
    if args.no_skip_lld:
        overrides["skip_existing_lld"] = False
    if args.skip_spec:
        overrides["skip_existing_spec"] = True
    if args.no_skip_spec:
        overrides["skip_existing_spec"] = False
    if args.no_gate_pr:
        overrides.setdefault("gates", {})["pr"] = False
    elif args.gate_pr:
        overrides.setdefault("gates", {})["pr"] = True
    # #2288: reaches all three sub-workflow stages, since each reads it from
    # config rather than being handed it separately.
    if args.mock:
        overrides["mock_mode"] = True

    config = overrides if overrides else None

    # Resolve repo targeting (Issue #1374). This file lives at
    # AssemblyZero/tools/orchestrate.py, so parent.parent is the AssemblyZero
    # root. target_repo defaults to it, so omitting --repo builds AssemblyZero.
    assemblyzero_root = str(Path(__file__).resolve().parent.parent)
    target_repo = str(Path(args.repo).resolve()) if args.repo else assemblyzero_root

    print(f"[ORCHESTRATOR] Starting pipeline for issue #{args.issue}")
    print(f"[ORCHESTRATOR] Target repo: {target_repo}")

    # #3717: the lld and pr stages land through the fleet merge driver, named
    # by AZ_MERGE_DRIVER. Refuse before any stage spends: without it the LLD is
    # approved and stranded on a local branch, and the implementation cannot
    # land at all. A mock or dry run lands nothing and is not refused.
    if not args.dry_run and not args.mock:
        from assemblyzero.core import merge_driver

        reason = merge_driver.check_configured()
        if reason:
            msg = f"[ORCHESTRATOR] merge driver not configured: {reason}"
            print(msg)
            print(f"ERROR: {msg}", file=sys.stderr)
            alert.alert_operator(
                what=f"verify merge driver configuration for issue #{args.issue}",
                where="tools/orchestrate.py main",
                cause=reason,
                consequence="orchestration refused before spending tokens (exit 2)",
                repo=target_repo,
                issue=args.issue,
            )
            sys.exit(2)

    # #3566: the run's model profile: --models, then AZ_MODEL_PROFILE, then
    # the target's models.toml, then gemini.toml; --mock selects mock.toml.
    from assemblyzero.core.model_record import announce_profile
    from assemblyzero.core.seats import ProfileError, describe, profile_from_args

    try:
        model_profile = profile_from_args(args, target_repo)
    except ProfileError as exc:
        msg = f"[ORCHESTRATOR] model profile refused: {exc}"
        print(msg)
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"resolve model profile for issue #{args.issue}",
            where="tools/orchestrate.py main",
            cause=str(exc),
            consequence="orchestration refused with invalid model profile (exit 2)",
            repo=target_repo,
            issue=args.issue,
        )
        sys.exit(2)
    print(describe(model_profile))
    announce_profile(model_profile)

    # #1883: a run needs BOTH providers — Gemini designs and reviews, Claude
    # implements. Starting one while either is exhausted spends the healthy
    # provider's quota just to discover the dry one, and on a recorded take
    # that is a dead run. Read-only, zero API calls.
    # #2288: a mock run makes no provider call, so provider capacity cannot
    # block it. Gating it would refuse the one run that costs nothing.
    if not args.dry_run and not args.mock and not args.ignore_capacity:
        from assemblyzero.core.capacity import blocked_providers

        blocked = blocked_providers()
        if blocked:
            summaries = "; ".join(status.wait_summary() for status in blocked)
            print("\n" + "=" * 58)
            # ASCII only: the Windows console renders an em-dash as a
            # replacement char, and this banner is read under pressure.
            print("  RUN NOT STARTED - provider capacity exhausted")
            print("=" * 58)
            for status in blocked:
                print(f"  {status.wait_summary()}")
                if status.detail:
                    print(f"    detail: {status.detail[:160]}")
            print(
                "\n  Nothing was spent. Re-run after the reset above, or pass\n"
                "  --ignore-capacity to start anyway."
            )
            print("=" * 58 + "\n")
            print(
                f"ERROR: [ORCHESTRATOR] provider capacity exhausted: {summaries}",
                file=sys.stderr,
            )
            alert.alert_operator(
                what=f"start orchestration for issue #{args.issue}",
                where="tools/orchestrate.py main",
                cause=f"provider capacity exhausted: {summaries}",
                consequence="orchestration refused before spending tokens (exit 2)",
                repo=target_repo,
                issue=args.issue,
            )
            sys.exit(2)

    if args.dry_run:
        print("[ORCHESTRATOR] DRY RUN -- no stages will execute")
    if args.mock:
        print(
            "[ORCHESTRATOR] MOCK RUN -- mock model providers; no branch cut, "
            "no PR opened or merged"
        )
    if args.resume_from:
        print(f"[ORCHESTRATOR] Resuming from stage: {args.resume_from}")

    try:
        result: OrchestrationResult = orchestrate(
            issue_number=args.issue,
            config=config,
            resume_from=args.resume_from,
            dry_run=args.dry_run,
            target_repo=target_repo,
            assemblyzero_root=assemblyzero_root,
            base_branch=args.base_branch,
            model_profile=model_profile,
        )

        # #1785: the summary IS the per-stage evidence — printed on every
        # exit, success or failure. No more blanket success banner (#1779).
        from assemblyzero.workflows.orchestrator.graph import format_stage_table
        print()
        print(format_stage_table(result["stage_results"]))

        # #4264: the #2290 "proceeded unverified" banner is gone. Since #3585
        # the requirements gate halts as REQUIREMENTS UNVERIFIED on every path
        # without a verdict, so no run proceeds unverified and nothing writes
        # the record the banner read.

        if result.get("dry_run"):
            # #2289: a dry run ran nothing, so it has no stage outcomes to
            # report. Printing a completed pipeline's banner over a state whose
            # spec is recorded failed is how a rehearsal reads as an all-clear.
            print("\n[ORCHESTRATOR] Dry run complete. No stage was executed.")
            print(
                "[ORCHESTRATOR] The plan above is what a launch would do; "
                "no claim is made about whether it would pass."
            )
        elif result["success"]:
            print("\n[ORCHESTRATOR] All stages passed.")
            if result["pr_url"]:
                print(f"[ORCHESTRATOR] PR: {result['pr_url']}")
            print(f"[ORCHESTRATOR] Duration: {result['total_duration_seconds']:.1f}s")
        else:
            # Find the failed stage
            for stage_name, stage_result in result["stage_results"].items():
                if stage_result.get("status") in ("failed", "blocked"):
                    banner = format_error_message(
                        stage_name, stage_result, args.issue, target_repo,
                    )
                    print(banner)
                    print(banner, file=sys.stderr)
                    break

            if result["error_summary"]:
                print(f"[ORCHESTRATOR] {result['error_summary']}")
                print(f"ERROR: [ORCHESTRATOR] {result['error_summary']}", file=sys.stderr)

            # #2086: a provider storm exits with its own code so the launcher
            # can tell it from every other failure without parsing text, and
            # back off instead of redrawing into the same wall.
            if provider_storm.is_storm():
                storm_msg = f"[ORCHESTRATOR] {provider_storm.storm_message()}"
                print(f"\n{storm_msg}")
                print(f"ERROR: {storm_msg}", file=sys.stderr)
                sys.exit(provider_storm.STORM_EXIT_CODE)

            # #2166: a requirements conflict is not a bad draw -- the ISSUE
            # needs an operator ruling, so the launcher must stop this issue
            # (never redraw it) and continue the batch. The code carries the
            # classification; the marker is our own structured prefix.
            from assemblyzero.core.exit_codes import (
                CONFLICT_EXIT_CODE,
                is_requirements_conflict,
            )
            if is_requirements_conflict(result["error_summary"]):
                sys.exit(CONFLICT_EXIT_CODE)

            sys.exit(1)

    except ConcurrentOrchestrationError as exc:
        msg = f"[ORCHESTRATOR] ERROR: {exc}"
        print(f"\n{msg}")
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"start orchestration for issue #{args.issue}",
            where="tools/orchestrate.py main",
            cause=f"ConcurrentOrchestrationError: {exc}",
            consequence="duplicate orchestration refused with exit code 2",
            repo=target_repo,
            issue=args.issue,
        )
        sys.exit(2)
    except ValueError as exc:
        msg = f"[ORCHESTRATOR] ERROR: {exc}"
        print(f"\n{msg}")
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"run orchestration pipeline for issue #{args.issue}",
            where="tools/orchestrate.py main",
            cause=f"ValueError: {exc}",
            consequence="orchestration failed with exit code 1",
            repo=target_repo,
            issue=args.issue,
        )
        sys.exit(1)
    except KeyboardInterrupt:
        print("\n[ORCHESTRATOR] Interrupted by user. State has been saved.")
        print(f"[ORCHESTRATOR] Resume with: {_resume_line(args.issue, target_repo)}")
        sys.exit(130)
    except Exception as exc:  # noqa: BLE001
        msg = f"[ORCHESTRATOR] ERROR: unhandled {type(exc).__name__}: {exc}"
        print(f"\n{msg}")
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"run orchestration pipeline for issue #{args.issue}",
            where="tools/orchestrate.py main",
            cause=f"{type(exc).__name__}: {exc}",
            consequence="orchestration aborted with unhandled exception (exit 1)",
            repo=target_repo,
            issue=args.issue,
        )
        sys.exit(1)


if __name__ == "__main__":
    main()
