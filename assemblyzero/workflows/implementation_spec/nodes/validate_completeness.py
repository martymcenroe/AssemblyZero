"""N3: Validate Completeness node for Implementation Spec Workflow.

Issue #304: Implementation Readiness Review Workflow (LLD -> Implementation Spec)

Runs mechanical completeness checks on the generated Implementation Spec
draft to catch issues before expensive Gemini review (N5). Each check
verifies one aspect of spec quality:

- Every "Modify" file must have a current state excerpt
- Every data structure must have a concrete JSON/YAML example
- Every function must have input/output examples
- Change instructions must be specific (diff-level guidance)
- Pattern references must point to existing code locations

This node populates:
- completeness_issues: List of issue descriptions from failed checks
- validation_passed: Whether all checks passed
- error_message: "" while the draft can still be revised; the reason when
  N3 halts, which is a check that cannot run (``completeness_cannot_check``
  carries the same text) or the iteration cap

#3585 (ADR 0236): a check that cannot run raises ``CompletenessCannotCheck``
and N3 halts through one return, which the router sends to HALT and HALT
alerts. A check that runs and finds a defect in the draft fails, and the
draft is revised. Absence that is a legitimate answer (no Modify files, no
pattern references, no pyproject) stays quiet and says so in its details.
"""

import abc
import argparse
import ast
import builtins
import cmd
import collections
import collections.abc
import configparser
import contextlib
import ctypes
import dataclasses
import datetime
import decimal
import enum
import fractions
import functools
import html
import html.parser
import http
import http.client
import http.server
import io
import ipaddress
import itertools
import json
import logging
import numbers
import pathlib
import queue
import re
import shutil
import socketserver
import sqlite3
import string
import subprocess
import sys
import textwrap
import threading
import tomllib
import types
import typing
import unittest
import uuid
import xml.etree.ElementTree
from pathlib import Path
from typing import Any, Callable, NamedTuple

from assemblyzero.core.errors import GATE_THAT_BLOCKED, RECURRENCE_UNDER_PINNING
from assemblyzero.workflows.target_env import hook_environment
from assemblyzero.workflows.implementation_spec.state import (
    CompletenessCheck,
    FileToModify,
    ImplementationSpecState,
    PatternRef,
)
from assemblyzero.workflows.implementation_spec.base_tree import (
    BaseTreeError,
    base_ref,
    exists_on_base,
    read_from_base,
)
from assemblyzero.workflows.implementation_spec import fixture_schemas, typescript_bodies
from assemblyzero.workflows.implementation_spec.check_classification import (
    advisory_details,
    is_proxy,
)
from assemblyzero.workflows.implementation_spec.criteria_coverage import (
    CriteriaTableError,
    criteria_coverage,
    format_report as format_coverage_report,
)
from assemblyzero.workflows.implementation_spec.error_path_coverage import (
    error_path_coverage,
    format_report as format_error_path_report,
)
from assemblyzero.workflows.telemetry import (
    build_hallucination_event,
    record_hallucination_event,
)


# =============================================================================
# Constants
# =============================================================================

# Minimum number of characters for a meaningful excerpt
MIN_EXCERPT_CHARS = 50

# Minimum number of characters for an example to be considered concrete
MIN_EXAMPLE_CHARS = 20

# Patterns that indicate diff-level specificity in change instructions
SPECIFICITY_INDICATORS = [
    r"```",                           # Code blocks (before/after snippets)
    r"line\s+\d+",                    # Line number references
    r"lines?\s+\d+\s*[-–]\s*\d+",    # Line range references
    r"before:.*after:",               # Before/after pattern
    r"replace\s+.*\s+with",          # Replace X with Y
    r"add\s+(after|before|above|below)",  # Positional add instructions
    r"delete\s+(line|function|class|method|block)",  # Delete targets
    r"import\s+",                     # Import statements (specific)
    r"def\s+\w+",                     # Function definitions
    r"class\s+\w+",                   # Class definitions
]


class CompletenessCannotCheck(RuntimeError):
    """A completeness check, or the telemetry N3 records with them, could not
    run at all (#3767, #3585).

    Distinct from a check that ran and failed: the draft did not cause it and
    no revision can fix it, so N3 halts the run (ADR 0236). The message names
    the check, its subject (the repo, the file, the ref) and the cause.
    """


#: The completeness issue a draft too short to check is reported as.
SHORT_DRAFT_ISSUE = (
    "Spec draft is empty or too short (< 100 chars). "
    "N2 must generate a substantive Implementation Spec."
)


def _failed_check(*, check_name: str, details: str) -> CompletenessCheck:
    """A check that ran and found a defect in the draft.

    Used where a handler reports what it caught as the draft's failure: the
    node turns it into a revision prompt, or at the cap into a HALT.
    """
    return CompletenessCheck(check_name=check_name, passed=False, details=details)


# =============================================================================
# Main Node
# =============================================================================


def _run_checks(
    state: ImplementationSpecState, spec_draft: str
) -> list[CompletenessCheck]:
    """Every completeness check over the draft, in order, then the telemetry.

    Raises ``CompletenessCannotCheck`` when a check, or the hallucination
    telemetry, cannot run; ``validate_completeness`` turns that into its one
    halt (#3585).
    """
    files_to_modify = state.get("files_to_modify", [])
    pattern_references = state.get("pattern_references", [])
    repo_root_str = state.get("repo_root", "")
    # #2667: the tree the run builds on. The checkout is the default branch
    # (#2012) and mid-arc has none of the arc; base_tree reads git instead.
    base_branch = state.get("base_branch", "")

    checks: list[CompletenessCheck] = []

    # Check 1: Every "Modify" file must have current state excerpt
    check_excerpts = check_modify_files_have_excerpts(spec_draft, files_to_modify)
    checks.append(check_excerpts)
    _log_check(check_excerpts)

    # Check 2: Data structures should have concrete examples
    check_data = check_data_structures_have_examples(spec_draft)
    checks.append(check_data)
    _log_check(check_data)

    # Check 3: Functions should have I/O examples — PROXY since #2620, so the
    # demotion pass below turns its failure into an advisory. Kept because it
    # grades functions the template's section-5 structure may not cover.
    check_functions = check_functions_have_io_examples(spec_draft)
    checks.append(check_functions)
    _log_check(check_functions)

    # Check 3b (#2620): the structural fact-verifier that carries the gate
    # check 3 used to hold. Bounded by each subsection's own heading, so a
    # neighbouring function's example cannot satisfy it.
    check_func_sections = check_function_spec_sections_have_examples(spec_draft)
    checks.append(check_func_sections)
    _log_check(check_func_sections)

    # Check 4: Change instructions should be specific.
    #
    # #2539 demoted this one check inline, here, by rewriting its result. That
    # hack is gone: #2540 classified every check fact-verifier or
    # proxy-heuristic in one pass, and the demotion below applies the table to
    # all of them uniformly. See `check_classification.py` for this check's
    # entry and the reading that decided it.
    check_instructions = check_change_instructions_specific(spec_draft)
    checks.append(check_instructions)
    _log_check(check_instructions)

    # Check 5: Pattern references should be valid
    check_patterns = check_pattern_references_valid(
        spec_draft, pattern_references, repo_root_str
    )
    checks.append(check_patterns)
    _log_check(check_patterns)

    # Check 6: Import targets should exist (Issue #842; base-aware per #2667)
    check_imports = check_import_targets_exist(
        spec_draft, files_to_modify, repo_root_str, base_branch
    )
    checks.append(check_imports)
    _log_check(check_imports)

    # Check 6b (#3755): calls into existing first-party code the plan does not
    # change must use keywords the callee accepts. A callee that does not parse
    # raises CompletenessCannotCheck (#3767), which halts N3.
    check_calls = check_call_signatures_match(
        spec_draft, files_to_modify, repo_root_str, base_branch
    )
    checks.append(check_calls)
    _log_check(check_calls)

    # Check 7: Spec must not call methods absent from target repo (Issue #1527)
    gathered_symbols: list[str] = state.get("gathered_symbols", [])  # type: ignore[assignment]
    check_symbols = check_api_symbols_exist(
        spec_draft, gathered_symbols, repo_root_str
    )
    checks.append(check_symbols)
    _log_check(check_symbols)

    # Check 8: Visual baselines the run itself makes need a baseline-free
    # oracle (Issue #1902)
    check_baselines = check_visual_baselines_not_self_referential(
        spec_draft, files_to_modify
    )
    checks.append(check_baselines)
    _log_check(check_baselines)

    # Check 9: Every LLD pass criterion must have a test (Issue #2239)
    check_criteria = check_criteria_have_tests(spec_draft, state.get("lld_content", ""))
    checks.append(check_criteria)
    _log_check(check_criteria)

    # Check 10: Error paths the spec mandates must have tests (Issue #2333)
    check_error_paths = check_error_paths_have_tests(spec_draft)
    checks.append(check_error_paths)
    _log_check(check_error_paths)

    # Check 10a (#2741): Section 10 must actually HOLD the test functions.
    # It runs before 10b and 10c because both of those read Section 10 and
    # report "not applicable" when it is empty -- which is what run 12
    # (run-issue4-192453) produced when it left Section 10.1 as a pointer to
    # Section 6. Two gates and a contract mechanism, all silent, all green.
    check_section_ten = check_section_ten_carries_test_functions(spec_draft)
    checks.append(check_section_ten)
    _log_check(check_section_ten)

    # Check 10b (#2706): Section 10's test functions must survive the
    # scaffolder's validator. The scaffolder emits them verbatim (#2316) and
    # the implementation stage refuses a suite that asserts nothing --
    # run-issue4-163140 lost 605 s of approved spec work to that refusal
    # 3.4 s into the next stage. Same extractor, same rule, one stage earlier.
    check_spec_asserts = check_spec_test_functions_have_assertions(
        spec_draft, state.get("issue_number", 0), files_to_modify
    )
    checks.append(check_spec_asserts)
    _log_check(check_spec_asserts)

    # Check 10c (#2707): every test-function parameter must name a fixture
    # the run can resolve -- a pytest builtin, one defined in the block, or
    # one from a plugin the target repo declares. The same spec took `mocker`
    # with no pytest-mock declared and `live_environment` defined nowhere.
    check_spec_fixtures = check_spec_test_fixtures_resolvable(
        spec_draft, repo_root_str, base_branch
    )
    checks.append(check_spec_fixtures)
    _log_check(check_spec_fixtures)

    # Checks 10d and 10e (#4514): the emitted file goes to the target verbatim
    # and the implementer may not change it, so a body the target's own lint
    # refuses, or a tool started from the wrong directory, is a run that
    # cannot finish. The red phase cannot show either: a real run carried both
    # through a passing red phase and failed on them only at the green phase.
    check_spec_lint = check_spec_tests_pass_target_lint(
        spec_draft, state.get("issue_number", 0), files_to_modify, repo_root_str
    )
    checks.append(check_spec_lint)
    _log_check(check_spec_lint)
    check_spec_js = check_spec_tests_start_js_tools_in_their_project(
        spec_draft, state.get("issue_number", 0), files_to_modify, repo_root_str
    )
    checks.append(check_spec_js)
    _log_check(check_spec_js)
    check_spec_filters = check_spec_tests_name_filters_can_match(
        spec_draft, state.get("issue_number", 0), files_to_modify
    )
    checks.append(check_spec_filters)
    _log_check(check_spec_filters)
    # Check 10f (#4519): a TypeScript test body reads only members its types
    # have, where the type is one the plan leaves as it is.
    check_spec_ts = check_spec_typescript_tests_read_real_members(
        spec_draft, files_to_modify, repo_root_str
    )
    checks.append(check_spec_ts)
    _log_check(check_spec_ts)
    # Check 10g (#4691): every module-level Python test fixture whose value is
    # passed to a target validator or jsonschema.validate satisfies the
    # target's schema on the run's base branch.
    check_spec_schemas = check_spec_test_fixtures_match_target_schema(
        spec_draft, repo_root_str, base_branch
    )
    checks.append(check_spec_schemas)
    _log_check(check_spec_schemas)

    # Check 11: Manifest traceability — every manifest row in exactly one
    # test, every test tracing to a real identifier (Issue #2533). A diff, not
    # an LLM judgment; abstains where it cannot parse (#2526).
    #
    # #2633: the LLD is passed because a test may legitimately trace to a
    # requirement or a test-scenario id when the manifest holds no row for it
    # -- the manifest's domain is the injected criteria table alone.
    check_manifest = check_manifest_traceability(
        spec_draft,
        state.get("assertion_manifest_rows", []),
        state.get("lld_content", ""),
    )
    checks.append(check_manifest)
    _log_check(check_manifest)

    # Telemetry (#1812): record detector outcomes for the spec draft (every
    # pass) and the LLD (first pass only). It never changes a check's verdict.
    # #3585 (ADR 0236): a failure to record it halts N3 with the cause. It
    # used to print a WARNING to stdout, and the measurement went missing.
    try:
        _record_hallucination_telemetry(state, spec_draft, gathered_symbols)
    except CompletenessCannotCheck:
        raise
    except Exception as exc:
        # Converted and raised, never swallowed: N3 halts with the cause.
        raise CompletenessCannotCheck(
            f"hallucination telemetry for issue {state.get('issue_number', 0)} "
            f"could not be recorded: {type(exc).__name__}: {exc}"
        ) from exc

    return checks


def _print_results(
    checks: list[CompletenessCheck], completeness_issues: list[str]
) -> None:
    """The console summary of one validation pass."""
    validation_passed = not completeness_issues

    # Report summary. #1870: a check with nothing to check reports passed=True
    # with "not applicable" in its details, so a spec that verified almost
    # nothing still printed "7/7 checks passed" — which read as thorough
    # validation in the run-11 logs. Count and name those separately; they are
    # still not failures, they are just not evidence.
    n_a_count = sum(
        1 for c in checks if c["passed"] and "not applicable" in c["details"].lower()
    )
    passed_count = sum(1 for c in checks if c["passed"]) - n_a_count
    total_count = len(checks)
    summary = f"\n    Results: {passed_count}/{total_count} checks passed"
    if n_a_count:
        summary += f", {n_a_count} not applicable (nothing to check)"
    print(summary)

    if validation_passed:
        if n_a_count:
            print(
                f"    PASSED: {passed_count} check(s) verified, "
                f"{n_a_count} had nothing to verify"
            )
        else:
            print("    PASSED: All completeness checks passed")
    else:
        print(f"    BLOCKED: {len(completeness_issues)} check(s) failed")
        for issue in completeness_issues:
            print(f"      - {issue[:120]}...")


def validate_completeness(state: ImplementationSpecState) -> dict[str, Any]:
    """N3: Check that spec meets mechanical completeness criteria.

    Issue #304: Implementation Readiness Review Workflow

    Runs a series of mechanical checks on the generated spec draft to
    verify it has sufficient detail for autonomous implementation. Failed
    checks produce actionable error messages that guide N2 revision.

    Steps:
    1. Verify spec_draft exists and is non-trivial
    2. Run each completeness check independently
    3. Collect results and determine pass/fail
    4. Return state updates with check results

    Args:
        state: Current workflow state. Requires:
            - spec_draft: Generated Implementation Spec markdown (from N2)
            - files_to_modify: List[FileToModify] from N0
            - pattern_references: List[PatternRef] from N1
            - repo_root: Repository root path; every check that reads the
              target repo needs it, and N3 halts without it (#3585)
            - lld_content: the approved LLD (from N0); N3 halts without it

    Returns:
        Dict with state field updates:
        - completeness_issues: List of issue descriptions (empty if all passed)
        - validation_passed: True if all checks passed
        - completeness_cannot_check: set only when a check cannot run
        - error_message: "" while the draft can still be revised; the reason
          when N3 halts (a check that cannot run, or the iteration cap)
    """
    print("\n[N3] Validating mechanical completeness...")

    spec_draft = state.get("spec_draft", "")

    # --------------------------------------------------------------------------
    # GUARD: a draft too short to check is a draft defect. #3585: it used to
    # return here with an empty error_message, so a halt at the cap carried no
    # reason and the banner read "unknown". It now takes the same bookkeeping
    # as a failed check: revised below the cap, the cap message at the cap.
    # --------------------------------------------------------------------------
    if not spec_draft or len(spec_draft.strip()) < 100:
        print("    [GUARD] BLOCKED: Spec draft is empty or too short")
        checks: list[CompletenessCheck] = []
        completeness_issues = [SHORT_DRAFT_ISSUE]
    else:
        try:
            checks = _run_checks(state, spec_draft)
        except (CompletenessCannotCheck, BaseTreeError, CriteriaTableError) as exc:
            # #3767, #3585: every check that cannot run halts through here;
            # route_after_validation sends it to HALT, which alerts. The base
            # tree and the criteria join raise their own types when git or the
            # criteria table cannot be read (#3585), named here with the cause.
            cause = (
                str(exc) if isinstance(exc, CompletenessCannotCheck)
                else f"{type(exc).__name__}: {exc}"
            )
            message = f"N3 completeness gate cannot run: {cause}"
            print(f"ERROR [N3] {message}", file=sys.stderr)
            return {
                "completeness_issues": [message],
                "validation_passed": False,
                "completeness_cannot_check": message,
                "error_message": message,
            }

        # #2540: a proxy-heuristic never outranks an engaged judge examining
        # the same dimension. Applied here, once, over every check -- so the
        # rule is the table's, not each check's call site's, and a check added
        # tomorrow obeys it without anyone remembering to write the demotion
        # again.
        review_engaged = review_is_engaged(state)
        checks = [_demote_proxies(check, review_engaged) for check in checks]

        completeness_issues = [
            check["details"] for check in checks if not check["passed"]
        ]
        _print_results(checks, completeness_issues)

    validation_passed = len(completeness_issues) == 0

    # Closes #1465: Persist this iteration's failures into a cumulative
    # breakdown so the next N2 revision sees "we already tried fixing this
    # K times" history. Without it, identical failure text yields identical
    # revisions and the spec-revision loop never converges.
    prior_breakdown = list(state.get("prior_completeness_breakdown", []))
    if not validation_passed:
        iteration = state.get("review_iteration", 0)
        prior_breakdown.append({
            "iteration": iteration,
            "failures": list(completeness_issues),
        })

    # Closes #2197: when this failure is the LAST one the budget allows, the
    # router sends it to HALT -- and a router's state writes are discarded at
    # the graph boundary (#2018), so the halt recorded nothing and the banner
    # read "Error: unknown". Below the cap the message stays empty: the run is
    # still going, and a pending revision is not a failure.
    # Closes #2304: a check that first fails on the FINAL revision receives
    # zero revisions, and the stage dies on a failure the drafter was never
    # asked to fix. Measured on boostgauge #7 -- three iterations on
    # `criteria_have_tests`, and satisfying it surfaced
    # `functions_have_io_examples` with the budget already spent.
    #
    # That loop was CONVERGING. A cap exists to stop a loop repeating itself;
    # killing one at the moment it made progress is the opposite of its
    # purpose. Raising the cap only moves the cliff -- the same run would then
    # die on whatever the next fix surfaces.
    #
    # So the distinction is encoded rather than the number raised: a check that
    # has never been shown to the drafter has not been tried once, and is not
    # evidence of non-convergence. It grants exactly one extra revision, once.
    failing_names = [c["check_name"] for c in checks if not c["passed"]]
    shown = list(state.get("checks_shown_to_drafter", []))
    grace_used = list(state.get("grace_revisions_used", []))

    grace_for: list[str] = []
    cap_message = ""
    if not validation_passed:
        iteration = state.get("review_iteration", 0)
        max_iterations = state.get("max_iterations", 3)
        if iteration >= max_iterations:
            grace_for = grant_grace(failing_names, shown, grace_used)
            # #2536: the ceiling decision has ONE authority. The grace clause
            # checked only the base cap, so a completeness failure at the
            # hard ceiling (run-issue331-150920: iteration 9, reached by
            # eight honest converging rounds) was granted a revision carrying
            # iteration 10 — a state the review guard refuses to review. The
            # grace draft was pure spend with unreviewable output, and the
            # halt was the incoherent "routing should have halted earlier"
            # instead of the clean hard-ceiling report.
            from assemblyzero.workflows.implementation_spec.review_progress import (
                CEILING_MULTIPLIER,
                EXIT_CEILING,
                hard_ceiling,
                regeneration_allowed,
            )

            if not regeneration_allowed(iteration, max_iterations):
                if grace_for:
                    print(
                        f"    [CAP] {', '.join(grace_for)} has never been "
                        f"shown to the drafter, but the grant is at its hard "
                        f"ceiling — the revision it would earn could never be "
                        f"reviewed, so it is not granted (#2536)."
                    )
                    grace_for = []
                ceiling = hard_ceiling(max_iterations)
                listed = "; ".join(completeness_issues[:3])
                cap_message = (
                    f"Spec review stopped [{EXIT_CEILING}]: the grant reached "
                    f"its hard ceiling of {ceiling} ({CEILING_MULTIPLIER}x "
                    f"the base cap of {max_iterations}) during a completeness "
                    f"revision — iteration {iteration}'s draft failed "
                    f"{len(completeness_issues)} completeness check(s) and no "
                    f"further regeneration may be granted. Unfixed: {listed}. "
                    f"The draft and every verdict are in lineage; an explicit "
                    f"relaunch grants a fresh cap regime (#2514)."
                )
            elif grace_for:
                grace_used.extend(grace_for)
                print(
                    f"    [CAP] {max_iterations} revision(s) spent, but "
                    f"{', '.join(grace_for)} has never been shown to the "
                    f"drafter. Granting one revision for it (#2304)."
                )
            else:
                listed = "; ".join(completeness_issues[:3])
                # The two halts read differently on purpose. "N revisions ended
                # with 1 unresolved check" reads as a stubborn drafter; when
                # every failing check HAS been tried, that is the true reading.
                tried = sorted(set(failing_names) & set(shown + grace_used))
                # #2526: within "tried", the drafter FAILING to fix a check and
                # the drafter leaving the code untouched are different facts,
                # and the halt says which. When a check's complaint is
                # byte-identical across every prior revision, the flagged
                # content reached the check unchanged every round — evidence
                # of a false positive in the check. str.isupper died exactly
                # this way: three identical complaints, one dead run.
                #
                # #2556: that inference is only sound when the drafter's
                # output actually SURVIVED to the next check. Pinning
                # enforcement (#2532) broke the assumption the day after the
                # wording landed: a reverted revision re-presents the
                # previous bytes, indistinguishable — from the complaint
                # stream alone — from a drafter that changed nothing.
                # run-issue331-092913 halted claiming "the drafter ... left
                # the flagged code unchanged each time" with six [PINNING]
                # refusal lines in the same log; the drafter had made the
                # mandated fix every round and enforcement restored it. So:
                # an identical complaint reads as drafter-left-unchanged
                # ONLY when no pinning reversion happened in this run's
                # revisions; with reversions on the record, enforcement is
                # named and the drafter is not accused. Never attribute an
                # artifact to an actor without proof.
                prior_iters = prior_breakdown[:-1]
                details_by_name = {
                    c["check_name"]: c["details"] for c in checks if not c["passed"]
                }
                identical = [
                    name for name in tried
                    if prior_iters and all(
                        details_by_name[name] in entry["failures"]
                        for entry in prior_iters
                    )
                ]
                # #2561: a conservation override (#2559) is an enforcement
                # intervention exactly as a refusal is — either way the
                # drafter's revision did not reach the check intact.
                reversions = [
                    event for event in state.get("pinning_events", [])
                    if "[PINNING] refused:" in event
                    or "[PINNING] CONSERVATION:" in event
                ]
                declined = [] if reversions else identical
                reverted = identical if reversions else []
                # #2539: the third class. A complaint whose NUMBERS moved
                # under revision while its verdict never did means the
                # drafter complied with the instruction and the check's
                # counter absorbed the compliance — observed live as "found
                # 7, expected 8, 441 lines" becoming "found 8, expected 9,
                # 454 lines": the snippet was added, the spec grew, and the
                # line-derived threshold moved with it. Three revisions that
                # cannot move a blind counter are evidence against the
                # check, not the draft. Detected by digit-normalized
                # identity: same complaint shape every round, only the
                # counts changed.
                def _shape(text: str) -> str:
                    return re.sub(r"\d+", "N", text)

                complied = [
                    name for name in tried
                    if name not in identical and prior_iters and all(
                        any(
                            _shape(details_by_name[name]) == _shape(failure)
                            for failure in entry["failures"]
                        )
                        for entry in prior_iters
                    )
                ]
                kept_failing = [
                    name for name in tried
                    if name not in identical and name not in complied
                ]
                detail = ""
                if kept_failing:
                    # #2561: "survived a revision" claims the drafter's
                    # output reached this check and still failed. With
                    # enforcement interventions on the record that is
                    # unprovable — run-issue331-111729's halt asserted
                    # survival for criteria_have_tests while pinning had
                    # refused the drafter's demanded addition in the same
                    # granted revision. The survival claim survives only a
                    # clean pinning record, because there it is true.
                    if reversions:
                        detail += (
                            f" Each unresolved check was shown to the "
                            f"drafter, but pinning enforcement refused or "
                            f"overrode revision content in this run "
                            f"({len(reversions)} event(s), e.g. "
                            f"{reversions[0]}) — the drafter's revision may "
                            f"not have reached the check intact; read the "
                            f"[PINNING] events before treating these as "
                            f"drafter failures: {', '.join(kept_failing)}."
                        )
                    else:
                        detail += (
                            f" Each unresolved check was shown to the drafter "
                            f"and survived a revision: "
                            f"{', '.join(kept_failing)}."
                        )
                if declined:
                    detail += (
                        f" NOTE: {', '.join(declined)} drew the IDENTICAL "
                        f"complaint on every revision — the drafter was shown "
                        f"it {len(prior_iters)} time(s), no pinning reversion "
                        f"intervened, and the flagged content reached the "
                        f"check unchanged each time. Flagged content "
                        f"surviving every revision untouched is evidence of "
                        f"a false positive in the check, not of an unfixable "
                        f"spec."
                    )
                if reverted:
                    # #4551: the halt names the gate that blocked progress,
                    # and its marker gives it a class (halt_node). A
                    # conservation override refuses a revision entire, so
                    # the check saw the previous draft. A refusal no longer
                    # can: pinning passes a revised line that answers the
                    # round's named complaint, so a refused line answered
                    # none, and the check saw every line that did. That is
                    # also why the old "deadlocked" reading is gone.
                    conserved = [
                        event for event in reversions
                        if "[PINNING] CONSERVATION:" in event
                    ]
                    if conserved:
                        blocked = (
                            f"the conservation gate (spec.conservation_gate), "
                            f"which refused {len(conserved)} revision(s) "
                            f"entire for removing tests no verdict named, so "
                            f"the check was shown the previous draft"
                        )
                    else:
                        blocked = (
                            f"the completeness check(s) {', '.join(reverted)} "
                            f"(spec.completeness_cap). Pinning passes a "
                            f"revised line that carries what the round's "
                            f"completeness complaints name (#4551), so the "
                            f"lines it refused answered none of them, and "
                            f"the check(s) saw every line that did"
                        )
                    detail += (
                        f" NOTE {RECURRENCE_UNDER_PINNING}: "
                        f"{', '.join(reverted)} drew the IDENTICAL "
                        f"complaint on every revision while pinning "
                        f"enforcement reverted revision content in this "
                        f"run ({len(reversions)} refusal(s), e.g. "
                        f"{reversions[0]}). A reverted revision re-presents "
                        f"the previous bytes to the check, so the recurrence "
                        f"cannot be read as the drafter leaving the flagged "
                        f"content unchanged (#2555, #2556). "
                        f"{GATE_THAT_BLOCKED} {blocked}."
                    )
                if complied:
                    detail += (
                        f" NOTE: {', '.join(complied)} COMPLIED WITHOUT "
                        f"EFFECT — the complaint kept its exact shape across "
                        f"every revision with only its counts moving, so the "
                        f"drafter did what the check asked and the check's "
                        f"own threshold absorbed it. That is evidence of a "
                        f"false positive in the check, not of an unfixable "
                        f"spec (#2539)."
                    )
                cap_message = (
                    f"Iteration cap: {max_iterations} revision(s) ended with "
                    f"{len(completeness_issues)} unresolved completeness "
                    f"check(s).{detail} Unfixed: {listed}"
                )

    # A failing set that is about to become a revision prompt has, by
    # definition, been shown to the drafter. Recorded whether the revision is
    # the ordinary kind or a grace, so a grace cannot be claimed twice.
    if not validation_passed and (grace_for or not cap_message):
        for name in failing_names:
            if name not in shown:
                shown.append(name)

    return {
        "completeness_issues": completeness_issues,
        "validation_passed": validation_passed,
        "prior_completeness_breakdown": prior_breakdown,
        "checks_shown_to_drafter": shown,
        "grace_revisions_used": grace_used,
        "grace_revision_for": grace_for,
        "error_message": cap_message,
    }


def _record_hallucination_telemetry(
    state: ImplementationSpecState,
    spec_draft: str,
    gathered_symbols: list[str],
) -> None:
    """Emit hallucination-detector events for this validation pass (#1812).

    Runs the shared detector against the spec draft on every pass, and
    against the LLD once per run — on the first pass, before any revision
    has bumped ``review_iteration`` past 0. The LLD does not change across
    revision cycles, so one measurement per run is the honest count.

    When no symbols were gathered, the detector cannot run; a ``skipped``
    event is recorded instead of silence, so "not checked" is never
    mistaken for "checked, clean".

    Record-only: this function writes events and returns nothing, and no
    event changes a check's verdict. A failure here is still a failure
    (#3585): ``_run_checks`` raises it as ``CompletenessCannotCheck``, so N3
    halts with the cause instead of dropping the measurement.
    """
    iteration: int = state.get("review_iteration", 0)  # type: ignore[assignment]
    repo: str = state.get("repo_root", "")  # type: ignore[assignment]
    issue: int = state.get("issue_number", 0)  # type: ignore[assignment]

    audit_dir_str: str = state.get("audit_dir", "")  # type: ignore[assignment]
    audit_dir = Path(audit_dir_str) if audit_dir_str else None
    az_root_str: str = state.get("assemblyzero_root", "")  # type: ignore[assignment]
    az_root = Path(az_root_str) if az_root_str else None

    symbol_set = set(gathered_symbols)

    artifacts: list[tuple[str, str]] = [("spec_draft", spec_draft)]
    if iteration == 0:
        lld_content: str = state.get("lld_content", "")  # type: ignore[assignment]
        artifacts.insert(0, ("lld", lld_content))

    for artifact_name, text in artifacts:
        if not symbol_set:
            event = build_hallucination_event(
                repo=repo,
                issue=issue,
                artifact=artifact_name,
                iteration=iteration,
                symbols_checked=0,
                flagged={},
                skipped=True,
            )
        else:
            # #2411: the same repo root the gate uses. The docstring's promise
            # that both consumers "measure with the identical yardstick" stops
            # being true the moment one of them can tell first-party from
            # foreign and the other cannot.
            flagged = detect_unknown_method_calls(text, symbol_set, repo)
            event = build_hallucination_event(
                repo=repo,
                issue=issue,
                artifact=artifact_name,
                iteration=iteration,
                symbols_checked=len(symbol_set),
                flagged=flagged,
            )
        record_hallucination_event(event, audit_dir, az_root)


# =============================================================================
# Individual Checks
# =============================================================================


def check_modify_files_have_excerpts(
    spec: str, files: list[FileToModify]
) -> CompletenessCheck:
    """Every 'Modify' file must have current state excerpt.

    Scans the spec for references to each Modify file and verifies that
    there is a code block or excerpt showing the current state of the code
    that will be changed.

    Args:
        spec: Implementation Spec markdown content.
        files: List of FileToModify from the LLD.

    Returns:
        CompletenessCheck with pass/fail result and details.
    """
    modify_files = [
        f for f in files if f.get("change_type") == "Modify"
    ]

    if not modify_files:
        return CompletenessCheck(
            check_name="modify_files_have_excerpts",
            passed=True,
            details="No Modify files in LLD — check not applicable.",
        )

    missing: list[str] = []

    for file_spec in modify_files:
        file_path = file_spec.get("path", "")
        if not file_path:
            continue

        # Look for the file path referenced in the spec
        # Accept both full path and basename references
        basename = Path(file_path).name
        file_mentioned = (
            file_path in spec or basename in spec
        )

        if not file_mentioned:
            missing.append(file_path)
            continue

        # Check for a code block near the file reference
        # Find the position of the file reference and look for a code block
        # within ~2000 chars after it
        pos = spec.find(file_path)
        if pos == -1:
            pos = spec.find(basename)
        if pos == -1:
            missing.append(file_path)
            continue

        # Look for a code block (``` ... ```) within a reasonable range
        search_region = spec[pos : pos + 3000]
        has_code_block = "```" in search_region

        if not has_code_block:
            missing.append(file_path)

    if missing:
        file_list = ", ".join(f"`{f}`" for f in missing[:5])
        suffix = f" (and {len(missing) - 5} more)" if len(missing) > 5 else ""
        return CompletenessCheck(
            check_name="modify_files_have_excerpts",
            passed=False,
            details=(
                f"Missing current state excerpts for Modify files: "
                f"{file_list}{suffix}. Each Modify file MUST include a "
                f"code block showing the current code that will be changed."
            ),
        )

    return CompletenessCheck(
        check_name="modify_files_have_excerpts",
        passed=True,
        details=f"All {len(modify_files)} Modify files have current state excerpts.",
    )


def check_data_structures_have_examples(spec: str) -> CompletenessCheck:
    """Every data structure must have concrete JSON/YAML example.

    Looks for data structure definitions (TypedDict, dataclass, dict schemas)
    in the spec and verifies each has at least one concrete example with
    realistic values, not just the type definition.

    Args:
        spec: Implementation Spec markdown content.

    Returns:
        CompletenessCheck with pass/fail result and details.
    """
    # Find data structure definitions in the spec
    # Look for TypedDict, dataclass, dict, Pydantic model patterns
    structure_patterns = [
        r"(?:class\s+\w+\s*\(.*?TypedDict.*?\))",
        r"(?:class\s+\w+\s*\(.*?BaseModel.*?\))",
        r"(?:@dataclass[^\n]*\n\s*class\s+\w+)",
    ]

    structures_found: list[str] = []
    for pattern in structure_patterns:
        matches = re.findall(pattern, spec, re.IGNORECASE)
        for match in matches:
            # Extract name from "class FooBar(...)"
            name_match = re.search(r"class\s+(\w+)", match)
            if name_match:
                structures_found.append(name_match.group(1))

    if not structures_found:
        # No data structures found — check passes (nothing to validate)
        return CompletenessCheck(
            check_name="data_structures_have_examples",
            passed=True,
            details="No data structure definitions found in spec — check not applicable.",
        )

    # For each structure, look for a concrete example
    # Examples can be JSON blocks, YAML blocks, or Python dict literals
    missing_examples: list[str] = []

    for struct_name in structures_found:
        # Find where this structure is defined/discussed in the spec
        pos = spec.find(struct_name)
        if pos == -1:
            continue

        # Look in a reasonable region after the structure reference
        search_region = spec[pos : pos + 5000]

        # Check for concrete examples: JSON, YAML, or Python dict/instance
        has_json = bool(re.search(r"\{[^}]*[\"'][\w]+[\"']\s*:", search_region))
        has_yaml = bool(re.search(r"^\s+\w+:\s+\S+", search_region, re.MULTILINE))
        has_python_dict = bool(
            re.search(r"\{[^}]*[\"']\w+[\"']\s*:", search_region)
        )
        has_instance = bool(
            re.search(
                rf"{struct_name}\s*\(", search_region
            )
        )
        has_code_example = bool(
            re.search(r"```(?:json|yaml|python|py)?\s*\n.{20,}", search_region)
        )

        if not any([has_json, has_yaml, has_python_dict, has_instance, has_code_example]):
            missing_examples.append(struct_name)

    if missing_examples:
        struct_list = ", ".join(f"`{s}`" for s in missing_examples[:5])
        suffix = (
            f" (and {len(missing_examples) - 5} more)"
            if len(missing_examples) > 5
            else ""
        )
        return CompletenessCheck(
            check_name="data_structures_have_examples",
            passed=False,
            details=(
                f"Data structures missing concrete examples: "
                f"{struct_list}{suffix}. Each data structure MUST have at "
                f"least one JSON/YAML/Python example with realistic values."
            ),
        )

    return CompletenessCheck(
        check_name="data_structures_have_examples",
        passed=True,
        details=(
            f"All {len(structures_found)} data structures have concrete examples."
        ),
    )


#: Words that mark a region as stating a function's inputs or outputs.
#:
#: `expected` is here because it is what drafters actually write (#2302). Draft
#: 008 of the 2026-08-13 boostgauge #7 roll documented every test stub as
#: `-- expected: File contains "position": {"x": 250, "y": 350}` -- a concrete
#: input and a concrete output, three characters from the signature, invisible
#: to a vocabulary that did not include the word.
_IO_WORDS = re.compile(
    r"(?:input|output|returns?|result|example|usage|call|expected|asserts?)",
    re.IGNORECASE,
)

_CONCRETE_VALUES = re.compile(r'(?:\d+|"[^"]+"|True|False|None|\[.*\]|\{.*\})')

#: How far either side of a definition to look for its example.
_WINDOW = 2000


def _is_inside_code_fence(spec: str, offset: int) -> bool:
    """Is `offset` inside a fenced code block?

    Counted by fence parity up to the offset, which is the question the check
    is actually asking. The previous implementation searched FORWARD for a
    fence, which answers "is there a fence later in the document" -- a
    different question that diverges exactly when the block is long, and long
    blocks are what specs with many functions have (#2302).
    """
    return spec.count("```", 0, offset) % 2 == 1


def _is_test_function(name: str) -> bool:
    """Test stubs are documented by their own body, not by example blocks.

    `check_criteria_have_tests` (#2239) requires one test function per LLD pass
    criterion, and the drafter duly writes them. Template 0701 specifies tests
    as a TABLE (its section 8), never as functions carrying the
    `**Input Example:**` / `**Output Example:**` blocks section 5 demands of API
    functions -- so grading a test stub by section 5's rule fails the drafter
    for following its instructions (#2303).

    A test's body IS its input and its assertion IS its expected output, which
    is the documentation this check exists to require. They are exempt, and the
    report says so out loud rather than passing them silently.
    """
    return name.startswith("test_") or name.endswith("_test")


def grant_grace(
    failing_names: list[str], shown: list[str], grace_used: list[str]
) -> list[str]:
    """Which failing checks earn one extra revision past the cap (#2304).

    A pure function per ADR 0224, and deliberately not inlined: a test that
    re-expresses this rule instead of calling it would agree with itself
    forever, which is the #2264 class of green-while-asserting-nothing.

    A check qualifies when it has never reached a revision prompt (`shown`) and
    has never claimed a grace before (`grace_used`). The first condition is the
    whole point -- a check that has not been tried once is not evidence of
    non-convergence. The second bounds it, so a check that alternates pass and
    fail spends its one grace and then meets the wall like anything else.
    """
    return [
        name for name in failing_names
        if name not in shown and name not in grace_used
    ]


#: A Function Specifications subsection: `### 5.2 `compute_needle_angle()``.
#: Template 0701 defines this shape, and both preserved boostgauge specs
#: follow it exactly -- #331's spec carries seven subsections and seven Input
#: Examples, #1's carries two and two.
_FUNC_SPEC_HEADING_RE = re.compile(
    r"^###\s+5\.\d+\s+(.+?)\s*$", re.MULTILINE
)

#: The blocks template 0701 requires inside each such subsection.
_REQUIRED_EXAMPLE_BLOCKS = ("**Input Example:**", "**Output Example:**")

#: A fence delimiter. Same vocabulary `revision_pinning._FENCE_RE` uses, so the
#: two modules agree about where a code block starts and stops (#2681).
_FENCE_LINE_RE = re.compile(r"^```.*$", re.MULTILINE)


def _fenced_spans(text: str) -> tuple[tuple[int, int], ...]:
    """Character spans covered by fenced code blocks, delimiters included.

    An UNTERMINATED fence swallows the remainder of the document. That is the
    generous direction and it is chosen deliberately: this module's consumer
    fails a spec when it cannot find a block, so an over-wide fence costs a
    missed complaint while an over-narrow one costs a false alarm that halts
    the stage (#2687).
    """
    spans: list[tuple[int, int]] = []
    open_at: int | None = None
    for match in _FENCE_LINE_RE.finditer(text):
        if open_at is None:
            open_at = match.start()
        else:
            spans.append((open_at, match.end()))
            open_at = None
    if open_at is not None:
        spans.append((open_at, len(text)))
    return tuple(spans)


def _outside_fences(pos: int, spans: tuple[tuple[int, int], ...]) -> bool:
    return not any(start <= pos < end for start, end in spans)


def function_spec_sections(spec: str) -> list[tuple[str, str, int, int]]:
    """Every `### 5.N` subsection as (heading, body, first line, last line).

    Both line numbers are 1-based and inclusive, and the subsection owns every
    line between them.

    Bounded by the NEXT heading of any level, so a subsection's body is its
    own -- which is the whole difference between this and a window scan.

    **The end line is measured here, from the offsets (#2686), not derived by
    a caller from `body`.** `_FUNC_SPEC_HEADING_RE` ends in `\\s*$`, and that
    `\\s*` eats the heading's own newline before `$` settles, so `body` opens
    somewhere inside the whitespace after the heading rather than at a
    predictable place. A caller counting newlines in `body` is short by
    however much the regex absorbed -- one line for every subsection whose
    heading is followed by a blank, which is all of them under template 0701.

    **Fences are not prose (#2687).** A Python comment at column zero inside an
    example -- `# Called on a Telltale instance with active history` -- matches
    `^#\\s` exactly as a markdown heading does. Reading it as one ended the
    subsection early and hid the `**Output Example:**` four lines below it, so
    the check reported a block missing that was present; boostgauge #421's
    fifth launch halted on a spec that was already correct. The verdict turned
    on whether the model happened to open a code sample with a comment, which
    is the accident-of-phrasing dependence #2620 demoted the window scan for.

    `revision_pinning._blocks` already tracks fence state for the same reason
    and against the same document. This is the same rule in the one place that
    lacked it -- both for the headings that OPEN a subsection and the heading
    that ENDS one, since a bound that ignored fences on one side only would
    leave a fenced `### 5.N` opening a section nothing inside that fence could
    close.
    """
    text = spec or ""
    fences = _fenced_spans(text)
    matches = [
        m for m in _FUNC_SPEC_HEADING_RE.finditer(text)
        if _outside_fences(m.start(), fences)
    ]
    if not matches:
        return []
    next_heading = re.compile(r"^#{1,6}\s", re.MULTILINE)
    out: list[tuple[str, str, int, int]] = []
    for index, match in enumerate(matches):
        start = match.end()
        limit = (
            matches[index + 1].start() if index + 1 < len(matches) else len(text)
        )
        following = next(
            (
                m for m in next_heading.finditer(text, start, limit)
                if _outside_fences(m.start(), fences)
            ),
            None,
        )
        body_end = following.start() if following else limit
        line_no = text.count("\n", 0, match.start()) + 1
        # The line holding the last character the subsection owns. Counting to
        # `body_end` itself would land on the terminating heading whenever the
        # body ends in a newline, which is the ordinary case.
        end_line = max(
            line_no,
            text.count("\n", 0, max(body_end - 1, 0)) + 1,
        )
        out.append((match.group(0).strip(), text[start:body_end], line_no, end_line))
    return out


def check_function_spec_sections_have_examples(spec: str) -> CompletenessCheck:
    """Every Function Specifications subsection carries its example blocks.

    #2620's path back to a hard gate. `functions_have_io_examples` searches a
    +/-2000-character window for vocabulary and any concrete-looking value,
    which cannot tell whether the example belongs to the function it is
    grading -- neighbouring definitions share the window. That is a correlate,
    and the operator demoted it to advisory.

    This asks a bounded, structural question instead: does the subsection that
    documents this function, between its own heading and the next one, contain
    the `**Input Example:**` and `**Output Example:**` blocks template 0701
    requires? Presence within a region is a fact. No neighbour can satisfy it,
    and no repetition of a name can move the verdict.

    Not applicable is not failure: a spec with no `### 5.N` subsections -- a
    spec that adds no functions, or one written before the template -- yields
    no checks and passes, per the #1870 convention.

    The complaint names the subsection HEADING, which occurs verbatim in the
    draft, so revision pinning can read the address (#2555's lesson, swept by
    `test_completeness_message_addressability.py`).

    **It cites the whole subsection, not the heading line (#2686.)** Naming
    `(line 142-142)` addressed the heading and nothing else. `_blocks` splits a
    draft at every top-level `def` inside a fence, and template 0701 opens each
    subsection with a `**Signature:**` fence carrying exactly that -- so the
    cited line named only the six lines from the heading down to `**Signature:**`
    and the remaining sixteen, including the place the missing block has to go,
    stayed locked. Measured on boostgauge run `run-issue41-184913`'s draft with
    one block deleted: 6 of 22 lines free, the insertion point among the locked
    ones. The drafter wrote the demanded edit three times and pinning refused it
    three times, then the edit-script transport rejected the no-op revision and
    the stage halted non-transient.

    A demand to add has no existing line to name, which is the same bind #2560
    found for demanded tests. The address that works is the region the complaint
    already names in prose -- "Add the block inside that subsection" -- so the
    citation now spans it. `named_line_flags` marks every block the range
    overlaps, which is the generous direction it documents, and the span stops
    at the subsection's own end so no neighbouring section is freed.
    """
    sections = function_spec_sections(spec)
    if not sections:
        return CompletenessCheck(
            check_name="function_spec_sections_have_examples",
            passed=True,
            details=(
                "No `### 5.N` function-specification subsections found — "
                "check not applicable."
            ),
        )

    missing: list[str] = []
    for heading, body, line_no, end_line in sections:
        absent = [b for b in _REQUIRED_EXAMPLE_BLOCKS if b not in body]
        if absent:
            missing.append(
                f"{heading} (lines {line_no}-{end_line}) lacks "
                f"{' and '.join(absent)}"
            )

    if missing:
        listed = "; ".join(missing[:5])
        suffix = f" (and {len(missing) - 5} more)" if len(missing) > 5 else ""
        # No section number of the template here (#4552): pinning reads
        # "section 5" as the DRAFT's Section 5 and would unlock every
        # function subsection, the passing ones included.
        return CompletenessCheck(
            check_name="function_spec_sections_have_examples",
            passed=False,
            details=(
                f"{len(missing)} of {len(sections)} function-specification "
                f"subsection(s) are missing a required example block: "
                f"{listed}{suffix}. Add the block inside that subsection; "
                f"template 0701 requires both in every function subsection."
            ),
        )

    return CompletenessCheck(
        check_name="function_spec_sections_have_examples",
        passed=True,
        details=(
            f"All {len(sections)} function-specification subsection(s) carry "
            f"an Input Example and an Output Example."
        ),
    )


def check_functions_have_io_examples(spec: str) -> CompletenessCheck:
    """Every non-test function must have input/output examples.

    **Classified a PROXY-heuristic and demoted to advisory (#2620.)** The
    window scan below cannot tell whether the example it finds belongs to the
    function it is grading, so its failure is a correlate rather than a fact.
    `check_function_spec_sections_have_examples` above is the fact-verifier
    that replaces its authority; this stays as an advisory second opinion,
    because it grades functions the template's section-5 structure may not
    cover.

    Judged at each function's DEFINITION SITE, once per function. The previous
    implementation scanned a forward-only window from every textual occurrence
    of the name and passed the function if any one of them looked documented,
    which made the verdict depend on how often a name happened to be repeated:
    in draft 008 `save_on_exit` occurred 34 times and passed on the strength of
    a few lucky windows, while each `test_req_N` occurred exactly once and
    failed. Same documentation, opposite verdicts (#2302).

    Args:
        spec: Implementation Spec markdown content.

    Returns:
        CompletenessCheck with pass/fail result and details.
    """
    definitions = [
        (m.group(1), m.start())
        for m in re.finditer(r"(?:async\s+)?def\s+(\w+)\s*\(", spec)
    ]

    graded: list[tuple[str, int]] = []
    exempt_tests: set[str] = set()
    for name, pos in definitions:
        if name.startswith("_") or name in ("__init__", "__str__", "__repr__"):
            continue
        if _is_test_function(name):
            exempt_tests.add(name)
            continue
        graded.append((name, pos))

    def _exempt_note() -> str:
        if not exempt_tests:
            return ""
        # No section number of the template (#4552): pinning would read it as
        # the draft's section of that number.
        return (
            f" {len(exempt_tests)} test function(s) were NOT checked: a test's "
            f"body is its input and its assertion is its expected output "
            f"(template 0701 specifies tests as a table, not as "
            f"functions carrying example blocks)."
        )

    if not graded:
        return CompletenessCheck(
            check_name="functions_have_io_examples",
            passed=True,
            details=(
                "No public non-test function signatures found in spec — check "
                "not applicable." + _exempt_note()
            ),
        )

    missing_examples: list[str] = []
    seen: set[str] = set()

    for func_name, pos in graded:
        if func_name in seen:
            continue
        seen.add(func_name)

        # Both directions: an example placed ABOVE the signature counts, and a
        # function inside a long fenced block can no longer be judged by
        # whether the closing fence happens to fall within reach.
        region = spec[max(0, pos - _WINDOW) : pos + _WINDOW]

        has_values = bool(_CONCRETE_VALUES.search(region))
        if not has_values:
            missing_examples.append(func_name)
            continue

        if _is_inside_code_fence(spec, pos) or "```" in region:
            continue
        if _IO_WORDS.search(region):
            continue

        missing_examples.append(func_name)

    if missing_examples:
        # #2590: the backticked span carries the BARE name; the readable
        # call form sits outside it. `named_tokens` parses what is inside
        # backticks verbatim, so `compute_needle_angle()` -- parens included
        # -- occurs in a draft only when the function happens to take no
        # arguments. Two drafts differing solely in the parameter list drew
        # a byte-identical complaint, one addressable and one not, and the
        # broken case is the ordinary one. The bare name appears verbatim in
        # every `def` line, so the token now lands and the demanded example
        # survives enforcement instead of being reverted as content no
        # verdict named (registry class 3, standard 0029).
        #
        # Dropping the parens rather than adding a second span: the sentence
        # already says "Functions", so the call form earned nothing, and a
        # second `name()` span would parse as a token that matches nothing.
        # Loosening `named_tokens` to strip trailing parens was the other
        # candidate and is rejected -- that vocabulary is shared by every
        # complaint, and a looser token matches more than it should.
        func_list = ", ".join(f"`{f}`" for f in missing_examples[:5])
        suffix = (
            f" (and {len(missing_examples) - 5} more)"
            if len(missing_examples) > 5
            else ""
        )
        return CompletenessCheck(
            check_name="functions_have_io_examples",
            passed=False,
            details=(
                f"Functions missing input/output examples: "
                f"{func_list}{suffix}. Each function MUST have at least one "
                f"example with concrete input values and expected output."
                + _exempt_note()
            ),
        )

    return CompletenessCheck(
        check_name="functions_have_io_examples",
        passed=True,
        details=(
            f"All {len(seen)} public non-test functions have I/O examples."
            + _exempt_note()
        ),
    )


def check_change_instructions_specific(spec: str) -> CompletenessCheck:
    """Change instructions should be diff-level specific — a DENSITY HEURISTIC.

    #2539: this check is ADVISORY at the node — its failure is printed, never
    gated on. The measurement is a proxy (fence count per ~50 lines, indicator
    count per ~30), and because both thresholds derive from line count, a
    drafter's compliance grows the spec and can move the demand with it —
    observed live as 7-of-8 at 441 lines becoming 8-of-9 at 454. The N5
    adversarial reviewer judges concreteness and executability directly; this
    heuristic only surfaces a hint the operator can read in the log.

    The fence counter counts EVERY fence pair regardless of language tag —
    python, diff, text — so guidance in any fence form registers (verified
    against the run-issue331-200815 draft while refuting the hypothesis that
    non-Python fences were skipped: that scan note belonged to the
    api-symbols checker). Per-tag counts are included in the details so the
    composition is visible at a glance.

    Args:
        spec: Implementation Spec markdown content.

    Returns:
        CompletenessCheck with pass/fail result and details.
    """
    # Count specificity indicators in the spec
    indicator_counts: dict[str, int] = {}
    total_indicators = 0

    for pattern in SPECIFICITY_INDICATORS:
        matches = re.findall(pattern, spec, re.IGNORECASE)
        count = len(matches)
        if count > 0:
            indicator_counts[pattern] = count
            total_indicators += count

    # Count code blocks specifically (strong indicator). EVERY fence pair
    # counts, whatever its tag — the check's own advice says "diff-level
    # guidance", so a diff or text fence satisfying that advice must move
    # this number (#2539 ask 2).
    code_blocks = re.findall(r"```[\s\S]*?```", spec)
    code_block_count = len(code_blocks)

    # Per-tag composition, so a reader can see at a glance what kinds of
    # fences the count is made of (#2539: a skip must be visible).
    tag_counts: dict[str, int] = {}
    for block in code_blocks:
        first_line = block.splitlines()[0] if block.splitlines() else "```"
        tag = first_line[3:].strip() or "(untagged)"
        tag_counts[tag] = tag_counts.get(tag, 0) + 1
    by_tag = ", ".join(
        f"{tag}={count}" for tag, count in sorted(tag_counts.items())
    ) or "none"

    # The spec should have substantial code blocks for specificity
    # Minimum thresholds based on spec size
    spec_lines = len(spec.splitlines())

    # At least 1 code block per 50 lines of spec, minimum 3
    min_code_blocks = max(3, spec_lines // 50)

    if code_block_count < min_code_blocks:
        return CompletenessCheck(
            check_name="change_instructions_specific",
            passed=False,
            details=(
                f"Insufficient code blocks for specificity: found "
                f"{code_block_count} (by tag: {by_tag}), expected at least "
                f"{min_code_blocks} for a {spec_lines}-line spec. Change "
                f"instructions benefit from before/after code snippets, line "
                f"references, or diff-level guidance — every fence tag "
                f"counts."
            ),
        )

    # Also check for minimum total specificity indicators
    min_indicators = max(5, spec_lines // 30)

    if total_indicators < min_indicators:
        return CompletenessCheck(
            check_name="change_instructions_specific",
            passed=False,
            details=(
                f"Change instructions lack specificity: found "
                f"{total_indicators} specificity indicators, expected at "
                f"least {min_indicators}. Include line references, "
                f"before/after snippets, and precise modification targets."
            ),
        )

    return CompletenessCheck(
        check_name="change_instructions_specific",
        passed=True,
        details=(
            f"Change instructions have adequate specificity: "
            f"{code_block_count} code blocks, "
            f"{total_indicators} specificity indicators."
        ),
    )


def check_pattern_references_valid(
    spec: str,
    pattern_refs: list[PatternRef],
    repo_root_str: str = "",
) -> CompletenessCheck:
    """Verify referenced patterns exist at specified locations.

    Checks that pattern references included in the spec (file:line
    locations) point to real code in the repository. This prevents
    the implementation agent from following stale or incorrect references.

    Args:
        spec: Implementation Spec markdown content.
        pattern_refs: List of PatternRef from N1 (codebase analysis).
        repo_root_str: Repository root path string.

    Returns:
        CompletenessCheck with pass/fail result and details.

    Raises:
        CompletenessCannotCheck: there are references to check and no repo
            root to check them in (#3585). This used to pass, "skipping file
            existence checks".
    """
    if not pattern_refs:
        # N1 finding no pattern references is an answer, not a failure.
        return CompletenessCheck(
            check_name="pattern_references_valid",
            passed=True,
            details="No pattern references provided — check not applicable.",
        )

    if not repo_root_str:
        raise CompletenessCannotCheck(
            f"pattern_references_valid cannot check {len(pattern_refs)} "
            f"pattern reference(s): N3 was given no repo root to find them in"
        )

    repo_root = Path(repo_root_str)
    invalid_refs: list[str] = []

    for ref in pattern_refs:
        file_path = ref.get("file_path", "")
        start_line = ref.get("start_line", 0)
        end_line = ref.get("end_line", 0)

        if not file_path:
            continue

        # Check if this pattern is actually referenced in the spec
        if file_path not in spec:
            # Pattern from N1 not used in spec — skip validation
            continue

        # Verify the file exists
        full_path = repo_root / file_path
        if not full_path.exists():
            invalid_refs.append(
                f"`{file_path}` — file does not exist"
            )
            continue

        # Verify the line range is valid
        if start_line > 0 or end_line > 0:
            try:
                content = full_path.read_text(encoding="utf-8")
                total_lines = len(content.splitlines())

                if start_line > total_lines:
                    invalid_refs.append(
                        f"`{file_path}:{start_line}` — line {start_line} "
                        f"exceeds file length ({total_lines} lines)"
                    )
                elif end_line > total_lines:
                    invalid_refs.append(
                        f"`{file_path}:{start_line}-{end_line}` — "
                        f"end line {end_line} exceeds file length "
                        f"({total_lines} lines)"
                    )
            except (OSError, UnicodeDecodeError) as e:
                invalid_refs.append(
                    f"`{file_path}` — cannot read file: {e}"
                )

    if invalid_refs:
        ref_list = "; ".join(invalid_refs[:5])
        suffix = (
            f" (and {len(invalid_refs) - 5} more)"
            if len(invalid_refs) > 5
            else ""
        )
        return CompletenessCheck(
            check_name="pattern_references_valid",
            passed=False,
            details=(
                f"Invalid pattern references in spec: {ref_list}{suffix}. "
                f"Pattern references MUST point to existing files at valid "
                f"line ranges."
            ),
        )

    return CompletenessCheck(
        check_name="pattern_references_valid",
        passed=True,
        details=(
            f"All pattern references validated "
            f"({len(pattern_refs)} references checked)."
        ),
    )


def check_import_targets_exist(
    spec: str,
    files: list[FileToModify],
    repo_root_str: str = "",
    base_branch: str = "",
) -> CompletenessCheck:
    """Verify that imports referenced in the spec point to existing modules.

    Issue #842: Catches the scenario where the spec instructs code to import
    from modules that don't exist (e.g., `from assemblyzero.core.metrics import X`
    when assemblyzero.core.metrics doesn't exist). Cross-references against
    the spec's Files Changed table for new files the spec itself creates.

    #2667: a first-party import that fails filesystem resolution is probed
    against the run's base ref before being declared missing. The checkout is
    the default branch (#2012); mid-arc, a Modify file can ship only on the
    base — run-issue379-002604 declared `boostgauge.skins.stingray`
    nonexistent while `origin/hardening-run-19` carried it, and the false
    complaint deadlocked with pinning for three revisions.

    Args:
        spec: Implementation Spec markdown content.
        files: List of FileToModify from the LLD.
        repo_root_str: Repository root path string.
        base_branch: The branch the run builds on ("" preserves the
            filesystem-only behaviour for standalone runs).

    Returns:
        CompletenessCheck with pass/fail result and details.

    Raises:
        CompletenessCannotCheck: no repo root, or the target environment
            cannot answer for the third-party imports (#3585). Both used to
            pass, the first as "skipping" and the second with a note.
    """
    if not repo_root_str:
        raise CompletenessCannotCheck(
            "import_targets_exist cannot run: N3 was given no repo root to "
            "resolve the spec's imports against"
        )

    repo_root = Path(repo_root_str)

    # #2667: resolve the base ref once; consulted only when the filesystem
    # says no. Empty base_branch keeps today's behaviour exactly.
    base_ref_name = base_ref(repo_root, base_branch) if base_branch else ""

    # Collect paths of files the spec is creating (new "Add" files)
    new_file_paths: set[str] = set()
    for f in files:
        if f.get("change_type", "").lower() == "add":
            path = f.get("path", "")
            if path:
                new_file_paths.add(path)

    # Extract `from X import Y` and `import X` patterns from code blocks in spec
    # Only look inside code blocks to avoid matching prose
    code_block_pattern = re.compile(r"```[\w]*\s*\n(.*?)```", re.DOTALL)
    import_pattern = re.compile(
        r"(?:from\s+([\w.]+)\s+import|^import\s+([\w.]+))", re.MULTILINE
    )

    unresolvable: list[str] = []
    checked: set[str] = set()
    # #1901: dotted imports that are neither stdlib nor first-party are
    # third-party (PIL.Image, psutil.*, requests.adapters). Walking the repo
    # tree for those flagged Pillow as "nonexistent" and cost a revision
    # cycle per affected spec. They validate against the TARGET repo's
    # own environment instead — grouped by top-level for one batched probe.
    first_party_tops = _first_party_tops(repo_root)
    third_party: dict[str, list[str]] = {}

    for block_match in code_block_pattern.finditer(spec):
        block_content = block_match.group(1)
        for imp_match in import_pattern.finditer(block_content):
            module_path = imp_match.group(1) or imp_match.group(2)
            if not module_path or module_path in checked:
                continue
            checked.add(module_path)

            # Skip stdlib and common third-party
            top_level = module_path.split(".")[0]
            if top_level in _KNOWN_STDLIB_TOPS:
                continue

            # Only validate internal imports (heuristic: contains a dot
            # suggesting it's a project-internal path, or starts with a
            # known project package directory)
            if "." not in module_path:
                continue

            # Check if it resolves on disk
            if _import_resolves(module_path, repo_root, new_file_paths):
                continue

            if top_level in first_party_tops:
                # #2667: absent from the checkout is not absent from the run —
                # the base may ship it. Probe git before declaring it missing.
                if base_ref_name and _resolves_on_base(
                    module_path, repo_root, base_ref_name
                ):
                    continue
                unresolvable.append(module_path)
            else:
                third_party.setdefault(top_level, []).append(module_path)

    if third_party:
        # The target env is the only honest authority for third-party imports
        # (#1904: wrong-environment answers are worse than none). #3585: when
        # it cannot answer, the probe raises and N3 halts; the imports used to
        # pass with a note that they were not validated.
        probe = _probe_target_env(repo_root, sorted(third_party))
        for top, modules in sorted(third_party.items()):
            if not probe.get(top, False):
                unresolvable.extend(modules)

    if unresolvable:
        mod_list = ", ".join(f"`{m}`" for m in unresolvable[:5])
        suffix = f" (and {len(unresolvable) - 5} more)" if len(unresolvable) > 5 else ""
        # #2667: say what was actually consulted — a complaint that names the
        # base it checked cannot be mistaken for one that never looked.
        base_clause = (
            f", nor exist on the run's base `{base_ref_name}`"
            if base_ref_name
            else ""
        )
        # #3760: name the module that does exist, when one shares the missing
        # module's final name in the same package. "Missing" alone left the
        # drafter guessing `boostgauge.stingray` for `boostgauge.skins.stingray`
        # until the revision cap.
        hints = []
        for module in unresolvable[:5]:
            if module.split(".")[0] not in first_party_tops:
                continue
            found = _same_named_modules(module, repo_root, base_ref_name)
            if found:
                hints.append(
                    f"`{module}` -> did you mean "
                    + " or ".join(f"`{m}`" for m in found) + "?"
                )
        hint_clause = (" " + " ".join(hints)) if hints else ""
        return CompletenessCheck(
            check_name="import_targets_exist",
            passed=False,
            details=(
                f"Imports in spec reference modules that neither exist, nor "
                f"are created by this spec{base_clause}, nor import in the "
                f"target repo's environment: {mod_list}{suffix}.{hint_clause} For "
                f"first-party modules, verify the path; for third-party, add "
                f"the dependency to the target repo or fix the import."
            ),
        )

    return CompletenessCheck(
        check_name="import_targets_exist",
        passed=True,
        details=f"All {len(checked)} import targets validated.",
    )


def _same_named_modules(
    module_path: str, repo_root: Path, base_ref_name: str, limit: int = 3
) -> list[str]:
    """Existing modules in the same top-level package whose final name matches
    the missing module's, as dotted paths, on disk or on the run's base (#3760).
    """
    parts = [p for p in module_path.split(".") if p]
    if len(parts) < 2:
        return []
    top, last = parts[0], parts[-1]
    prefixes = _SOURCE_ROOT_PREFIXES + _discover_pyproject_source_roots(repo_root)
    found: set[str] = set()

    def dotted(rel: str, prefix: str) -> str:
        rel = rel[len(prefix) + 1:] if prefix and rel.startswith(prefix + "/") else rel
        rel = rel.removesuffix("/__init__.py").removesuffix(".py")
        return rel.replace("/", ".")

    for prefix in prefixes:
        package = (repo_root / prefix / top) if prefix else (repo_root / top)
        if package.is_dir():
            for path in package.rglob("*.py"):
                rel = path.relative_to(repo_root).as_posix()
                if path.stem == last or (path.name == "__init__.py" and path.parent.name == last):
                    found.add(dotted(rel, prefix))
        if base_ref_name:
            where = f"{prefix}/{top}" if prefix else top
            listing = subprocess.run(
                ["git", "ls-tree", "-r", "--name-only", base_ref_name, "--", where],
                cwd=str(repo_root), capture_output=True, text=True,
                encoding="utf-8", errors="replace", check=False,
            )
            if listing.returncode != 0:
                # #3585: a path absent from the ref lists nothing and exits 0;
                # a non-zero exit is git failing (a bad ref), and an empty
                # stdout must not read as "no module of that name".
                raise CompletenessCannotCheck(
                    f"import_targets_exist cannot list {where} on "
                    f"{base_ref_name} in {repo_root}: `git ls-tree` exited "
                    f"{listing.returncode}: "
                    f"{listing.stderr.strip() or '(no stderr)'}"
                )
            for rel in listing.stdout.splitlines():
                if rel.endswith((f"/{last}.py", f"/{last}/__init__.py")):
                    found.add(dotted(rel, prefix))
    found.discard(module_path)
    return sorted(found)[:limit]


def _module_source(
    module_path: str, repo_root: Path, base_ref_name: str
) -> tuple[str, str]:
    """(repo-relative path, source) of first-party module `module_path`, read
    from the checkout or, failing that, the run's base (#3755). ("", "") when
    it is in neither."""
    prefixes = _SOURCE_ROOT_PREFIXES + _discover_pyproject_source_roots(repo_root)
    for candidate in _module_candidates(module_path):
        for prefix in prefixes:
            rel = (Path(prefix) / candidate) if prefix else candidate
            on_disk = repo_root / rel
            if on_disk.is_file():
                return rel.as_posix(), on_disk.read_text(encoding="utf-8", errors="replace")
            if base_ref_name:
                text = read_from_base(repo_root, base_ref_name, rel.as_posix())
                if text:
                    return rel.as_posix(), text
    return "", ""


def _accepted_keywords(tree: ast.Module, name: str) -> tuple[set[str] | None, str]:
    """The keywords top-level `name` accepts, and its signature as text.

    A class is read through its own `__init__`; a class without one (a
    dataclass, a NamedTuple, an inherited constructor) cannot be judged from
    its source alone and returns None, as does any signature taking
    ``**kwargs``. None means: do not check this callee.
    """
    for node in tree.body:
        func = None
        label = name
        if isinstance(node, ast.ClassDef) and node.name == name:
            func = next(
                (n for n in node.body
                 if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                 and n.name == "__init__"),
                None,
            )
            if func is None:
                return None, ""
            label = f"{name}.__init__"
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            func = node
        if func is None:
            continue
        args = func.args
        if args.kwarg is not None:
            return None, ""
        accepted = {a.arg for a in args.args} | {a.arg for a in args.kwonlyargs}
        return accepted, f"{label}({ast.unparse(args)})"
    return None, ""


def check_call_signatures_match(
    spec: str,
    files: list[FileToModify],
    repo_root_str: str = "",
    base_branch: str = "",
) -> CompletenessCheck:
    """A spec's calls into existing first-party code use keywords it accepts (#3755).

    `api_symbols_exist` checks that a called method exists and
    `import_targets_exist` that a module does; neither checks the keyword
    arguments of a call into code the plan does not change. boostgauge #2
    run-issue2-024542 built `Telltale(duration=...)` against
    `Telltale.__init__(self, window, decay_rate=None)` in a file the plan did
    not own, and the implementer could only answer NO-EDIT until the green
    phase ran out.

    Reads by `ast` only: the spec's Python fences for imports and calls, the
    callee's module for its signature. A callee the plan Adds or Modifies is
    skipped, since the spec may be changing it; so is a class without its own
    `__init__` and any signature with `**kwargs`. A fence that does not parse
    is left to `python_fences_parse`.

    No repo root raises ``CompletenessCannotCheck`` (#3585); it used to pass
    as "not applicable".
    """
    if not repo_root_str:
        raise CompletenessCannotCheck(
            "call_signatures_match cannot run: N3 was given no repo root to "
            "read the callees from"
        )
    repo_root = Path(repo_root_str)
    base_ref_name = base_ref(repo_root, base_branch) if base_branch else ""
    first_party = _first_party_tops(repo_root)
    planned = {
        str(f.get("path", "")).replace("\\", "/")
        for f in files
        if f.get("change_type", "").lower() in ("add", "modify")
    }

    trees: list[ast.Module] = []
    for match in _CODE_FENCE_RE.finditer(spec):
        tag = (match.group(1) or "").lower()
        if tag not in _PYTHON_FENCE_TAGS and tag not in _UNDECLARED_FENCE_TAGS:
            continue
        try:
            trees.append(ast.parse(_normalize_fence(match.group(2))))
        except (SyntaxError, ValueError, RecursionError):
            # Not a failure path (#3767). A fence tagged Python that does not
            # parse fails this same draft under python_fences_parse, by name
            # (#2526); an untagged fence that does not parse claimed no
            # Python, so it holds no calls to check.
            continue

    # local name -> (accepted keywords, signature text)
    signatures: dict[str, tuple[set[str], str]] = {}
    module_trees: dict[str, ast.Module | None] = {}
    for tree in trees:
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom) or not node.module or node.level:
                continue
            if node.module.split(".")[0] not in first_party:
                continue
            if node.module not in module_trees:
                rel, source = _module_source(node.module, repo_root, base_ref_name)
                if not source or rel in planned:
                    module_trees[node.module] = None
                else:
                    try:
                        module_trees[node.module] = ast.parse(source)
                    except SyntaxError as exc:
                        # #3767: a callee that does not parse means this check
                        # cannot run, and "could not check" is not "passed"
                        # (ADR 0236). No revision of the draft can fix the
                        # repo's own module, so the run halts.
                        raise CompletenessCannotCheck(
                            f"call_signatures_match cannot check calls into "
                            f"`{node.module}`: {rel} on "
                            f"{base_ref_name or 'the checkout'} does not parse "
                            f"(line {exc.lineno}: {exc.msg})"
                        ) from exc
            module_tree = module_trees[node.module]
            if module_tree is None:
                continue
            for alias in node.names:
                accepted, text = _accepted_keywords(module_tree, alias.name)
                if accepted is not None:
                    signatures[alias.asname or alias.name] = (accepted, text)

    findings: list[str] = []
    seen: set[tuple[str, str]] = set()
    for tree in trees:
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
                continue
            entry = signatures.get(node.func.id)
            if entry is None:
                continue
            accepted, text = entry
            for kw in node.keywords:
                if kw.arg is None or kw.arg in accepted or (node.func.id, kw.arg) in seen:
                    continue
                seen.add((node.func.id, kw.arg))
                findings.append(f"`{node.func.id}({kw.arg}=...)`: `{text}` takes no `{kw.arg}`")

    if findings:
        return CompletenessCheck(
            check_name="call_signatures_match",
            passed=False,
            details=(
                "Spec calls existing first-party code with keywords it does not "
                "accept: " + "; ".join(findings[:5])
                + (f" (and {len(findings) - 5} more)" if len(findings) > 5 else "")
                + ". Use the callee's real parameters; the plan does not change it."
            ),
        )
    return CompletenessCheck(
        check_name="call_signatures_match",
        passed=True,
        details=f"{len(signatures)} existing first-party callee(s) checked.",
    )


# Literal marker a spec must carry when it touches visual baselines (#1902).
# The drafter prompt teaches it; this check enforces it mechanically.
_BASELINE_INDEPENDENT_MARKER = "baseline-independent"

_IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".bmp", ".gif")


def check_visual_baselines_not_self_referential(
    spec: str,
    files: list[FileToModify],
) -> CompletenessCheck:
    """Baselines made by the run under test must not be the only oracle.

    Issue #1902: the pipeline generated tests/visual/baselines/*.png in
    the same run that generated the renderer, then compared the renderer
    against them — a systematically wrong first render (inverted needle,
    mirrored dial) becomes its own reference and passes forever. Any spec
    that adds or regenerates baseline images must declare property
    assertions computable WITHOUT a baseline, in a section carrying the
    literal marker "baseline-independent". The revise loop can heal this
    (#1892), so it fails the completeness gate rather than halting.
    """
    baseline_touches: list[str] = []
    for f in files:
        change_type = f.get("change_type", "").lower()
        if change_type not in ("add", "modify"):
            continue
        raw_path = f.get("path", "")
        if not raw_path:
            continue
        path = raw_path.lower().replace("\\", "/")
        in_baseline_dir = "/baselines/" in f"/{path}"
        is_test_image = path.endswith(_IMAGE_SUFFIXES) and "/tests/" in f"/{path}"
        if in_baseline_dir or is_test_image:
            baseline_touches.append(raw_path)

    if not baseline_touches:
        return CompletenessCheck(
            check_name="visual_baselines_not_self_referential",
            passed=True,
            details="Spec touches no visual baseline images.",
        )

    if _BASELINE_INDEPENDENT_MARKER in spec.lower():
        return CompletenessCheck(
            check_name="visual_baselines_not_self_referential",
            passed=True,
            details=(
                f"{len(baseline_touches)} baseline image(s) touched with a "
                f"declared {_BASELINE_INDEPENDENT_MARKER} section."
            ),
        )

    path_list = ", ".join(f"`{p}`" for p in baseline_touches[:5])
    suffix = (
        f" (and {len(baseline_touches) - 5} more)"
        if len(baseline_touches) > 5
        else ""
    )
    return CompletenessCheck(
        check_name="visual_baselines_not_self_referential",
        passed=False,
        details=(
            f"Spec creates/regenerates visual baseline images that the run "
            f"itself produces: {path_list}{suffix}. A systematically wrong "
            f"first render would become its own reference and pass forever. "
            f"Add property assertions computable WITHOUT a baseline (e.g. "
            f"needle tip at the expected angle for a discriminating value) "
            f"in a section explicitly marked '{_BASELINE_INDEPENDENT_MARKER}', "
            f"or name an independent reference source for the baselines in "
            f"such a section."
        ),
    )


def check_criteria_have_tests(spec: str, lld_content: str) -> CompletenessCheck:
    """Every LLD pass criterion must have a test in the spec (Issue #2239).

    The counting job the adversarial reviewer was doing. In run-issue7-082047 it
    cost three iterations and the stage still died at the cap with "completely
    omits 12 required state matrix tests" among the reasons; here it is free and
    names all twelve at iteration zero, so one revision can fix the whole set.

    #3585 (ADR 0236): a check that cannot run is not a pass. No LLD, an LLD
    with no pass-criteria table, and criteria with no REQ tag to join on all
    raise ``CompletenessCannotCheck``. They used to pass as "not applicable",
    and no revision of the spec can fix any of them: the defect is upstream.
    """
    if not lld_content.strip():
        raise CompletenessCannotCheck(
            "criteria_have_tests cannot read the LLD's pass criteria: N3 was "
            "given no LLD content"
        )

    report = criteria_coverage(spec, lld_content)
    if not report.ran:
        raise CompletenessCannotCheck(
            f"criteria_have_tests cannot check the spec against the LLD: "
            f"{report.reason}"
        )
    return CompletenessCheck(
        check_name="criteria_have_tests",
        passed=report.ok,
        details=format_coverage_report(report),
    )


def check_error_paths_have_tests(spec: str) -> CompletenessCheck:
    """Error paths the spec mandates must have tests (Issue #2333).

    A spec can pass every check above, report full requirement coverage, and
    still be unable to clear the 95 percent statement gate it is graded
    against two stages later. run-issue7-153937 did exactly that: twenty-three
    tests, all green, 80 percent statements, and every missed statement an
    error path or a platform branch its Section 11.1 conventions had mandated.

    The failure surfaced at N5, in a loop that can add tests but cannot add
    the requirement that justifies them. Here it surfaces at iteration zero,
    where the drafter is still writing Section 10.
    """
    report = error_path_coverage(spec)
    return CompletenessCheck(
        check_name="error_paths_have_tests",
        passed=report.ok,
        details=format_error_path_report(report),
    )


# ---------------------------------------------------------------------------
# Section 10's test functions, graded by the stage that will run them
# (#2706, #2707)
# ---------------------------------------------------------------------------
#
# Since #2316 the scaffolder emits the spec's Section 10 test functions
# verbatim, and `validate_tests_mechanical` then refuses a suite whose
# functions assert nothing. Both were right on boostgauge run-issue4-163140
# (2026-09-02): the spec passed twelve completeness checks and an APPROVED
# review, and the implementation stage refused it 3.4 s later, deterministic
# on regeneration, because eleven of its thirteen tests were a comment and
# `pass`, and seven took `mocker` (no pytest-mock declared), `benchmark` (no
# pytest-benchmark declared) or `live_environment` (defined nowhere).
#
# These two checks ask the same questions one stage earlier, where the drafter
# can still respond -- with the SAME extractor and the SAME rule the testing
# workflow uses, so the verdicts cannot drift (#1698). Each complaint names the
# function in backticks and cites its `lines N-M` span, the #2686 shape, so
# revision pinning opens exactly the function the drafter has to rewrite and
# nothing beside it.

#: Fixtures a pytest plugin injects by parameter name, keyed by the
#: distribution the target repo would have to declare. A closed map, never a
#: pattern: a name is added only with the plugin that provides it named
#: beside it, and a plugin absent from this map is treated as providing
#: nothing (#2707).
_PLUGIN_FIXTURES: dict[str, frozenset[str]] = {
    "pytest-mock": frozenset({
        "mocker", "class_mocker", "module_mocker", "package_mocker",
        "session_mocker",
    }),
    "pytest-asyncio": frozenset({
        "event_loop", "unused_tcp_port", "unused_tcp_port_factory",
        "unused_udp_port", "unused_udp_port_factory",
    }),
    "pytest-httpx": frozenset({"httpx_mock"}),
    "pytest-benchmark": frozenset({"benchmark", "benchmark_weave"}),
    "pytest-xdist": frozenset({"worker_id", "testrun_uid"}),
    "pytest-cov": frozenset({"cov"}),
}

#: The leading distribution name of a PEP 508 requirement string
#: (``pytest-mock>=3``, ``pytest_mock (>=3,<4)``, ``pytest-mock[extra]``).
_REQUIREMENT_NAME_RE = re.compile(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)")

#: The validator's per-function complaint, ``Function 'test_x' <what>``.
_VALIDATOR_FUNCTION_RE = re.compile(r"^Function '(test_\w+)' (.+)$")


def _normalise_distribution(name: str) -> str:
    """PEP 503 normalisation: case-insensitive, `_` and `.` read as `-`."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _declared_dependencies(pyproject_text: str) -> set[str]:
    """Every distribution a pyproject declares, normalised.

    Reads the three shapes in use: PEP 621 lists (``[project] dependencies``,
    ``[project.optional-dependencies]``), Poetry tables
    (``[tool.poetry.dependencies]``, ``[tool.poetry.group.*.dependencies]``)
    and PEP 735 ``[dependency-groups]``. Under any key ending in
    ``dependencies`` (or ``dependency-groups``), a table contributes the keys
    whose values are a version string or a spec table, and a list contributes
    the leading name of each string. Nothing else in the file is read.

    Empty text declares nothing. Text that is not TOML raises
    ``tomllib.TOMLDecodeError`` (#3585), and the caller names the file; it
    used to read as None, reported as "could not be parsed" while the check
    went on.
    """
    if not pyproject_text:
        return set()
    data = tomllib.loads(pyproject_text)

    names: set[str] = set()

    def in_scope(path: tuple[str, ...]) -> bool:
        return any(
            part.endswith("dependencies") or part == "dependency-groups"
            for part in path
        )

    def walk(node: Any, path: tuple[str, ...]) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if in_scope(path) and isinstance(value, (str, dict)):
                    names.add(_normalise_distribution(key))
                    continue
                walk(value, path + (key,))
        elif isinstance(node, list):
            for item in node:
                if isinstance(item, str):
                    if in_scope(path):
                        match = _REQUIREMENT_NAME_RE.match(item)
                        if match:
                            names.add(_normalise_distribution(match.group(1)))
                else:
                    walk(item, path)

    walk(data, ())
    return names


def _pyproject_for_run(repo_root_str: str, base_branch: str) -> tuple[str, str]:
    """The target repo's pyproject as the run's base ships it (#2684, #2668),
    and where it came from, so the report names its source. Falls to the
    checkout when the run names no base or the base has none.

    A checkout with no pyproject.toml is an answer, ``("", <why>)``: the repo
    declares no plugins, and the report says so. #3585: a base that cannot be
    read, or a checkout pyproject that exists and cannot be read, raises
    ``CompletenessCannotCheck``. The first used to fall back to the checkout
    with a line on stdout, and the second read as "declares none".
    """
    if not repo_root_str:
        return "", "no repo root given"
    repo_root = Path(repo_root_str)
    if base_branch:
        try:
            ref = base_ref(repo_root, base_branch)
            text = read_from_base(repo_root, ref, "pyproject.toml")
        except (OSError, subprocess.SubprocessError) as exc:
            raise CompletenessCannotCheck(
                f"spec_test_fixtures_resolvable cannot read pyproject.toml on "
                f"the run's base {base_branch!r} in {repo_root}: "
                f"{type(exc).__name__}: {exc}"
            ) from exc
        if text:
            return text, f"read from {ref}"
    pyproject = repo_root / "pyproject.toml"
    if not pyproject.exists():
        return "", "the checkout has no pyproject.toml"
    try:
        return pyproject.read_text(encoding="utf-8"), "read from the checkout"
    except OSError as exc:
        raise CompletenessCannotCheck(
            f"spec_test_fixtures_resolvable cannot read {pyproject}: "
            f"{type(exc).__name__}: {exc}"
        ) from exc


def _spec_test_functions(spec: str) -> dict[str, Any]:
    """Section 10's executable test functions, by the testing workflow's own
    extractor -- a second parser here would be the #1698 class."""
    from assemblyzero.workflows.testing.nodes.load_lld import (
        extract_spec_test_functions,
    )

    return extract_spec_test_functions(spec)


def _test_function_spans(
    spec: str, functions: list[dict[str, str]]
) -> dict[str, tuple[int, int]]:
    """1-based line span of each extracted function in the draft.

    The extractor slices sources verbatim out of the draft, so each is found
    by text; the cursor advances so two identical bodies map to their own
    positions rather than both to the first.

    A source the draft does not hold means the extractor and the draft
    disagree, an internal fault, so it raises ``CompletenessCannotCheck``
    (#3585). It used to be skipped, and the complaint lost its line address.
    """
    spans: dict[str, tuple[int, int]] = {}
    cursor = 0
    for fn in functions:
        source = fn["source"]
        idx = spec.find(source, cursor)
        if idx < 0:
            idx = spec.find(source)
        if idx < 0:
            raise CompletenessCannotCheck(
                f"the Section 10 extractor returned `{fn['name']}`, whose "
                f"source is not in the draft, so no complaint can cite its "
                f"lines"
            )
        start = spec.count("\n", 0, idx) + 1
        spans[fn["name"]] = (start, start + source.count("\n"))
        cursor = idx + len(source)
    return spans


#: The Section 10 heading, matched as `extract_test_plan_section` matches it so
#: the two cannot disagree about where the section starts.
_SECTION_TEN_HEADING_RE = re.compile(
    r"^##\s*10\s*\.\s*(?:Test Mapping|Verification\s*(?:&|and)?\s*Testing|"
    r"Test\s*Plan|Testing)[^\n]*$",
    re.MULTILINE | re.IGNORECASE,
)

#: A fenced Python block, and a test definition inside one. Both are closed,
#: authored shapes over a document format, which is a parser question rather
#: than a judgement about content (standard 0028a).
_PY_FENCE_RE = re.compile(r"```(?:python|py)?\s*\n(.*?)```", re.DOTALL)
_TEST_DEF_RE = re.compile(r"^def\s+test_\w+\s*\(", re.MULTILINE)

#: A cross-reference to somewhere else in the document or the tree. What run 12
#: put in Section 10.1 instead of its tests. Deliberately NOT a bare "see":
#: an explicit address is the signal, and a loose one would describe half the
#: prose in every draft as a pointer.
_POINTER_RE = re.compile(r"\bSection\s+\d|\btests?/[\w./-]+\.py\b", re.IGNORECASE)

#: A markdown table row. Section 10 legitimately carries a scenario table
#: alongside its functions, so this is descriptive, never a finding on its own.
_TABLE_ROW_RE = re.compile(r"^\s*\|.*\|\s*$", re.MULTILINE)


def _section_ten_span(spec: str) -> tuple[int, int] | None:
    """1-based (first, last) line of Section 10, or None when it is absent.

    The span covers the heading through the line before the next H2, which is
    the region a complaint must cite: a demand to ADD has no existing line to
    name, and #2686 measured what happens when such a complaint addresses only
    its heading -- the insertion point stays locked and pinning refuses the very
    edit the complaint asked for, three times running.
    """
    match = _SECTION_TEN_HEADING_RE.search(spec)
    if match is None:
        return None
    first = spec.count("\n", 0, match.start()) + 1
    rest = spec[match.end():]
    next_h2 = re.search(r"^##\s", rest, re.MULTILINE)
    if next_h2 is None:
        return first, spec.count("\n") + 1
    return first, first + rest.count("\n", 0, next_h2.start())


def _what_section_ten_holds(section: str) -> str:
    """What is in Section 10 instead of test functions. A closed vocabulary.

    Every member is listed here and the list needs no "etc.", which is the test
    for whether a closed set is the right tool (standard 0028a, §28a).

    All of them that apply are reported rather than the first one, because the
    two real examples in the corpus each hold two of these at once and picking
    one describes the draft wrongly: run 12 of boostgauge #4 has a scenario
    table AND the pointer that replaced its functions, and the #331 run has a
    table with a file path in it. Naming only "a pointer" for the second would
    be a small lie in a message whose whole job is to say what it saw.
    """
    found: list[str] = []
    if _PY_FENCE_RE.findall(section):
        found.append("a fenced code block with no `def test_` in it")
    if _TABLE_ROW_RE.search(section):
        found.append("a table of scenarios")
    if _POINTER_RE.search(section):
        found.append("a pointer to test files or another section")
    if not found:
        return "prose only" if section.strip() else "nothing"
    if len(found) == 1:
        return f"{found[0]}, but no code block defining a test"
    return (
        f"{', '.join(found[:-1])} and {found[-1]}, but no code block defining "
        f"a test"
    )


def check_section_ten_carries_test_functions(spec: str) -> CompletenessCheck:
    """Section 10 must actually hold the executable test functions (#2741).

    #1870 established Section 10.1 as where they live and #2316 made the
    scaffolder emit them verbatim. Nothing checked they were there.

    Run 12 of boostgauge #4 (`run-issue4-192453`) put its test functions in
    Section 6 and left Section 10.1 as one sentence: "See
    `tests/unit/test_collector.py` ... in Section 6". Section 10 is where the
    checks look, so `check_spec_test_functions_have_assertions` (#2706) and
    `check_spec_test_fixtures_resolvable` (#2707) both reported NOT APPLICABLE,
    and the contract mechanism (#2709) never engaged because it engages on what
    those checks find. Three pieces of machinery, all landed within a day of
    that run, all silent -- and the log showed green lines.

    This is a `revise` check by construction and not by choice: a failing
    completeness check routes the draft back to the drafter, bounded by the
    review iteration cap, and adds no halt site. The ratchet forbids a new
    halting gate (#2720), and this one has no business halting anyway -- a
    drafter that filed its tests one section away has written the content and
    put it in the wrong drawer, which is the most revisable defect there is.

    **A spec with no Section 10 fails (#3585).** It used to pass as "check did
    not run", leaving the finding to `criteria_have_tests`, which does not ask
    where the tests are. A draft with no test section carries no suite for the
    implementation stage to read, and the drafter can add one.

    **The extractor's refusal is named (#3585).** When the implementation
    stage's extractor refuses the draft (a legacy Section 9 test heading, or a
    Section 10 heading only inside a fence), it finds no functions however many
    Section 10 holds. The complaint quotes the refusal; it used to swallow it
    and say the section held "nothing".
    """
    span = _section_ten_span(spec)
    if span is None:
        return CompletenessCheck(
            check_name="section_ten_carries_test_functions",
            passed=False,
            details=(
                "The draft has no Section 10 heading (## 10. Test Mapping), so "
                "it carries no test suite: the implementation stage reads its "
                "tests from Section 10 alone (#1870, #2316). Add Section 10; it "
                "MUST include a code block, a ```python fence holding one "
                "runnable test function per pass criterion."
            ),
        )

    functions = _spec_test_functions(spec)["functions"]
    if functions:
        return CompletenessCheck(
            check_name="section_ten_carries_test_functions",
            passed=True,
            details=(
                f"Section 10 carries {len(functions)} executable test "
                f"function(s); the scaffolder will emit them verbatim (#2316)."
            ),
        )

    from assemblyzero.workflows.testing.nodes.load_lld import (
        WorkflowParsingError,
        extract_test_plan_section,
    )

    first, last = span
    try:
        section = extract_test_plan_section(spec)
    except WorkflowParsingError as exc:
        return _failed_check(
            check_name="section_ten_carries_test_functions",
            details=(
                f"Section 10 (lines {first}-{last}) cannot be read by the "
                f"implementation stage, whose extractor refuses this draft: "
                f"{exc} That stage reads its suite from Section 10 alone "
                f"(#1870, #2316), so it finds no test function in this draft."
            ),
        )

    holds = _what_section_ten_holds(section)

    # Are the functions somewhere else in the draft? That decides whether this
    # asks for a MOVE or for new content -- and #2560/#2740 showed that a
    # complaint asking for new content must be recognisable as such, or pinning
    # refuses the edit it demanded. "Add the block inside that subsection" is
    # already in `_ADDITION_DEMAND_RE`; the move wording deliberately is not.
    found_elsewhere = sum(
        1 for fence in _PY_FENCE_RE.findall(spec)
        if _TEST_DEF_RE.search(fence)
    )

    if found_elsewhere:
        instruction = (
            f"The draft has {found_elsewhere} fenced block(s) elsewhere that "
            f"define test functions. Move them into Section 10, in a ```python "
            f"block, so the stage that runs them can read them."
        )
    else:
        instruction = (
            "No fenced block anywhere in the draft defines a test function. "
            "Add the block inside that subsection, in a ```python fence, with "
            "one runnable function per pass criterion."
        )

    return CompletenessCheck(
        check_name="section_ten_carries_test_functions",
        passed=False,
        details=(
            f"Section 10 (lines {first}-{last}) carries no executable test "
            f"function: it holds {holds}. The implementation stage reads its "
            f"suite from Section 10 alone (#1870, #2316), so a draft that files "
            f"the functions elsewhere leaves the checks that grade them with "
            f"nothing to read — which is how run-issue4-192453 passed two "
            f"gates that had never looked at anything. {instruction}"
        ),
    )


def check_spec_test_functions_have_assertions(
    spec: str,
    issue_number: int = 0,
    files_to_modify: list[dict] | None = None,
) -> CompletenessCheck:
    """Section 10's test functions must survive the scaffolder's validator (#2706).

    Builds the file exactly as `scaffold_tests.generate_spec_test_file_content`
    will and grades it with `validate_tests_mechanical.validate_test_structure`
    -- the implementation stage's own transcription and its own rule -- so
    this check and that stage cannot disagree. Not applicable when the spec
    ships no executable functions (the table-derived path).

    The complaint backticks nothing but function names: a backticked word is a
    pinning token that unlocks every line carrying it, and `pass` or `assert`
    as tokens would open half the draft.
    """
    suite = _spec_test_functions(spec)
    functions = suite["functions"]
    if not functions:
        return CompletenessCheck(
            check_name="spec_test_functions_have_assertions",
            passed=True,
            details=(
                "Section 10 carries no executable test functions — check not "
                "applicable (the scaffolder falls back to table-derived scenarios)."
            ),
        )

    from assemblyzero.workflows.testing.nodes.load_lld import (
        scenarios_from_spec_functions,
    )
    from assemblyzero.workflows.testing.nodes.scaffold_tests import (
        ScaffoldImportError,
        generate_spec_test_file_content,
    )
    from assemblyzero.workflows.testing.nodes.validate_tests_mechanical import (
        validate_test_structure,
    )

    try:
        content = generate_spec_test_file_content(
            suite, issue_number, files_to_modify or []
        )
    except ScaffoldImportError as exc:
        # #4148: the scaffolder will refuse this suite, so the gate fails it
        # now, while the drafter can still fix the spec.
        return CompletenessCheck(
            check_name="spec_test_functions_have_assertions",
            passed=False,
            details=f"Section 10 cannot be scaffolded: {exc}",
        )
    errors = validate_test_structure(content, scenarios_from_spec_functions(functions))
    if not errors:
        return CompletenessCheck(
            check_name="spec_test_functions_have_assertions",
            passed=True,
            details=(
                f"All {len(functions)} Section 10 test function(s) carry an "
                f"assertion; the scaffolder will emit them verbatim (#2316)."
            ),
        )

    spans = _test_function_spans(spec, functions)
    by_function: list[str] = []
    other: list[str] = []
    for error in errors:
        match = _VALIDATOR_FUNCTION_RE.match(error)
        if match and match.group(1) in spans:
            start, end = spans[match.group(1)]
            by_function.append(
                f"`{match.group(1)}` (lines {start}-{end}) {match.group(2)}"
            )
        else:
            other.append(error)

    parts: list[str] = []
    if by_function:
        # Every refused function is cited, never a truncated list: the span
        # is what pinning unlocks, and a function left off the list stays
        # locked against the very edit this complaint demands.
        listed = "; ".join(by_function)
        # No section number (#4552): pinning reads one as naming the whole
        # section, and the spans above already address each function.
        parts.append(
            f"{len(by_function)} of {len(functions)} spec test function(s) "
            f"would be refused by the implementation stage's scaffolder: {listed}. "
            "Replace each pass body with the setup and at least one assert "
            "statement (or a pytest.raises block) that checks the value its "
            "comment states — the scaffolder emits these functions verbatim "
            "(#2316) and the implementation stage refuses a suite that asserts "
            "nothing."
        )
    if other:
        parts.append("Also refused by that validator: " + "; ".join(other))
    return CompletenessCheck(
        check_name="spec_test_functions_have_assertions",
        passed=False,
        details=" ".join(parts),
    )


def _is_fixture_decorated(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for decorator in node.decorator_list:
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        if isinstance(target, ast.Name) and target.id == "fixture":
            return True
        if isinstance(target, ast.Attribute) and target.attr == "fixture":
            return True
    return False


def _parametrized_names(node: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """Names a ``@pytest.mark.parametrize`` decorator supplies as parameters."""
    names: set[str] = set()
    for decorator in node.decorator_list:
        if not (
            isinstance(decorator, ast.Call)
            and isinstance(decorator.func, ast.Attribute)
            and decorator.func.attr == "parametrize"
            and decorator.args
        ):
            continue
        first = decorator.args[0]
        if isinstance(first, ast.Constant) and isinstance(first.value, str):
            names.update(n.strip() for n in first.value.split(",") if n.strip())
        elif isinstance(first, (ast.List, ast.Tuple)):
            names.update(
                element.value
                for element in first.elts
                if isinstance(element, ast.Constant) and isinstance(element.value, str)
            )
    return names


def check_spec_test_fixtures_resolvable(
    spec: str, repo_root_str: str = "", base_branch: str = ""
) -> CompletenessCheck:
    """Every parameter of a Section 10 test function must name a fixture (#2707).

    Three routes satisfy it: a pytest builtin, a ``@pytest.fixture`` function
    in the same block, or a fixture from a plugin the target repo's pyproject
    declares (`_PLUGIN_FIXTURES`, read from the run's base branch). A name
    that takes none of them errors at setup one stage later, before any
    assertion runs.

    A block that does not parse fails the check, naming the SyntaxError and
    Section 10's lines (#3585). It used to pass as "not applicable", leaving
    the report to `python_fences_parse`, which does not judge an untagged
    fence; the implementation stage emits this block verbatim, so a syntax
    error in it is the draft's defect and the drafter can fix it.
    """
    suite = _spec_test_functions(spec)
    functions = suite["functions"]
    if not functions:
        return CompletenessCheck(
            check_name="spec_test_fixtures_resolvable",
            passed=True,
            details=(
                "Section 10 carries no executable test functions — check not "
                "applicable."
            ),
        )

    block = "\n\n".join([suite["imports"]] + [fn["source"] for fn in functions])
    try:
        tree = ast.parse(block)
    except SyntaxError as exc:
        first, last = _section_ten_span(spec) or (0, 0)
        return _failed_check(
            check_name="spec_test_fixtures_resolvable",
            details=(
                f"Section 10 (lines {first}-{last}) holds test functions that "
                f"do not parse, so their fixtures cannot be checked: "
                f"SyntaxError: {exc.msg} (line {exc.lineno} of the test block). "
                f"Fix the test code; the implementation stage emits it "
                f"verbatim (#2316)."
            ),
        )

    defined = {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and _is_fixture_decorated(node)
    }
    pyproject_text, pyproject_source = _pyproject_for_run(repo_root_str, base_branch)
    try:
        declared = _declared_dependencies(pyproject_text)
    except tomllib.TOMLDecodeError as exc:
        raise CompletenessCannotCheck(
            f"spec_test_fixtures_resolvable cannot read the plugins "
            f"{repo_root_str or 'the target repo'} declares: its pyproject.toml "
            f"({pyproject_source}) is not valid TOML: {exc}"
        ) from exc
    from_declared_plugins: set[str] = set()
    from_undeclared_plugins: dict[str, str] = {}
    for distribution, fixtures in _PLUGIN_FIXTURES.items():
        if distribution in declared:
            from_declared_plugins |= fixtures
        else:
            for fixture in fixtures:
                from_undeclared_plugins[fixture] = distribution

    spans = _test_function_spans(spec, functions)
    failures: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if not node.name.startswith("test_"):
            continue
        supplied = _parametrized_names(node)
        for arg in node.args.posonlyargs + node.args.args + node.args.kwonlyargs:
            param = arg.arg
            if (
                param in _NON_RECEIVER_PARAMS
                or param in _PYTEST_BUILTIN_FIXTURES
                or param in defined
                or param in from_declared_plugins
                or param in supplied
            ):
                continue
            start, end = spans.get(node.name, (0, 0))
            where = f" (lines {start}-{end})" if start else ""
            if param in from_undeclared_plugins:
                why = (
                    f" — provided by {from_undeclared_plugins[param]}, which the "
                    "repo's pyproject does not declare"
                )
            else:
                # No section number here or below (#4552): pinning reads one
                # as naming the whole section, and the spans address each
                # function.
                why = (
                    " — not a pytest builtin, not decorated as a fixture in "
                    "the spec's test block, and no declared plugin provides it"
                )
            failures.append(f"`{node.name}`{where} takes `{param}`{why}")

    if not failures:
        return CompletenessCheck(
            check_name="spec_test_fixtures_resolvable",
            passed=True,
            details=(
                f"Every parameter of the {len(functions)} Section 10 test "
                "function(s) resolves to a fixture."
            ),
        )

    # Every failure is cited, never a truncated list -- the span unlocks the
    # function, and an uncited one stays locked against its own repair.
    listed = "; ".join(failures)
    declared_plugins = sorted(d for d in _PLUGIN_FIXTURES if d in declared)
    declared_note = (
        f" (declared: {', '.join(declared_plugins)}; {pyproject_source})"
        if declared_plugins
        else f" (the repo declares none; {pyproject_source})"
    )
    return CompletenessCheck(
        check_name="spec_test_fixtures_resolvable",
        passed=False,
        details=(
            f"{len(failures)} test-function parameter(s) name no fixture and "
            f"would error at setup in the implementation stage: {listed}. A "
            "parameter must be a pytest builtin fixture (monkeypatch, tmp_path, "
            "capsys, ...), a function decorated with pytest.fixture inside the "
            "spec's test block, or a fixture from a plugin the repo's pyproject "
            f"declares{declared_note}. Drop the parameter, define the fixture "
            "in that block, or use monkeypatch or unittest.mock instead."
        ),
    )


class _SpecTestsNotEmittable(Exception):
    """Section 10 cannot become a test file, so nothing can be proved of it."""


def _emitted_spec_tests(
    suite: dict[str, Any], issue_number: int, files_to_modify: list[dict] | None,
) -> tuple[str, ast.Module]:
    """The test file the scaffolder will write, as text and as a tree (#4514)."""
    from assemblyzero.workflows.testing.nodes.scaffold_tests import (
        ScaffoldImportError,
        generate_spec_test_file_content,
    )

    try:
        content = generate_spec_test_file_content(suite, issue_number, files_to_modify or [])
        return content, ast.parse(content)
    except (ScaffoldImportError, SyntaxError) as exc:
        raise _SpecTestsNotEmittable(f"Section 10 cannot be scaffolded: {exc}") from exc


def _named_finding(line: str, tree: ast.Module) -> str:
    """A ruff line, naming the test function it falls in (#4514).

    The drafter may change only what a complaint names, so a line number alone
    would leave it unable to act.
    """
    _path, number, _column, rest = line.split(":", 3)
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
            node.lineno <= int(number) <= (node.end_lineno or node.lineno)
        ):
            return f"`{node.name}`:{rest}"
    return f"the file's imports or fixtures, line {number}:{rest}"


def _target_configures_ruff(repo_root: Path) -> bool:
    """Whether the target has a ruff configuration of its own (#4514)."""
    if (repo_root / "ruff.toml").is_file() or (repo_root / ".ruff.toml").is_file():
        return True
    pyproject = repo_root / "pyproject.toml"
    if not pyproject.is_file():
        return False
    try:
        return "ruff" in tomllib.loads(pyproject.read_text(encoding="utf-8")).get("tool", {})
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise CompletenessCannotCheck(
            f"spec_tests_pass_target_lint cannot read {pyproject}: "
            f"{type(exc).__name__}: {exc}"
        ) from exc


def check_spec_tests_pass_target_lint(
    spec: str,
    issue_number: int = 0,
    files_to_modify: list[dict] | None = None,
    repo_root_str: str = "",
) -> CompletenessCheck:
    """The emitted test file passes the target's own ruff configuration (#4514).

    Builds the file as the scaffolder will and hands it to ruff on stdin, under
    the path it will have, so the target's per-file ignores apply and nothing
    is written. A target with no ruff configuration has no such rule to break.
    """
    name = "spec_tests_pass_target_lint"
    suite = _spec_test_functions(spec)
    if not suite["functions"]:
        return CompletenessCheck(
            check_name="spec_tests_pass_target_lint", passed=True,
            details="Section 10 carries no executable test functions — check not applicable.",
        )
    if not repo_root_str:
        raise CompletenessCannotCheck(
            f"{name} was given no repo root, so the target's lint configuration "
            f"cannot be read"
        )
    repo_root = Path(repo_root_str)
    if not _target_configures_ruff(repo_root):
        return CompletenessCheck(
            check_name="spec_tests_pass_target_lint", passed=True,
            details="The target has no ruff configuration — check not applicable.",
        )
    try:
        content, tree = _emitted_spec_tests(suite, issue_number, files_to_modify)
    except _SpecTestsNotEmittable as exc:
        return _failed_check(check_name="spec_tests_pass_target_lint", details=str(exc))
    ruff = shutil.which("ruff")
    if ruff is None:
        raise CompletenessCannotCheck(
            f"{name}: the target configures ruff and no ruff is on PATH"
        )
    result = subprocess.run(
        [
            ruff, "check", "--output-format", "concise",
            "--stdin-filename", f"tests/test_issue_{issue_number}.py", "-",
        ],
        input=content, capture_output=True, text=True,
        encoding="utf-8", errors="replace", cwd=repo_root, check=False,
    )
    if result.returncode == 0:
        return CompletenessCheck(
            check_name="spec_tests_pass_target_lint", passed=True,
            details="The emitted test file passes the target's ruff configuration.",
        )
    if result.returncode != 1:
        raise CompletenessCannotCheck(
            f"{name}: ruff exited {result.returncode}: "
            f"{(result.stderr or result.stdout).strip()[:300]}"
        )
    findings = [
        _named_finding(line, tree) for line in result.stdout.splitlines()
        if line.startswith(f"tests/test_issue_{issue_number}.py:")
    ]
    return CompletenessCheck(
        check_name="spec_tests_pass_target_lint", passed=False,
        details=(
            f"The test file Section 10 emits fails the target's ruff "
            f"configuration, and the implementer may not change that file. "
            f"Repair Section 10's test functions: {'; '.join(findings[:20])}"
        ),
    )


#: Package managers that need a project's `package.json` beside them (#4514).
_JS_TOOLS = frozenset({"npm", "npx", "pnpm", "yarn"})
_SUBPROCESS_STARTERS = frozenset({"Popen", "call", "check_call", "check_output", "run"})


def _subprocess_command(call: ast.Call) -> list[ast.expr] | None:
    """The list a `subprocess` call is given as its command, or None."""
    func = call.func
    if not (
        isinstance(func, ast.Attribute)
        and func.attr in _SUBPROCESS_STARTERS
        and isinstance(func.value, ast.Name)
        and func.value.id == "subprocess"
    ):
        return None
    command = call.args[0] if call.args else None
    if isinstance(command, ast.List) and command.elts:
        return command.elts
    return None


def _js_tool_started_without_cwd(call: ast.Call) -> str | None:
    """The tool a `subprocess` call starts with no `cwd`, or None.

    The tool is a literal, or a variable named for it, the usual result of
    `npx = shutil.which("npx")`.
    """
    command = _subprocess_command(call)
    if command is None:
        return None
    if any(keyword.arg == "cwd" or keyword.arg is None for keyword in call.keywords):
        return None
    first = command[0]
    if isinstance(first, ast.Constant) and first.value in _JS_TOOLS:
        return str(first.value)
    if isinstance(first, ast.Name) and first.id in _JS_TOOLS:
        return first.id
    return None


#: The flags that filter Vitest and Jest by test name, a regular expression.
_TEST_NAME_FLAGS = frozenset({"--testNamePattern", "-t"})
#: A bare group with no alternation: `(row 080)` matches `row 080`, so it can
#: never match a title that holds the parentheses.
_BARE_GROUP_RE = re.compile(r"(?<!\\)\([^|)]*(?<!\\)\)")


def _name_filter_that_matches_nothing(call: ast.Call) -> str | None:
    """The test-name filter a call passes with a bare group, or None."""
    command = _subprocess_command(call)
    if command is None:
        return None
    words = [
        part.value if isinstance(part, ast.Constant) and isinstance(part.value, str) else ""
        for part in command
    ]
    for flag, pattern in itertools.pairwise(words):
        if flag in _TEST_NAME_FLAGS and _BARE_GROUP_RE.search(pattern):
            return pattern
    return None


def check_spec_tests_name_filters_can_match(
    spec: str, issue_number: int = 0, files_to_modify: list[dict] | None = None,
) -> CompletenessCheck:
    """A spec test's Vitest filter can match the test it names (#4514).

    The filter is a regular expression and a title's parentheses are literal,
    so `-t "REQ-5 (row 080)"` matches nothing. Vitest then skips every test
    and exits 0, and the spec test passes having run none: eight of a real
    spec's twelve tests could not fail.
    """
    suite = _spec_test_functions(spec)
    if not suite["functions"]:
        return CompletenessCheck(
            check_name="spec_tests_name_filters_can_match", passed=True,
            details="Section 10 carries no executable test functions — check not applicable.",
        )
    try:
        _content, tree = _emitted_spec_tests(suite, issue_number, files_to_modify)
    except _SpecTestsNotEmittable as exc:
        return _failed_check(check_name="spec_tests_name_filters_can_match", details=str(exc))
    found = [
        f"`{function.name}` filters on {pattern}"
        for function in tree.body
        if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef))
        for call in ast.walk(function)
        if isinstance(call, ast.Call)
        for pattern in [_name_filter_that_matches_nothing(call)]
        if pattern
    ]
    if not found:
        return CompletenessCheck(
            check_name="spec_tests_name_filters_can_match", passed=True,
            details="No spec test filters by a name that cannot match.",
        )
    return CompletenessCheck(
        check_name="spec_tests_name_filters_can_match", passed=False,
        details=(
            f"{'; '.join(found)}. The filter is a regular expression, so "
            f"parentheses in a test title must be escaped, or every test is "
            f"skipped and the run exits 0 having proved nothing."
        ),
    )


def check_spec_tests_start_js_tools_in_their_project(
    spec: str,
    issue_number: int = 0,
    files_to_modify: list[dict] | None = None,
    repo_root_str: str = "",
) -> CompletenessCheck:
    """A JavaScript tool a spec test starts runs where its project is (#4514).

    pytest runs from the repository root. A target whose `package.json` is in
    a subdirectory has no project there, so `npx tsc` with no `cwd` fails on
    every run, whatever the code does.
    """
    name = "spec_tests_start_js_tools_in_their_project"
    suite = _spec_test_functions(spec)
    if not suite["functions"]:
        return CompletenessCheck(
            check_name="spec_tests_start_js_tools_in_their_project", passed=True,
            details="Section 10 carries no executable test functions — check not applicable.",
        )
    if not repo_root_str:
        raise CompletenessCannotCheck(
            f"{name} was given no repo root, so where the target's project "
            f"lives cannot be read"
        )
    if (Path(repo_root_str) / "package.json").is_file():
        return CompletenessCheck(
            check_name="spec_tests_start_js_tools_in_their_project", passed=True,
            details="The target's JavaScript project is at the repository root.",
        )
    try:
        _content, tree = _emitted_spec_tests(suite, issue_number, files_to_modify)
    except _SpecTestsNotEmittable as exc:
        return _failed_check(
            check_name="spec_tests_start_js_tools_in_their_project", details=str(exc),
        )
    found = [
        f"`{function.name}` runs {tool}"
        for function in tree.body
        if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef))
        for call in ast.walk(function)
        if isinstance(call, ast.Call)
        for tool in [_js_tool_started_without_cwd(call)]
        if tool
    ]
    if not found:
        return CompletenessCheck(
            check_name="spec_tests_start_js_tools_in_their_project", passed=True,
            details="No spec test starts a JavaScript tool without naming its directory.",
        )
    return CompletenessCheck(
        check_name="spec_tests_start_js_tools_in_their_project", passed=False,
        details=(
            f"{'; '.join(found)} from the repository root, which has no "
            f"package.json. Pass cwd with the directory that holds the "
            f"target's JavaScript project."
        ),
    )


def check_spec_typescript_tests_read_real_members(
    spec: str,
    files_to_modify: list[dict] | None = None,
    repo_root_str: str = "",
) -> CompletenessCheck:
    """A TypeScript test body reads only members its types have (#4519).

    Each Section 10 TypeScript body that names its file is compiled with the
    target's own TypeScript under its own configuration. A property the
    compiler says a type lacks fails the check when the type is declared in
    the target, and the plan changes none of the files that declare it. A type
    the plan adds or modifies is left alone, and so is a type declared nowhere
    in the target, such as a library's.

    Not applicable, and said so, when no body names its file, the file has no
    TypeScript project, or the target has not installed its compiler. A
    compiler that cannot run, or output that cannot be read, cannot be told
    from a pass, so it raises ``CompletenessCannotCheck``.
    """
    name = "spec_typescript_tests_read_real_members"
    bodies = typescript_bodies.spec_typescript_bodies(spec)
    if not bodies:
        return CompletenessCheck(
            check_name="spec_typescript_tests_read_real_members", passed=True,
            details=(
                "Section 10 carries no TypeScript test body that names its file "
                "— check not applicable."
            ),
        )
    if not repo_root_str:
        raise CompletenessCannotCheck(
            f"{name} was given no repo root, so the target's types cannot be read"
        )
    repo_root = Path(repo_root_str)
    planned = {
        str(f.get("path", "")).replace("\\", "/") for f in (files_to_modify or [])
    }
    by_project: dict[Path, list] = {}
    unchecked: list[str] = []
    for body in bodies:
        project = typescript_bodies.project_of(repo_root, body.path)
        compiler = (
            typescript_bodies.typescript_compiler(project, repo_root) if project else None
        )
        if project is None:
            unchecked.append(f"{body.path} (no tsconfig.json above it)")
        elif compiler is None:
            unchecked.append(f"{body.path} (TypeScript is not installed for {project})")
        else:
            by_project.setdefault(project, []).append(body)
    if not by_project:
        return CompletenessCheck(
            check_name="spec_typescript_tests_read_real_members", passed=True,
            details=(
                f"Nothing could compile the TypeScript bodies: {'; '.join(unchecked)} "
                f"— check not applicable."
            ),
        )
    findings: list[str] = []
    try:
        for project, project_bodies in by_project.items():
            compiler = typescript_bodies.typescript_compiler(project, repo_root)
            for missing in typescript_bodies.missing_members(
                repo_root, project, compiler, project_bodies,
            ):
                if not typescript_bodies.is_bare_type_name(missing.type_name):
                    continue
                declared = typescript_bodies.declared_in(repo_root, missing.type_name)
                if not declared or planned & set(declared):
                    continue
                findings.append(
                    f"`{missing.test}` in {missing.path} reads "
                    f"`{missing.member}` of `{missing.type_name}`, which "
                    f"{', '.join(declared)} declares without it, and the plan does "
                    f"not change that file"
                )
    except typescript_bodies.TypeScriptCheckError as exc:
        raise CompletenessCannotCheck(f"{name}: {exc}") from exc
    if not findings:
        checked = sum(len(b) for b in by_project.values())
        return CompletenessCheck(
            check_name="spec_typescript_tests_read_real_members", passed=True,
            details=(
                f"{checked} TypeScript test body(ies) read only members their "
                f"unchanged types have."
                + (f" Not compiled: {'; '.join(unchecked)}." if unchecked else "")
            ),
        )
    return CompletenessCheck(
        check_name="spec_typescript_tests_read_real_members", passed=False,
        details=(
            f"{'; '.join(findings)}. Read a member the type has, or add the "
            f"type's file to the plan with the change that gives it one."
        ),
    )


def check_spec_test_fixtures_match_target_schema(
    spec: str,
    repo_root_str: str = "",
    base_branch: str = "",
) -> CompletenessCheck:
    """Every module-level Python fixture passed to a target validator or
    ``jsonschema.validate`` satisfies the target's schema on the base branch
    (#4691).

    Calls each fixture in isolation with no target code imported, reports every
    validation error at once (naming the fixture, the schema file, and all
    errors), and explicitly reports any fixture that cannot be called in
    isolation as unchecked rather than passing it silently.
    """
    name = "spec_test_fixtures_match_target_schema"
    suite = _spec_test_functions(spec)
    if not suite["functions"]:
        return CompletenessCheck(
            check_name="spec_test_fixtures_match_target_schema",
            passed=True,
            details="Section 10 carries no executable test functions — check not applicable.",
        )
    if not repo_root_str:
        raise CompletenessCannotCheck(
            f"{name} was given no repo root, so the target's schemas cannot be read"
        )
    try:
        report = fixture_schemas.validate_spec_fixtures_against_schemas(
            suite, Path(repo_root_str), base_branch=base_branch,
        )
    except fixture_schemas.SpecFixtureSyntaxError as exc:
        return _failed_check(
            check_name="spec_test_fixtures_match_target_schema",
            details=str(exc),
        )
    except fixture_schemas.FixtureSchemaCheckError as exc:
        raise CompletenessCannotCheck(f"{name}: {exc}") from exc

    unchecked_text = "; ".join(
        f"`{item.fixture_name}` ({item.reason})" for item in report.unchecked
    )
    if report.failures:
        failure_parts = [
            (
                f"`{f.fixture_name}` fails schema {f.schema_path} "
                f"({len(f.errors)} error(s)): {'; '.join(f.errors)}"
            )
            for f in report.failures
        ]
        details = (
            f"{'; '.join(failure_parts)}. Update each named fixture in "
            f"Section 10 so it satisfies the target's schema before approval."
        )
        if unchecked_text:
            details += f" Unchecked fixture(s): {unchecked_text}."
        return CompletenessCheck(
            check_name="spec_test_fixtures_match_target_schema",
            passed=False,
            details=details,
        )

    if report.validated_count == 0 and not report.unchecked:
        return CompletenessCheck(
            check_name="spec_test_fixtures_match_target_schema",
            passed=True,
            details=(
                "Section 10 passes no Python fixture to a target schema "
                "validator — check not applicable."
            ),
        )

    if report.validated_count == 0:
        return CompletenessCheck(
            check_name="spec_test_fixtures_match_target_schema",
            passed=True,
            details=(
                f"No fixture could be validated in isolation; unchecked "
                f"fixture(s): {unchecked_text}."
            ),
        )

    details = (
        f"All {report.validated_count} spec fixture check(s) satisfy the "
        f"target's schema(s)."
    )
    if unchecked_text:
        details += f" Unchecked fixture(s): {unchecked_text}."
    return CompletenessCheck(
        check_name="spec_test_fixtures_match_target_schema",
        passed=True,
        details=details,
    )


#: An explicit traceability citation: ``# manifest: S1.1``, ``# manifest:
#: REQ-3``, ``# manifest: row 010``. The trailing text is captured whole so an
#: unrecognised citation can be QUOTED BACK (#2633) rather than reported as
#: absent.
_CITATION_RE = re.compile(r"#\s*manifest:\s*(.+)")


def _citation_namespaces(lld_content: str) -> tuple[set[str], set[str]]:
    """(requirement ids, LLD test-scenario ids) a citation may name (#2633).

    Both come from readers this module already depends on -- a second parser
    of either would be the #1698 class -- and both are checked against the
    upstream LLD rather than accepted on faith.
    """
    if not lld_content:
        return (set(), set())

    from assemblyzero.core.validation.test_plan_validator import (
        extract_requirements,
    )
    from assemblyzero.workflows.implementation_spec.criteria_coverage import (
        lld_criteria,
    )

    reqs = {r["id"] for r in extract_requirements(lld_content) if r.get("id")}
    scenarios = {c.row_id for c in lld_criteria(lld_content) if c.row_id}
    return (reqs, scenarios)


def _classify_citation(
    cited: str, row_ids: set[str], reqs: set[str], scenarios: set[str]
) -> str | None:
    """Which namespace ``cited`` belongs to, or None when it belongs to none."""
    text = cited.strip().rstrip(".,;")
    # `row 010` and a bare `010` are the same citation.
    bare = re.sub(r"^row\s+", "", text, flags=re.IGNORECASE).strip()
    for candidate in (text, bare):
        if candidate in row_ids:
            return "manifest"
        if candidate in reqs:
            return "requirement"
        if candidate in scenarios:
            return "scenario"
    return None


def check_manifest_traceability(
    spec: str, manifest_rows: list[dict], lld_content: str = ""
) -> CompletenessCheck:
    """Every manifest row in a test; every test traced to a real identifier.

    Rows-to-tests bookkeeping as a mechanical diff — the two minutes of
    per-round LLM traceability adjudication this check retires.

    ## Two domains, because the document has two (#2633)

    The manifest compiles the injected criteria table only: visual assertions
    with sample points and expected literals. A spec's test suite rightly
    covers more — base generation, a size floor, cache persistence, constant
    isolation, artifact emission — and no manifest row can ever exist for
    "cache persistence", which has no sample point and never will. Demanding a
    manifest citation from those tests demanded the impossible, and on
    boostgauge's `run-issue331-182658` it cost three revisions and a cap.

    The drafter's response was not sloppiness. It cited LLD **test-scenario**
    ids -- `row 010`, `row 020`, `row 030`, `row 100`, `row 110`, every one a
    real row of LLD-331's Test Scenarios table and exactly the five non-visual
    scenarios -- plus a valid `REQ-N` on every test. It partitioned the LLD's
    eleven scenarios perfectly: a manifest row where one existed, a scenario
    id where none could. The check knew one namespace of three and reported
    the other two as nothing, so the halt read *"test(s) citing no manifest
    row"* about five tests that visibly cited two identifiers each.

    Three namespaces are therefore legal, and all three are checkable against
    artifacts already in hand: manifest row ids, the LLD's requirement ids,
    the LLD's test-scenario ids.

    ## Which way each direction fails

    * **Row to test is unchanged** -- every manifest row must be cited, and a
      row cited by more than one test still fails. That half catches real gaps
      and nothing here loosens it.
    * **Test to identifier** passes on at least ONE valid citation. An
      unrecognised extra is REPORTED, never fatal on its own: failing a test
      that has traced itself correctly because it also carries a redundant
      annotation is the false-alarm disease #2540 removed.
    * A test whose citations are **all** unrecognised fails, with each invalid
      citation quoted and the namespaces enumerated, so the complaint names
      something the draft actually contains (#2555).

    The fences are read by ``_scan_fences``, the same pass the symbol check
    makes. A fence tagged Python that does not parse fails this check too,
    naming its lines and the parse error (#3585): its tests went unjudged, so
    the diff cannot balance. It used to be counted and passed over. An
    untagged or diff fence that does not parse claimed no Python; it is
    counted in the details and does not fail the check (#2526, #1870).
    """
    if not manifest_rows:
        return CompletenessCheck(
            check_name="manifest_traceability",
            passed=True,
            details=(
                "No assertion manifest for this run — traceability not "
                "applicable."
            ),
        )

    row_ids = [r.get("row_id", "") for r in manifest_rows if r.get("row_id")]
    id_patterns = {
        rid: re.compile(rf"(?<![\w.]){re.escape(rid)}(?![\w.])")
        for rid in row_ids
    }

    scan = _scan_fences(spec)
    tests: list[tuple[str, str]] = []  # (test name, source segment)
    for block, tree in scan.parsed:
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
                node.name.startswith("test_")
            ):
                segment = ast.get_source_segment(block, node) or ""
                tests.append((node.name, segment))

    unparsed = scan.undeclared_unparsed
    abstain_note = (
        f" ({unparsed} unparseable untagged fence(s) not judged — they "
        f"claimed no Python)"
        if unparsed else ""
    )
    unjudged = (
        f"{len(scan.failures)} python fence(s) do not parse, so the tests in "
        f"them were not judged: "
        + "; ".join(
            f"lines {f.start_line}-{f.end_line} ({f.error})"
            for f in scan.failures[:5]
        )
        + (f" (and {len(scan.failures) - 5} more)" if len(scan.failures) > 5 else "")
        if scan.failures else ""
    )

    if not tests:
        # No parseable test functions at all: with a binding manifest this is
        # a real gap, not an abstention — every row is untested.
        #
        # #2593: NAME the rows. This branch reported a COUNT while holding the
        # ids, and a count addresses nothing: `_ROW_ID_RE` (`\b[A-Z]\d{0,3}
        # [a-z]?\.\d+\b`) reads `N4.1` exactly, so the one vocabulary pinning
        # has for this artifact was being withheld by the only check that has
        # the artifact. The `problems` branch below already lists them under
        # `manifest rows are ...`; this branch was the odd one out. Truncated
        # at twelve to match it.
        listed = ", ".join(row_ids[:12]) if row_ids else "none"
        more = f" (and {len(row_ids) - 12} more)" if len(row_ids) > 12 else ""
        return CompletenessCheck(
            check_name="manifest_traceability",
            passed=False,
            details=(
                f"The assertion manifest binds {len(row_ids)} row(s) but the "
                f"spec contains no parseable test functions citing them. "
                f"Manifest rows are {listed}{more}. Section 10 owes each a "
                f"test."
                + (f" {unjudged}." if unjudged else "")
                + abstain_note
            ),
        )

    reqs, scenarios = _citation_namespaces(lld_content)
    row_id_set = set(row_ids)

    cited_by: dict[str, list[str]] = {rid: [] for rid in row_ids}
    uncited_tests: list[str] = []
    #: (test name, the citations it made that match no namespace)
    invalid_only: list[tuple[str, list[str]]] = []
    unrecognised_extras: list[str] = []

    for name, segment in tests:
        hits = [rid for rid, pat in id_patterns.items() if pat.search(segment)]
        for rid in hits:
            cited_by[rid].append(name)

        # #2633: an explicit citation may name any of the three namespaces.
        cited = [c.strip() for c in _CITATION_RE.findall(segment)]
        good: list[str] = []
        bad: list[str] = []
        for citation in cited:
            if _classify_citation(citation, row_id_set, reqs, scenarios):
                good.append(citation)
            else:
                bad.append(citation)

        if hits or good:
            # Traced. An unrecognised extra is visible but not fatal.
            unrecognised_extras.extend(f"{name}: `{b}`" for b in bad)
        elif bad:
            invalid_only.append((name, bad))
        else:
            uncited_tests.append(name)

    problems: list[str] = []
    missing = [rid for rid in row_ids if not cited_by[rid]]
    if missing:
        problems.append(
            f"manifest row(s) cited by NO test: {', '.join(missing[:8])}"
            + (f" (and {len(missing) - 8} more)" if len(missing) > 8 else "")
        )
    duplicated = {
        rid: names for rid, names in cited_by.items() if len(names) > 1
    }
    if duplicated:
        listed = "; ".join(
            f"{rid} in {', '.join(names)}"
            for rid, names in list(duplicated.items())[:4]
        )
        problems.append(f"manifest row(s) cited by MORE than one test: {listed}")
    if uncited_tests:
        problems.append(
            f"test(s) tracing to nothing: "
            f"{', '.join(uncited_tests[:8])}"
            + (
                f" (and {len(uncited_tests) - 8} more)"
                if len(uncited_tests) > 8 else ""
            )
        )
    if invalid_only:
        # #2633: quote the citation back. Reporting "cites nothing" at a test
        # that visibly cites something is the complaint that cost three
        # revisions -- the drafter cannot act on a demand that contradicts the
        # draft in front of it.
        listed = "; ".join(
            f"{name} cites {', '.join(repr(b) for b in bad)}"
            for name, bad in invalid_only[:4]
        )
        problems.append(
            f"test(s) whose every citation matches no known identifier: "
            f"{listed}"
            + (f" (and {len(invalid_only) - 4} more)"
               if len(invalid_only) > 4 else "")
        )
    if unjudged:
        problems.append(unjudged)

    if problems:
        namespaces = [f"manifest rows are {', '.join(row_ids[:12])}"]
        if reqs:
            namespaces.append(
                f"LLD requirements are {', '.join(sorted(reqs)[:12])}"
            )
        if scenarios:
            namespaces.append(
                f"LLD test-scenario ids are {', '.join(sorted(scenarios)[:12])}"
            )
        return CompletenessCheck(
            check_name="manifest_traceability",
            passed=False,
            details=(
                "Manifest traceability is a mechanical diff (#2533) and it "
                "does not balance: " + " | ".join(problems)
                + ". Cite with a `# manifest: <id>` comment; valid ids: "
                + "; ".join(namespaces) + "."
                + abstain_note
            ),
        )

    return CompletenessCheck(
        check_name="manifest_traceability",
        passed=True,
        details=(
            f"All {len(row_ids)} manifest row(s) are each cited by exactly "
            f"one of {len(tests)} test(s), and every test traces to a "
            f"manifest row, an LLD requirement, or an LLD test-scenario id."
            + (
                f" Unrecognised extra citation(s), not fatal: "
                f"{'; '.join(unrecognised_extras[:6])}."
                if unrecognised_extras else ""
            )
            + abstain_note
        ),
    )


# =============================================================================
# Fence analysis — how the symbol checker reads Python (#1956)
# =============================================================================
#
# #1948 (receivers) -> #1950 (callbacks and docstrings) -> #1952 (self-attribute
# handles, import-less stdlib) -> #1954 (diff markers): four false-positive
# families in a single night, each patch correct and each followed by another,
# because the collectors modelled Python with line-anchored regexes. A regex
# cannot tell a call from a comment, a string, or a diff marker, and cannot
# resolve what a name is bound to — so every new snippet shape was a new
# family. `ast` answers all four questions by construction: string and comment
# content carries no nodes at all, which is why docstring stripping stops being
# a special case here.
#
# A fence that will not parse used to fall back to regex collectors. #2392
# retired that: standard 0028 is absolute that "regex is not a safety fallback",
# and §4 that no function "returns ... a silent downgrade because it could not
# read its input". The fallback did not provide resilience, it provided silence —
# it fed the symbol check a confident, wrong call list and converted "this spec
# contains code that does not parse", a first-class defect in an implementation
# spec, into a footnote.
#
# What replaces it is the fence's own LANGUAGE TAG, which is a declaration:
#
#   python/py/python3  the fence CLAIMS to be Python. It must parse. A parse
#                      failure is a named completeness failure carrying the
#                      fence's line span and the parse error.
#   text/json/bash/... the fence declares it is something else. Skipped by tag,
#                      never parsed, never a failure.
#   diff, untagged     undeclared. Parsed opportunistically for facts; a parse
#                      failure is counted and reported, never a hard failure,
#                      because nothing claimed it was Python.
#
# The tag filter is load-bearing and must come FIRST. The rejected boostgauge #1
# draft carries three correctly-authored ```text fences (lines 75-77, 134-136,
# 347-359) holding bodyless class declarations. They are not malformed Python;
# they were never Python. Killing the fallback without filtering on the tag
# would convert an otherwise clean draft into a hard failure — replacing a
# silent wrong answer with a loud one.

_CODE_FENCE_RE = re.compile(r"```([\w]*)\s*\n(.*?)```", re.DOTALL)

#: Tags whose fence CLAIMS to be Python. Parse failure here is a named failure.
_PYTHON_FENCE_TAGS: frozenset[str] = frozenset({"python", "py", "python3"})

#: Tags that declare a fence is Python-adjacent but not a Python claim. A diff
#: fence normalizes into parseable Python often enough to be worth reading
#: (#1954), and legitimately does not when it diffs a non-Python file.
_UNDECLARED_FENCE_TAGS: frozenset[str] = frozenset({"", "diff"})

# Diff decoration has to come off before a fence can parse: the spec template
# REQUIRES before/after snippets (#1954). Drop the ---/+++ file headers, DELETE
# a single leading +/- (deleting rather than blanking keeps the snippet's own
# indentation intact), then dedent so the body sits at column zero.
_DIFF_HEADER_RE = re.compile(r"(?m)^(?:\+\+\+|---).*$")
_DIFF_MARKER_RE = re.compile(r"(?m)^[+-](?![+-])")

# A spec snippet legitimately omits its import header (#1952), so stdlib module
# names are exempt receivers whether or not any fence shows the import.
_STDLIB_MODULE_NAMES: frozenset[str] = frozenset(sys.stdlib_module_names)

# ---- framework-injected parameters: a fourth wrong universe (#2391) ---------
#
# #1948 named three universes the target repo's symbol table has no authority
# over — imports, stdlib, spec-defined names. This is the fourth: a parameter
# the FRAMEWORK supplies, whose type the target repo does not own and never
# will.
#
# The founding case is pytest's own plugin API. boostgauge ruling #271 mandates
# registering custom flags via `pytest_addoption`, and the spec reviewer duly
# demanded it; the symbol check then rejected `parser.addoption(` because
# `parser` — injected by pytest, of type `_pytest.config.argparsing.Parser` —
# resolves to nothing in the target repo's 21 gathered symbols. One gate
# demanded the line and the other forbade it, so no draft could satisfy both
# and the stage died at the iteration cap three times over.
#
# The exemption is deliberately narrow. It does NOT say "parameters are
# unresolvable", which is true but useless: every true positive this check has
# ever caught arrives as a bare parameter receiver — #1527's founding
# `state.model_dump()`, and `win.model_dump()` in #1952's regression set.
# Exempting all of them would widen the check into uselessness. What is exempt
# is the parameter of a function whose NAME declares the framework owns the
# call: pluggy's `pytest_*` hook convention, and pytest's builtin fixture names
# wherever they appear as parameters.
_PYTEST_HOOK_PREFIX = "pytest_"

#: Fixtures pytest injects by parameter name. A test taking `tmp_path` is
#: handed a `pathlib.Path` by pytest; the target repo has no say in its API.
_PYTEST_BUILTIN_FIXTURES: frozenset[str] = frozenset({
    "request", "monkeypatch", "pytestconfig", "cache",
    "tmp_path", "tmp_path_factory", "tmpdir", "tmpdir_factory",
    "capsys", "capsysbinary", "capfd", "capfdbinary",
    "caplog", "recwarn", "doctest_namespace",
    "record_property", "record_testsuite_property", "record_xml_attribute",
})

#: Never treated as receivers carrying an exemption. `self` is the spec's own
#: object — exempting it would hand the whole target-repo surface a free pass,
#: which is precisely the check's jurisdiction.
_NON_RECEIVER_PARAMS: frozenset[str] = frozenset({"self", "cls"})

class _CallSite(NamedTuple):
    """One ``<receiver>.<method>(...)`` call found inside a fence."""

    receiver: str
    method: str
    site: str
    #: Leftmost name the receiver chain is rooted in (#2396). For
    #: ``request.config.getoption(...)`` the receiver key is ``config`` but the
    #: root is ``request`` — and ownership travels with the root, not the last
    #: attribute. None when the chain bottoms out in a call, subscript, or
    #: literal rather than a name.
    root: str | None
    #: The spec-defined class whose body this call sits in, when the receiver
    #: is ``self`` or ``cls`` (#2839). ``self.generic_visit(node)`` inside
    #: ``class V(ast.NodeVisitor)`` is judged against V's surface, and V's
    #: surface includes what it inherits.
    owner: str | None = None


class _FenceFacts(NamedTuple):
    """What one code fence says about names, definitions, and calls."""

    imported: frozenset[str]
    defined: frozenset[str]
    # (names bound, names the bound value derives from) — drives receiver
    # exemption once every fence has been read.
    assignments: tuple[tuple[frozenset[str], frozenset[str]], ...]
    calls: tuple[_CallSite, ...]
    # Parameters a framework injects, whose type the target repo does not own
    # (#2391) — `parser` in `def pytest_addoption(parser)`, `tmp_path` in a test.
    framework_params: frozenset[str]
    # (function name, root name of its return annotation) for functions the SPEC
    # itself defines (#2399). `def render(...) -> Image.Image` yields
    # ("render", "Image"), which is how a binding from render() learns it holds
    # a Pillow object rather than one of the target repo's.
    returns: tuple[tuple[str, str], ...]
    # Classes the spec defines (#2399). A class is the one callee whose return
    # type is known without an annotation: `Gauge()` is a Gauge.
    classes: frozenset[str]
    # Names bound in forms whose type is unknowable by construction (#2526):
    # lambda parameters, and `except:` targets with no exception class. These
    # seed the unresolved set directly — a method on one is a method on an
    # unknown type, and unknown is not guilty.
    opaque: frozenset[str] = frozenset()
    # (name, root of its declared type) for annotated parameters and annotated
    # assignments (#2713) -- #2399's rule one position over. `def start(self,
    # q: queue.Queue)` records ("q", "queue"): whoever owns `queue` owns what
    # `q` holds, so `q.put(...)` is the standard library's API to be right or
    # wrong about. Only declared annotations are read; an unannotated name
    # records nothing and stays judged.
    annotated: tuple[tuple[str, str], ...] = ()
    # (class name, base as written) for every base of every class the spec
    # defines (#2839). `class UNICODE_STRING(ctypes.Structure)` records
    # ("UNICODE_STRING", "ctypes.Structure"): the class's surface includes
    # what it inherits, and `from_buffer_copy` is the standard library's to be
    # right or wrong about, not the target repo's.
    bases: tuple[tuple[str, str], ...] = ()
    # (bound name, dotted module path it came from) for imports (#2839), so a
    # bare base name resolves: `from ctypes import Structure` records
    # ("Structure", "ctypes.Structure").
    import_modules: tuple[tuple[str, str], ...] = ()


class _FenceParseFailure(NamedTuple):
    """A fence that CLAIMED to be Python and would not parse (#2392).

    Carries what a revision needs to act: which fence, and why the parser
    refused. There is no third option where the content gets read anyway.
    """

    start_line: int
    end_line: int
    tag: str
    error: str


class _ScanResult(NamedTuple):
    """Everything one pass over a document's fences established."""

    facts: list[_FenceFacts]
    #: Declared-Python fences that would not parse — named failures.
    failures: list[_FenceParseFailure]
    #: Fences skipped because their tag declares a non-Python language.
    skipped_by_tag: int
    #: Undeclared fences (untagged, diff) that would not parse. Counted and
    #: reported, never a failure: nothing claimed they were Python.
    undeclared_unparsed: int
    #: (normalised source, tree) for every fence that parsed, in document
    #: order, so a check that reads tests reads the fences this pass read.
    parsed: tuple[tuple[str, ast.Module], ...] = ()


def _normalize_fence(block: str) -> str:
    """Strip diff decoration so a before/after snippet can parse as Python."""
    block = _DIFF_HEADER_RE.sub("", block)
    block = _DIFF_MARKER_RE.sub("", block)
    return textwrap.dedent(block)


def _receiver_key(node: ast.expr) -> str | None:
    """The name a call's receiver is looked up under, or None if unresolvable.

    ``q.Queue()`` keys on ``q``. ``self.root.attributes(...)`` keys on ``root``
    — the attribute holding the handle, which is what ``self.root = tk.Tk()``
    exempts (#1952). Receivers that are call results, subscripts, or literals
    (``Image.open(p).convert()``, ``d["k"].foo()``) stay unjudged, exactly as
    the old call regex could not see past a ``)`` or ``]``.
    """
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _value_provenance(node: ast.expr) -> frozenset[str]:
    """Names a bound value derives from, for propagating receiver exemption.

    ``tk.Tk()`` derives from ``tk``; ``Path(d).iterdir()`` from ``Path``;
    ``self.root.nametowidget(".")`` from ``root`` — the handle that
    ``self.root = tk.Tk()`` already exempted (#1952), which the leftmost name
    (``self``) would miss. Both the immediate receiver and the leftmost name are
    offered, because either can be the one carrying the exemption.
    """
    keys: set[str] = set()
    inner = node.func if isinstance(node, ast.Call) else node
    if isinstance(inner, ast.Attribute):
        receiver = _receiver_key(inner.value)
        if receiver is not None:
            keys.add(receiver)
    leftmost = _leftmost_name(node)
    if leftmost is not None:
        keys.add(leftmost)
    return frozenset(keys)


#: Typing wrappers whose subscript names the type that matters: `Optional[X]`
#: holds an X. A closed set. Anything else keeps its own root -- `list[X]` IS
#: a list, whose methods the builtin allowlist already knows -- and `Union`
#: is two declarations, which is none.
_TYPING_WRAPPERS: frozenset[str] = frozenset({"Optional", "Annotated", "Final", "ClassVar"})
_TYPING_UNDECIDED: frozenset[str] = frozenset({"Union"})


def _annotation_root(node: ast.expr) -> str | None:
    """Root name of a declared type, looking through `Optional[...]` (#2713).

    `queue.Queue` -> "queue"; `Optional[queue.Queue]` -> "queue";
    `list[Gauge]` -> "list". A string annotation, a `Union`, or anything
    else unreadable yields None: nothing is recorded and the name stays
    judged, which is the direction #2399 already chose for an unannotated
    return.
    """
    if isinstance(node, ast.Subscript):
        outer = _leftmost_name(node.value)
        if outer in _TYPING_UNDECIDED:
            return None
        if outer in _TYPING_WRAPPERS:
            inner = node.slice
            if isinstance(inner, ast.Tuple) and inner.elts:  # Annotated[X, ...]
                inner = inner.elts[0]
            return _annotation_root(inner)
    return _leftmost_name(node)


def _leftmost_name(node: ast.expr) -> str | None:
    """Leftmost name an expression is rooted in: ``tk.Canvas(self.root)`` -> ``tk``."""
    while True:
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, (ast.Attribute, ast.Subscript, ast.Starred)):
            node = node.value
        elif isinstance(node, ast.Call):
            node = node.func
        elif isinstance(node, ast.Await):
            node = node.value
        else:
            return None


def _bound_names(target: ast.expr) -> set[str]:
    """Receiver keys an assignment target binds.

    A plain name binds itself; ``self.root = ...`` binds ``root``, because that
    is the key ``self.root.attributes(...)`` looks up (#1952). Tuple and list
    targets bind each element.
    """
    if isinstance(target, ast.Name):
        return {target.id}
    if isinstance(target, ast.Attribute):
        return {target.attr}
    if isinstance(target, (ast.Tuple, ast.List)):
        names: set[str] = set()
        for element in target.elts:
            names |= _bound_names(element)
        return names
    if isinstance(target, ast.Starred):
        return _bound_names(target.value)
    return set()


def _self_attributes(target: ast.expr) -> set[str]:
    """Attribute names assigned onto ``self`` — spec-defined symbols (#1950).

    ``self._on_quit_cb = on_quit`` then ``self._on_quit_cb()`` is how the
    drafter writes GUI callbacks; a def-only collector could not see the
    definition and drove a rename-oscillation across revise cycles.
    """
    if isinstance(target, ast.Attribute):
        if isinstance(target.value, ast.Name) and target.value.id == "self":
            return {target.attr}
        return set()
    if isinstance(target, (ast.Tuple, ast.List)):
        names: set[str] = set()
        for element in target.elts:
            names |= _self_attributes(element)
        return names
    if isinstance(target, ast.Starred):
        return _self_attributes(target.value)
    return set()


class _FenceVisitor(ast.NodeVisitor):
    """Collects imports, definitions, bindings, and method calls from a fence."""

    def __init__(self, source: str) -> None:
        self._lines = source.splitlines()
        self.imported: set[str] = set()
        self.defined: set[str] = set()
        self.assignments: list[tuple[frozenset[str], frozenset[str]]] = []
        self.calls: list[_CallSite] = []
        self.framework_params: set[str] = set()
        self.returns: dict[str, str] = {}
        self.classes: set[str] = set()
        self.opaque: set[str] = set()
        self.annotated: list[tuple[str, str]] = []
        self.bases: list[tuple[str, str]] = []
        self.import_modules: dict[str, str] = {}
        self._class_stack: list[str] = []

    # ---- imports: receivers the target repo has no authority over (#1948) ----

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self.imported.add(alias.asname or alias.name.split(".")[0])
            # #2839: `import ctypes as c` binds c to ctypes; a dotted import
            # binds its top name to itself.
            self.import_modules[alias.asname or alias.name.split(".")[0]] = (
                alias.name if alias.asname else alias.name.split(".")[0]
            )
        self.generic_visit(node)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        if node.module:
            self.imported.add(node.module.split(".")[0])
        for alias in node.names:
            if alias.name != "*":
                self.imported.add(alias.asname or alias.name)
                if node.module:
                    self.import_modules[alias.asname or alias.name] = (
                        f"{node.module}.{alias.name}"
                    )
        self.generic_visit(node)

    # ---- definitions the spec itself supplies ----

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self.defined.add(node.name)
        self._record_framework_params(node)
        self._record_return(node)
        self._record_annotated_params(node)
        self.generic_visit(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.defined.add(node.name)
        self._record_framework_params(node)
        self._record_return(node)
        self._record_annotated_params(node)
        self.generic_visit(node)

    def _record_annotated_params(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef
    ) -> None:
        """What a spec-defined function declares its parameters hold (#2713).

        `def start(self, q: queue.Queue)` records ("q", "queue") -- #2399's
        rule for return annotations, applied to parameters. boostgauge
        run-issue4-182119 lost a spec iteration to `result_queue.put(...)`
        on exactly that signature, because the annotation was never read and
        `put` is nowhere in the target repo's symbols.

        An unannotated parameter records nothing and stays judged, which is
        what keeps #1527's founding true positive (pydantic methods on a
        plain dataclass) catchable; #2391's `state` in `def apply(state)` is
        unchanged.
        """
        args = node.args
        for arg in (
            *args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg,
        ):
            if arg is None or arg.annotation is None:
                continue
            root = _annotation_root(arg.annotation)
            if root is not None:
                self.annotated.append((arg.arg, root))

    def _record_return(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef
    ) -> None:
        """What a spec-defined function declares it returns (#2399).

        `def render(...) -> Image.Image` records ("render", "Image"). The root
        of the annotation is what matters: whoever owns `Image` owns what
        `render()` hands back, which is the question a binding from that call
        needs answered.

        Only spec-declared annotations are read. Nothing is inferred from a
        function body, and an unannotated function records nothing — it is left
        unresolved rather than guessed at.
        """
        if node.returns is None:
            return
        root = _leftmost_name(node.returns)
        if root is not None:
            self.returns[node.name] = root

    def _record_framework_params(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef
    ) -> None:
        """Parameters this function receives from a framework, not the repo (#2391).

        Two sources, both declared by naming convention rather than inferred:

        * a pluggy hook (``pytest_addoption``, ``pytest_collection_modifyitems``)
          receives every one of its parameters from pytest;
        * a pytest builtin fixture name (``tmp_path``, ``monkeypatch``) is
          framework-supplied in whatever function requests it.

        An ordinary function's ordinary parameter is NOT recorded. ``state`` in
        ``def apply(state)`` stays judged, which is what keeps #1527's founding
        true positive — pydantic methods on a plain dataclass — catchable.
        """
        args = node.args
        collected = [*args.posonlyargs, *args.args, *args.kwonlyargs]
        if args.vararg is not None:
            collected.append(args.vararg)
        if args.kwarg is not None:
            collected.append(args.kwarg)
        names = {a.arg for a in collected} - _NON_RECEIVER_PARAMS

        if node.name.startswith(_PYTEST_HOOK_PREFIX):
            self.framework_params |= names
        else:
            self.framework_params |= names & _PYTEST_BUILTIN_FIXTURES

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.defined.add(node.name)
        # #2399: a class is the one callee whose return type is known without an
        # annotation — `Gauge()` is a Gauge. Recorded separately from `defined`,
        # which mixes classes, functions and self-attributes.
        self.classes.add(node.name)
        # #2839: the bases, as written, so the class's inherited surface can be
        # resolved once every fence has been read.
        for base in node.bases:
            self.bases.append((node.name, ast.unparse(base)))
        self._class_stack.append(node.name)
        self.generic_visit(node)
        self._class_stack.pop()

    # ---- bindings: what each name actually holds ----

    def visit_Assign(self, node: ast.Assign) -> None:
        self._record_binding(node.targets, node.value)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        self._record_binding([node.target], node.value)
        # #2713: `q: queue.Queue = ...` declares what `q` holds, value or not.
        if isinstance(node.target, ast.Name):
            root = _annotation_root(node.annotation)
            if root is not None:
                self.annotated.append((node.target.id, root))
        self.generic_visit(node)

    def visit_For(self, node: ast.For) -> None:
        self._record_binding([node.target], node.iter)
        self.generic_visit(node)

    def visit_AsyncFor(self, node: ast.AsyncFor) -> None:
        self._record_binding([node.target], node.iter)
        self.generic_visit(node)

    def visit_With(self, node: ast.With) -> None:
        self._record_with(node)

    def visit_AsyncWith(self, node: ast.AsyncWith) -> None:
        self._record_with(node)

    # #2526: comprehension targets are bindings exactly as `for` targets are —
    # `[node.id for node in ast.walk(tree)]` binds `node` from `ast.walk`, so
    # provenance places it in stdlib territory. The live kill was this binding
    # form going unrecorded: `node` had no provenance at all, fell into no
    # category, and its builtin-method call was judged against the target
    # repo's symbols.

    def visit_ListComp(self, node: ast.ListComp) -> None:
        self._record_comprehension(node)

    def visit_SetComp(self, node: ast.SetComp) -> None:
        self._record_comprehension(node)

    def visit_DictComp(self, node: ast.DictComp) -> None:
        self._record_comprehension(node)

    def visit_GeneratorExp(self, node: ast.GeneratorExp) -> None:
        self._record_comprehension(node)

    def _record_comprehension(self, node) -> None:
        # Chained generators resolve through the same fixed point an ordinary
        # binding chain does: `for row in grid for x in row` records row←grid
        # and x←row, and whoever owns grid owns both.
        for gen in node.generators:
            self._record_binding([gen.target], gen.iter)
        self.generic_visit(node)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        # #2526: a lambda parameter's type is unknowable by construction — no
        # annotation syntax even exists for it. `key=lambda g: g.rank()` says
        # nothing about what `g` holds, so a method on it abstains.
        args = node.args
        collected = [*args.posonlyargs, *args.args, *args.kwonlyargs]
        if args.vararg is not None:
            collected.append(args.vararg)
        if args.kwarg is not None:
            collected.append(args.kwarg)
        self.opaque |= {a.arg for a in collected}
        self.generic_visit(node)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        # #2526: `except ValueError as e` binds `e` from the exception class,
        # so provenance answers what it holds; a bare `except ... as e` binds a
        # value of no stated type at all, which is opaque.
        if node.name:
            if node.type is not None:
                self.assignments.append(
                    (frozenset({node.name}), _value_provenance(node.type))
                )
            else:
                self.opaque.add(node.name)
        self.generic_visit(node)

    def _record_with(self, node: ast.With | ast.AsyncWith) -> None:
        for item in node.items:
            if item.optional_vars is not None:
                self._record_binding([item.optional_vars], item.context_expr)
        self.generic_visit(node)

    def _record_binding(
        self, targets: list[ast.expr], value: ast.expr | None
    ) -> None:
        bound: set[str] = set()
        for target in targets:
            bound |= _bound_names(target)
            self.defined |= _self_attributes(target)
        if value is not None and bound:
            self.assignments.append((frozenset(bound), _value_provenance(value)))

    # ---- calls: the only thing actually judged ----

    def visit_Call(self, node: ast.Call) -> None:
        if isinstance(node.func, ast.Attribute):
            receiver = _receiver_key(node.func.value)
            if receiver is not None:
                # #2839: `self.x()` / `cls.x()` directly on the instance belongs
                # to the enclosing class; `self.root.x()` keys on `root` and is
                # somebody else's.
                owner = None
                if (
                    self._class_stack
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id in ("self", "cls")
                ):
                    owner = self._class_stack[-1]
                self.calls.append(
                    _CallSite(
                        receiver,
                        node.func.attr,
                        self._site(node),
                        _leftmost_name(node.func.value),
                        owner,
                    )
                )
        self.generic_visit(node)

    def _site(self, node: ast.AST) -> str:
        """The source line a call sits on, for the failure message."""
        index = getattr(node, "lineno", 0) - 1
        if 0 <= index < len(self._lines):
            return self._lines[index].strip()[:80]
        return ""


def _fence_facts_ast(block: str, tree: ast.Module | None = None) -> _FenceFacts:
    """Facts from a parsed fence (parsed here unless ``tree`` is given).

    Raises whatever ``ast.parse`` raises. #2392: a parse failure is not a value —
    the caller decides whether this fence claimed to be Python, and names the
    failure if it did. It never degrades to a guess.
    """
    if tree is None:
        tree = ast.parse(block)
    visitor = _FenceVisitor(block)
    visitor.visit(tree)
    return _FenceFacts(
        imported=frozenset(visitor.imported),
        defined=frozenset(visitor.defined),
        assignments=tuple(visitor.assignments),
        calls=tuple(visitor.calls),
        framework_params=frozenset(visitor.framework_params),
        returns=tuple(sorted(visitor.returns.items())),
        classes=frozenset(visitor.classes),
        opaque=frozenset(visitor.opaque),
        annotated=tuple(visitor.annotated),
        bases=tuple(visitor.bases),
        import_modules=tuple(sorted(visitor.import_modules.items())),
    )


class _BaseResolutionFailure(NamedTuple):
    """A standard-library-rooted base this host could not resolve to a class.

    The caller prints it at ERROR and names it in the symbol check's details
    (#3585): the methods the class inherits go unjudged, and that is said.
    """

    dotted: str
    cause: str


#: Closed allow-list of side-effect-free standard-library root modules whose
#: classes `_resolve_stdlib_class` may inspect without ever executing an import
#: on model-supplied names (#4254).
_SAFE_STDLIB_BASE_MODULES: dict[str, types.ModuleType] = {
    "abc": abc,
    "argparse": argparse,
    "ast": ast,
    "builtins": builtins,
    "cmd": cmd,
    "collections": collections,
    "configparser": configparser,
    "contextlib": contextlib,
    "ctypes": ctypes,
    "dataclasses": dataclasses,
    "datetime": datetime,
    "decimal": decimal,
    "enum": enum,
    "fractions": fractions,
    "functools": functools,
    "html": html,
    "http": http,
    "io": io,
    "ipaddress": ipaddress,
    "itertools": itertools,
    "json": json,
    "logging": logging,
    "numbers": numbers,
    "pathlib": pathlib,
    "queue": queue,
    "re": re,
    "socketserver": socketserver,
    "sqlite3": sqlite3,
    "string": string,
    "threading": threading,
    "types": types,
    "typing": typing,
    "unittest": unittest,
    "uuid": uuid,
    "xml": xml,
}


def _resolve_stdlib_class(dotted: str) -> type | _BaseResolutionFailure | None:
    """The standard-library class a dotted name denotes (#2839, #4254).

    Never imports a module to answer a completeness question (#4254): model-
    supplied names could trigger import side effects (such as ``antigravity``
    opening a browser or ``this`` writing to stdout). Instead, only modules in
    the closed side-effect-free allow-list ``_SAFE_STDLIB_BASE_MODULES`` are
    inspected statically.

    A third-party base (not in ``sys.stdlib_module_names``) resolves to None,
    which the caller reads as "foreign base, cannot say". A standard-library
    name whose module is outside the allow-list, or that names no class,
    returns a ``_BaseResolutionFailure`` with the cause (#3585, #4254).
    """
    root, *rest = dotted.split(".")
    if root not in _STDLIB_MODULE_NAMES:
        return None
    obj: Any = _SAFE_STDLIB_BASE_MODULES.get(root)
    if obj is None:
        return _BaseResolutionFailure(
            dotted,
            f"module {root!r} is not in the side-effect-free standard-library "
            f"allow-list; it will not be imported",
        )
    try:
        for part in rest:
            obj = getattr(obj, part)
    except (AttributeError, ValueError) as exc:
        return _BaseResolutionFailure(dotted, f"{type(exc).__name__}: {exc}")
    if not isinstance(obj, type) and callable(getattr(obj, "__mro_entries__", None)):
        # #4690: `typing.TypedDict` and `typing.NamedTuple` are functions that
        # hand a subclass its real base through `__mro_entries__` (PEP 560).
        # The surface a subclass inherits is the probe's: a TypedDict probe is
        # a dict, a NamedTuple probe a tuple with `_asdict`. Building a class
        # from a standard-library base runs only the standard library.
        try:
            # A class statement puts `__module__` in the namespace and
            # `new_class` does not; NamedTuple's metaclass reads it.
            obj = types.new_class(
                "_InheritedSurfaceProbe", (obj,),
                exec_body=lambda ns: ns.setdefault("__module__", __name__),
            )
        except (TypeError, KeyError, AttributeError, ValueError, RuntimeError) as exc:
            return _BaseResolutionFailure(
                dotted, f"a subclass of it could not be built: {type(exc).__name__}: {exc}"
            )
    if not isinstance(obj, type):
        return _BaseResolutionFailure(
            dotted, f"it names a {type(obj).__name__}, not a class"
        )
    return obj


def _inherited_surfaces(
    class_bases: dict[str, list[str]],
    import_modules: dict[str, str],
    spec_classes: set[str],
    unresolved_bases: list[str] | None = None,
    blind_classes: set[str] | None = None,
) -> dict[str, set[str] | None]:
    """What each spec-defined class inherits from bases the target repo does
    not own (#2839).

    For every class: an empty set when its bases are all its own (spec- or
    repo-defined) -- judged exactly as before; the union of ``dir()`` over
    every base that resolves to a standard-library class; or None when some
    base is a foreign import the checker cannot resolve, in which case methods
    on the class abstain. Spec-defined bases contribute their own surface, to
    a fixed point, so ``class B(A)`` with ``class A(ast.NodeVisitor)`` inherits
    the visitor's methods too.

    A standard-library base this host cannot resolve also abstains, and is
    printed at ERROR and appended to ``unresolved_bases`` when one is given
    (#3585). Such a class, and every spec class derived from it, is added to
    ``blind_classes`` when one is given (#4690): a call on it went unjudged
    because the checker failed, not because the base is foreign.
    """
    surfaces: dict[str, set[str] | None] = {}

    def surface_of(cls: str, seen: frozenset[str]) -> set[str] | None:
        if cls in surfaces:
            return surfaces[cls]
        result: set[str] | None = set()
        for base in class_bases.get(cls, []):
            root = base.split(".", 1)[0]
            if root in spec_classes:
                if root in seen:
                    continue
                inherited = surface_of(root, seen | {cls})
                if inherited is None:
                    if blind_classes is not None and root in blind_classes:
                        blind_classes.add(cls)
                    result = None
                    break
                result |= inherited
                continue
            dotted = base
            if root in import_modules:
                dotted = import_modules[root] + base[len(root):]
            resolved = _resolve_stdlib_class(dotted)
            if isinstance(resolved, _BaseResolutionFailure):
                named = f"`{cls}` derives from {resolved.dotted} ({resolved.cause})"
                print(
                    f"ERROR [N3] api_symbols_exist cannot resolve a "
                    f"standard-library base on this host: {named}; the methods "
                    f"`{cls}` inherits are not judged",
                    file=sys.stderr,
                )
                if unresolved_bases is not None:
                    unresolved_bases.append(named)
                if blind_classes is not None:
                    blind_classes.add(cls)
                result = None
                break
            if resolved is None:
                result = None
                break
            # The class's own attributes, plus its metaclass's: ctypes puts
            # `from_buffer_copy` on `_ctypes.PyCStructType`, so it answers to
            # `hasattr(ctypes.Structure, ...)` but is absent from `dir()` of
            # the class. Run 15's exhibit was exactly that call.
            result |= set(dir(resolved)) | set(dir(type(resolved)))
        surfaces[cls] = result
        return result

    for cls in class_bases:
        surface_of(cls, frozenset())
    return surfaces


def _scan_fences(text: str) -> _ScanResult:
    """Read every code fence in ``text``, routed by its language tag (#2392).

    There is no fallback. A fence is parsed as Python, skipped because its tag
    says it is not Python, or named as a failure — never pattern-scraped into a
    confident guess.
    """
    facts: list[_FenceFacts] = []
    failures: list[_FenceParseFailure] = []
    parsed: list[tuple[str, ast.Module]] = []
    skipped_by_tag = 0
    undeclared_unparsed = 0

    for match in _CODE_FENCE_RE.finditer(text):
        tag = (match.group(1) or "").lower()
        declares_python = tag in _PYTHON_FENCE_TAGS
        undeclared = tag in _UNDECLARED_FENCE_TAGS

        if not declares_python and not undeclared:
            # ```text, ```json, ```bash — the tag is the author telling us this
            # is not Python. Believe it.
            skipped_by_tag += 1
            continue

        block = _normalize_fence(match.group(2))
        try:
            tree = ast.parse(block)
            fence_facts = _fence_facts_ast(block, tree)
        except (SyntaxError, ValueError, RecursionError) as e:
            if declares_python:
                failures.append(
                    _FenceParseFailure(
                        start_line=text.count("\n", 0, match.start()) + 1,
                        end_line=text.count("\n", 0, match.end()) + 1,
                        tag=tag,
                        error=f"{type(e).__name__}: {e}",
                    )
                )
            else:
                undeclared_unparsed += 1
        else:
            facts.append(fence_facts)
            parsed.append((block, tree))

    return _ScanResult(
        facts=facts,
        failures=failures,
        skipped_by_tag=skipped_by_tag,
        undeclared_unparsed=undeclared_unparsed,
        parsed=tuple(parsed),
    )


def _flag_calls(
    facts: list[_FenceFacts],
    symbol_set: set[str],
    first_party_tops: frozenset[str] = frozenset(),
    importable: Callable[[list[str]], set[str]] | None = None,
    unresolved_bases: list[str] | None = None,
    unjudged_calls: list[str] | None = None,
) -> dict[str, list[str]]:
    """Judge every collected call against the target repo's symbol table.

    Facts are pooled across ALL fences before anything is judged: a spec
    routinely shows its imports in one snippet and the usage in another.

    Args:
        facts: Pooled per-fence facts from :func:`_scan_fences`.
        symbol_set: Identifier names gathered from the target repo.
        first_party_tops: Top-level package names the target repo itself owns
            (#2411). A chain rooted in one of these is the repo's to be right
            or wrong about; a chain rooted in any other imported name is not.
            Empty means "cannot tell", which deliberately treats every imported
            root as foreign — see the note on the foreign-root set below.
        unresolved_bases: When given, collects each standard-library base of
            a spec class that this host could not resolve (#3585).
        unjudged_calls: When given, collects each call site that went
            unjudged only because its class has such a base (#4690). A call
            on a class with a foreign base is not collected: that abstention
            is by design (#2839), not the checker failing.
    """
    # #1948: three universes the target repo's symbol table has no authority
    # over — the phase-5 kill was this check rejecting Pillow's documented API
    # (ImageDraw.Draw, alpha_composite), pathlib, and a method the spec itself
    # defined. Same wrong-universe disease #1901 fixed for imports.
    # #2391 adds the fourth: parameters a framework injects. `parser` inside
    # `def pytest_addoption(parser)` is pytest's object, so `parser.addoption(`
    # is pytest's API to be right or wrong about — not the target repo's.
    exempt: set[str] = set(_STDLIB_MODULE_NAMES) - first_party_tops
    spec_defined: set[str] = set()
    framework_roots: set[str] = set()
    imported_roots: set[str] = set()
    for fence in facts:
        # #2411: `- first_party_tops` is the same discrimination the root test
        # below makes, applied one level up. The blanket import exemption was
        # written for #1948's third-party universes; it was never meant to
        # exempt the target repo's OWN package, and doing so blinded the check
        # to `import gauge; gauge.no_such_marker()` — a one-hop first-party
        # chain, which is the founding true positive of #1527 wearing an import.
        exempt |= fence.imported - first_party_tops
        exempt |= fence.framework_params
        framework_roots |= fence.framework_params
        imported_roots |= fence.imported
        spec_defined |= fence.defined

    # #2411: the fifth kill of this class, and the first that was not positional.
    # `@pytest.mark.parametrize(...)` flagged `parametrize` because ownership was
    # only ever rooted for framework-INJECTED PARAMETERS. `_receiver_key` returns
    # the last attribute by design, so a two-hop chain keys on `mark`, which is
    # exempt in nobody's book, while the root `pytest` sits in `exempt` as an
    # import and was never consulted. Any call rooted in an imported name and
    # reached through more than one hop fell through to the symbol test.
    #
    # It was never about decorators: measured 16 of 16 AST positions collecting
    # the call and 16 of 16 flagging it. One hop had always cleared because the
    # receiver IS the import (`pytest.raises`), and the obvious stdlib instance
    # `os.path.join` was masked only by `join` sitting in the allowlist.
    #
    # The line 1717 objection below stands and is why this is not simply
    # `call.root in exempt`: a chain rooted in the target repo's OWN package is
    # the one case where its symbol table has authority, so first-party roots
    # stay judged and `boostgauge.gauge.nonexistent()` remains a true positive.
    #
    # An empty `first_party_tops` means the caller could not tell us (the #1812
    # telemetry consumer has no repo root). That treats every imported root as
    # foreign, which fails OPEN — the direction this class's governing principle
    # has ruled correct four times: unresolved is not hallucinated.
    foreign_roots: set[str] = set(framework_roots)
    foreign_roots |= imported_roots - first_party_tops
    foreign_roots |= set(_STDLIB_MODULE_NAMES) - first_party_tops

    # #2876: a chain rooted in a name NOTHING in the spec binds -- not an
    # import, a definition, an assignment, a parameter, a class -- that the
    # target repo does not own and that is not a gathered symbol. A spec's
    # excerpts routinely omit their import header, so `psutil.Process(pid)`
    # and `pytest.mark.skipif(...)` arrived with roots the checker had never
    # seen bound and fell through to the symbol test as though the repo owned
    # them (run-issue4-190442: two of three spec rounds spent dodging correct
    # calls; run-issue4-193821 opened the same way with `pytest.raises`).
    #
    # The discriminator is the target environment, the authority #1904 uses
    # for third-party imports: an unbound root that IMPORTS there is a module
    # the excerpt elided the import of, and is foreign. One that does not --
    # `win` in `def f(win): win.model_dump()` -- stays judged, so #1527's
    # founding true positive is untouched. Asked once, batched, and only about
    # roots nothing binds; a probe that cannot answer adds no exemption.
    if importable is not None:
        bound: set[str] = set(imported_roots) | spec_defined | framework_roots
        for fence in facts:
            bound |= fence.classes | fence.opaque
            bound |= {name for name, _root in fence.annotated}
            for bound_names, _source in fence.assignments:
                bound |= bound_names
        candidates = sorted({
            call.root for fence in facts for call in fence.calls
            if call.root is not None
            and call.root not in bound
            and call.root not in foreign_roots
            and call.root not in first_party_tops
            and call.root not in symbol_set
        })
        if candidates:
            foreign_roots |= set(importable(candidates)) - first_party_tops

    # Exemption propagates through bindings to a fixed point rather than the
    # single level the old regex managed: `self.root = tk.Tk()` exempts `root`,
    # and `frame = self.root.frame()` then exempts `frame`. Whoever owns the
    # root owns everything derived from it, so the target repo's symbols have
    # no authority anywhere down that chain. Terminates because `exempt` only
    # grows and the set of bound names is finite.
    assignments = [
        (bound, source) for fence in facts for bound, source in fence.assignments
    ]
    # #2713: a declared parameter or variable annotation is a binding from its
    # type's root -- #2399's rule for return annotations, one position over.
    # `q: queue.Queue` joins the fixed point as `q <- queue`, so whoever owns
    # `queue` owns `q`; a name annotated with a class the spec defines or the
    # repo owns resolves to that class and stays judged, exactly as an
    # assignment from it would.
    assignments.extend(
        (frozenset({name}), frozenset({root}))
        for fence in facts
        for name, root in fence.annotated
    )
    # #2399: a spec-defined function's DECLARED return type answers what a
    # binding from it holds. `def render(...) -> Image.Image` means
    # `img = render(...)` holds a Pillow object, so `img.getpixel(...)` is
    # Pillow's API to be right or wrong about — even though `render` itself is
    # the target repo's. Only declared annotations are read; nothing is inferred
    # from a body, and an unannotated function resolves to nothing.
    return_root: dict[str, str] = {}
    for fence in facts:
        for func_name, annotation_root in fence.returns:
            return_root[func_name] = annotation_root

    changed = True
    while changed:
        changed = False
        for bound, source in assignments:
            if bound <= exempt:
                continue
            if source & exempt:
                exempt |= bound
                changed = True
                continue
            # The value came from calling a spec-defined function that declares
            # it returns something the target repo does not own.
            if any(return_root.get(name) in exempt for name in source):
                exempt |= bound
                changed = True

    # #2399, the honest default. `unresolved is not hallucinated` is the
    # principle #2391 was titled for; this is its third shape. A binding whose
    # provenance the checker cannot place AT ALL — not an import, not stdlib,
    # not a framework injection, not a gathered symbol, not something the spec
    # defines — holds a value of unknown type, and a method on an unknown type
    # cannot be called absent from anything.
    #
    # Note what stays JUDGED. `gauge = GaugeWindow()` where `GaugeWindow` is a
    # gathered symbol resolves to the target repo, so `gauge.model_dump()` is
    # still #1527's founding true positive. So does `g = Gauge()` for a class
    # the spec itself defines. The rule removes guesses, not jurisdiction.
    # What "resolvable" means for a binding from a call. The target repo owning
    # the CALLEE is not the test — it owns `render`, and `render` returns a
    # Pillow image. What resolves a binding is knowing the TYPE it holds:
    #
    #   * a constructor: `Gauge()` is a Gauge, no annotation needed;
    #   * a declared return: `def render(...) -> Image.Image`, handled above.
    #
    # Classes the spec defines are known exactly. For the gathered surface the
    # symbols are bare strings carrying no kind, so class-hood is read from the
    # PEP 8 CapWords convention — which holds across the whole of the live run's
    # 21 (`AppConfig`, `SessionState`, `WindowsCollector` against `load_config`,
    # `start`, `stop`). A lowercase class would be missed and its instances left
    # unresolved, which fails OPEN — the direction this issue's own title rules
    # correct, since unresolved is not hallucinated.
    spec_classes: set[str] = set()
    for fence in facts:
        spec_classes |= fence.classes
    constructor_like = spec_classes | {s for s in symbol_set if s[:1].isupper()}

    unresolved: set[str] = set()
    # #2526: names bound in type-unknowable forms (lambda parameters, bare
    # `except ... as e`) are unresolved by construction — no fixed point can
    # place them, so they seed the set directly rather than falling through
    # to judgment as if the checker knew what they hold.
    for fence in facts:
        unresolved |= fence.opaque - exempt
    changed = True
    while changed:
        changed = False
        for bound, source in assignments:
            if bound <= unresolved or bound <= exempt or not source:
                continue
            # Resolved, so judged: a constructor names its own type, and a
            # declared return names some type. WHICH type decides the verdict,
            # and the exemption loop above already applied it — an annotation
            # rooted in an import exempts the binding, one rooted in a gathered
            # symbol leaves it in jurisdiction. Either way it is not a guess.
            if source & constructor_like or any(n in return_root for n in source):
                continue
            if not (source & exempt) or source <= unresolved:
                unresolved |= bound
                changed = True

    # #2839: a spec-defined class's surface includes its bases'. Resolve what
    # each class inherits from bases the target repo does not own, and which
    # bound names hold an instance of which class.
    class_bases: dict[str, list[str]] = {}
    import_modules: dict[str, str] = {}
    for fence in facts:
        for cls, base in fence.bases:
            class_bases.setdefault(cls, []).append(base)
        import_modules.update(dict(fence.import_modules))
    blind_classes: set[str] = set()
    inherited = _inherited_surfaces(
        class_bases, import_modules, spec_classes, unresolved_bases, blind_classes
    )
    instance_class: dict[str, str] = {}
    for bound, source in assignments:
        if len(source) == 1 and len(bound) == 1:
            (src,) = source
            if src in spec_classes:
                (name,) = bound
                instance_class[name] = src

    flagged: dict[str, list[str]] = {}  # method_name -> list of call sites
    for fence in facts:
        for call in fence.calls:
            if call.receiver in exempt:
                continue
            # #2396: ownership travels with the ROOT of the receiver chain, not
            # its last attribute. `_receiver_key` returns the last attribute by
            # design — `self.root.attributes(...)` must key on `root`, which is
            # what `self.root = tk.Tk()` exempts (#1952) — but that same rule
            # loses a framework exemption at the first hop:
            # `request.config.getoption(...)` keys on `config` while the
            # exemption holds `request`. pytest owns `request.config` exactly as
            # it owns `request`, and it owns everything further down that chain.
            #
            # Deliberately NOT the full `exempt` set. Rooting the test in
            # `exempt` would also clear `boostgauge.gauge.nonexistent()`
            # whenever the target repo's own package is imported in a fence — a
            # real false-clearance surface, since a first-party import is the
            # one case where the target repo's symbol table DOES have authority.
            #
            # #2411 widened this from framework parameters to every FOREIGN
            # root: framework injections, plus imported names the target repo
            # does not own, plus stdlib. First-party roots are excluded from the
            # set above, so the false-clearance surface this comment names stays
            # closed while `pytest.mark.parametrize` clears.
            if call.root is not None and call.root in foreign_roots:
                continue
            # #2399: the receiver holds a value of unknown type. Unresolved is a
            # distinct, honest category from wrong, and only wrong is a finding.
            if call.receiver in unresolved or (
                call.root is not None and call.root in unresolved
            ):
                continue
            if call.method in symbol_set or call.method in spec_defined:
                continue
            # #2839: the receiver is a spec-defined class -- the class itself,
            # an instance bound from its constructor, or `self` in its body --
            # and the method is one the class inherits from a standard-library
            # base, or the class has a foreign base the checker cannot resolve.
            owner = call.owner or (
                call.receiver if call.receiver in spec_classes
                else instance_class.get(call.receiver)
            )
            if owner is not None and owner in inherited:
                surface = inherited[owner]
                if (
                    surface is None
                    and owner in blind_classes
                    and unjudged_calls is not None
                    and call.method not in _API_SYMBOL_ALLOWLIST
                    and call.method not in _BUILTIN_TYPE_METHODS
                ):
                    # #4690: the checker failed on this class's base, so a call
                    # it would otherwise have judged was not judged.
                    unjudged_calls.append(call.site)
                if surface is None or call.method in surface:
                    continue
            # #2526: a method every Python object of a builtin type carries is
            # never a hallucinated PROJECT API, whoever the receiver is.
            # `str.isupper` on an AST walk killed a run that had passed the
            # visual gate because the hand-curated allowlist held `upper` but
            # not `isupper` — so the builtin surface is now derived, not typed.
            if (
                call.method in _API_SYMBOL_ALLOWLIST
                or call.method in _BUILTIN_TYPE_METHODS
            ):
                continue
            flagged.setdefault(call.method, []).append(call.site)
    return flagged


def detect_unknown_method_calls(
    text: str,
    symbol_set: set[str],
    repo_root_str: str = "",
    importable: Callable[[list[str]], set[str]] | None = None,
) -> dict[str, list[str]]:
    """Scan code fences in ``text`` for method calls absent from ``symbol_set``.

    The detection core shared by :func:`check_api_symbols_exist` (which
    gates the spec) and the hallucination telemetry (#1812, which records
    the same signal for both the spec draft and the LLD, record-only).
    Extracted so both consumers measure with the identical yardstick.

    Args:
        text: Markdown to scan. Only content inside ``` fences is examined.
        symbol_set: Real symbol names extracted from the target repo.
        repo_root_str: Target repo root, used to tell the repo's own packages
            from foreign ones (#2411). Optional because the telemetry consumer
            has no repo root; omitting it treats every imported root as foreign,
            which fails open rather than manufacturing findings.

    Returns:
        Mapping of unknown method name -> truncated example call sites.
        Empty when every call resolves to a known or allowlisted symbol.
    """
    return _flag_calls(
        _scan_fences(text).facts, symbol_set, _first_party_tops_for(repo_root_str),
        importable=importable if importable is not None else _importable_probe_for(repo_root_str),
    )


def _importable_probe_for(repo_root_str: str):
    """A batched "which of these names import in the target env" probe (#2876).

    Returns a callable ``roots -> set of importable roots``, or None when
    there is no repo root to probe. The probe is `_probe_target_env`, the
    same authority #1904 uses for third-party imports. When it cannot answer
    (no venv, timeout, bad output) it raises ``CompletenessCannotCheck``
    (#3585): the check halts. It used to return an empty set, so the unbound
    roots stayed judged and nothing said the environment never answered.
    """
    if not repo_root_str:
        return None

    def _probe(roots: list[str]) -> set[str]:
        answer = _probe_target_env(Path(repo_root_str), sorted(roots))
        return {name for name, ok in answer.items() if ok}

    return _probe


def _first_party_tops_for(repo_root_str: str) -> frozenset[str]:
    """First-party package names for a repo root string.

    No repo root names no packages: a standalone caller of the detector
    (#1812's telemetry consumer, a replay) gets every import treated as
    foreign (#2411), which manufactures no findings. The gate always passes
    one. A repo that cannot be read raises ``CompletenessCannotCheck`` (#3585);
    it used to read as "no packages", which judged the repo's own package as
    foreign.
    """
    if not repo_root_str:
        return frozenset()
    return frozenset(_first_party_tops(Path(repo_root_str)))


def check_api_symbols_exist(
    spec: str,
    gathered_symbols: list[str],
    repo_root_str: str = "",
) -> CompletenessCheck:
    """Spec must not call methods absent from the target project's gathered symbols.

    Closes #1527: Catches hallucinated API calls like ``question.model_dump()``
    and ``Question.model_validate(...)`` when the target class is a plain
    dataclass that exposes only ``to_dict`` / ``from_dict``.

    Strategy:
    - Scan only inside code fences (``` blocks) to avoid prose false positives.
    - Extract method/attribute calls of the form ``<ident>.<method>(`` (the
      opening paren ensures we capture method *calls*, not attribute accesses
      in prose or type annotations).
    - Flag any method name that is (a) absent from ``gathered_symbols`` AND
      (b) not in the false-positive allowlist of common Python builtins, stdlib
      idioms, dunder methods, and well-known third-party conventions.

    Conservative design:
    - Only flags method CALLS (trailing ``(``), not bare attribute access.
    - Only scans inside code fences.
    - Has a broad allowlist to keep false positives low.

    An empty ``gathered_symbols`` no longer skips the check (#3585); it used
    to pass as "skipped". The fences are still parsed, so a Python fence that
    does not parse still fails. A call the check would judge against the
    table is then read by what the repo holds: a repo with Python packages
    has code N1 did not gather, so the call cannot be judged and the check
    raises ``CompletenessCannotCheck``; a repo with none has no API to call,
    so the call is a finding. A spec whose every call needs no table passes
    on that evidence.

    Args:
        spec: Implementation Spec markdown content.
        gathered_symbols: Sorted list of identifier names extracted by N1 from
            the target repo's gathered .py files.
        repo_root_str: Target repo root. Used to tell the repo's own top-level
            packages from foreign ones, so a chain rooted in an import the repo
            does not own is not judged against the repo's symbols (#2411).

    Returns:
        CompletenessCheck with pass/fail result and details.

    Raises:
        CompletenessCannotCheck: no symbols were gathered from a repo that has
            Python packages and the spec makes calls that need them; or the
            target environment cannot answer for an unbound root, or the repo
            cannot be read (#3585).
    """
    symbol_set: set[str] = set(gathered_symbols)
    scan = _scan_fences(spec)

    # #2392: a fence that CLAIMED to be Python and would not parse is a
    # first-class defect in an implementation spec, and it is reported before
    # anything else. It used to be scraped with regex and mentioned in a
    # footnote, which fed this very check a confident, wrong call list.
    #
    # #2556: it reports under its OWN name. When this precondition failure
    # shared check_name with the symbol check, the run-issue331-092913 cap
    # halt sent the operator cross-checking api_symbols_exist against
    # per-iteration hallucination-check artifacts that all said passed —
    # the artifacts belong to the symbol half, which never ran.
    #
    # #2555: the "lines N-M" citation is load-bearing beyond legibility —
    # it is the address revision pinning reads (named_line_ranges), so the
    # span this failure demands a change in is named content a revision may
    # edit. The advice clause deliberately writes its tag examples WITHOUT
    # backticks: "(```text, ```json, ```bash)" fed named_tokens the garbage
    # spans between the fence runs ("text,", "json,"), which defeated
    # pinning's names-nothing-extractable abstention while naming zero
    # draft lines — the exact deadlock that produced four byte-identical
    # drafts on run-issue331-092913.
    if scan.failures:
        listed = "; ".join(
            f"lines {f.start_line}-{f.end_line} (```{f.tag}) — {f.error}"
            for f in scan.failures[:5]
        )
        suffix = (
            f" (and {len(scan.failures) - 5} more)"
            if len(scan.failures) > 5
            else ""
        )
        return CompletenessCheck(
            check_name="python_fences_parse",
            passed=False,
            details=(
                f"{len(scan.failures)} code fence(s) tagged as Python do not "
                f"parse as Python: {listed}{suffix}. Fix the snippet, or "
                f"retag the fence with the language it actually contains "
                f"(text, json, bash) if it was never meant to be Python."
            ),
        )

    first_party_tops = _first_party_tops_for(repo_root_str)
    unresolved_bases: list[str] = []
    unjudged_calls: list[str] = []
    flagged = _flag_calls(
        scan.facts, symbol_set, first_party_tops,
        importable=_importable_probe_for(repo_root_str),
        unresolved_bases=unresolved_bases,
        unjudged_calls=unjudged_calls,
    )

    if unjudged_calls:
        # #4690: a standard-library base this host could not resolve hid calls
        # the check exists to judge. That is the check failing to run, as when
        # N1 gathers no symbols (#3585) -- never a pass with a note.
        sites = ", ".join(f"`{site}`" for site in unjudged_calls[:5])
        more = f" (and {len(unjudged_calls) - 5} more)" if len(unjudged_calls) > 5 else ""
        raise CompletenessCannotCheck(
            f"api_symbols_exist cannot judge {len(unjudged_calls)} call(s) "
            f"({sites}{more}): {'; '.join(unresolved_bases[:5])}"
        )

    if flagged and not symbol_set and (first_party_tops or not repo_root_str):
        # #3585: the calls need the repo's symbols and N1 gathered none, from
        # a repo that has Python of its own (or one N3 cannot see). Whether
        # these methods exist cannot be told, so the check cannot run.
        listed = ", ".join(f"`{name}`" for name in sorted(flagged)[:5])
        where = (
            f"{repo_root_str}, which has Python packages "
            f"({', '.join(sorted(first_party_tops))})"
            if repo_root_str else "a repo N3 was not given"
        )
        raise CompletenessCannotCheck(
            f"api_symbols_exist cannot judge {len(flagged)} called method(s) "
            f"({listed}): N1 gathered no symbols from {where}"
        )

    # #1870's honesty rule applied to the scan itself: say what was NOT read,
    # so "checked" never overstates what was verified.
    notes: list[str] = []
    if scan.skipped_by_tag:
        notes.append(
            f"{scan.skipped_by_tag} fence(s) skipped by language tag "
            f"(not Python)"
        )
    if scan.undeclared_unparsed:
        notes.append(
            f"{scan.undeclared_unparsed} untagged/diff fence(s) did not parse "
            f"and were not read (no Python was claimed, so this is not a "
            f"failure)"
        )
    if unresolved_bases:
        # #3585: printed at ERROR by _inherited_surfaces; named here too, so
        # the check's own record says what it did not judge.
        notes.append(
            f"ERROR: {len(unresolved_bases)} standard-library base(s) could "
            f"not be resolved on this host, so the methods those classes "
            f"inherit were not judged: {'; '.join(unresolved_bases[:5])}"
        )
    scan_note = f" {'; '.join(notes)}." if notes else ""

    if not flagged:
        if not symbol_set:
            return CompletenessCheck(
                check_name="api_symbols_exist",
                passed=True,
                details=(
                    "N1 gathered no symbols, and no method call in the spec's "
                    "code fences needed them: each is to code the spec "
                    f"defines, a dependency or the standard library.{scan_note}"
                ),
            )
        return CompletenessCheck(
            check_name="api_symbols_exist",
            passed=True,
            details=(
                f"All method calls in spec code fences are present in the "
                f"target repo's gathered symbols "
                f"({len(symbol_set)} symbols checked).{scan_note}"
            ),
        )

    # Build a readable summary of the flagged calls
    flag_items: list[str] = []
    for method_name, sites in sorted(flagged.items()):
        site_preview = sites[0] if sites else ""
        flag_items.append(f"`{method_name}` (e.g. `{site_preview}`)")

    flag_list = "; ".join(flag_items[:5])
    suffix = f" (and {len(flagged) - 5} more)" if len(flagged) > 5 else ""

    return CompletenessCheck(
        check_name="api_symbols_exist",
        passed=False,
        details=(
            f"Spec calls methods not found in the target project's gathered "
            f"symbols: {flag_list}{suffix}. These may be hallucinated APIs "
            f"(e.g., pydantic methods on a plain dataclass). Verify these "
            f"symbols exist in the target repo or replace with the actual API "
            f"the target class exposes.{scan_note}"
        ),
    )


# Allowlist of method/function names that are NEVER flagged as hallucinated.
# Covers: Python builtins, common stdlib idioms, dunder methods, and a small
# set of near-universal third-party conventions.
_API_SYMBOL_ALLOWLIST: frozenset[str] = frozenset({
    # ---- dunder / special methods ----
    "__init__", "__repr__", "__str__", "__eq__", "__lt__", "__le__",
    "__gt__", "__ge__", "__ne__", "__hash__", "__bool__", "__len__",
    "__iter__", "__next__", "__contains__", "__getitem__", "__setitem__",
    "__delitem__", "__enter__", "__exit__", "__call__", "__class__",
    "__dict__", "__doc__", "__module__", "__slots__", "__annotations__",
    "__new__",
    # ---- built-in type methods — dict ----
    "get", "items", "keys", "values", "update", "pop", "setdefault",
    "copy", "clear", "fromkeys",
    # ---- built-in type methods — list ----
    "append", "extend", "insert", "remove", "reverse", "sort", "count",
    # ---- threading.Thread (#2876: `t.is_alive()` on run-issue4-190442) ----
    "is_alive",
    # ---- built-in type methods — str ----
    "strip", "lstrip", "rstrip", "split", "rsplit", "splitlines",
    "join", "replace", "startswith", "endswith", "upper", "lower",
    "title", "capitalize", "format", "encode", "decode", "find",
    "rfind", "rindex", "partition", "rpartition", "zfill",
    "center", "ljust", "rjust",
    # ---- built-in type methods — set ----
    "add", "discard", "difference", "intersection", "union",
    "issubset", "issuperset",
    # ---- built-in type methods — bytes / bytearray ----
    "hex", "fromhex",
    # ---- pathlib ----
    "read_text", "write_text", "read_bytes", "write_bytes", "mkdir",
    "exists", "is_file", "is_dir", "glob", "rglob", "unlink", "rename",
    "stat", "open", "parent", "name", "stem", "suffix", "relative_to",
    "resolve",
    # ---- json / stdlib ----
    "loads", "dumps", "load", "dump",
    # ---- logging ----
    "info", "debug", "warning", "error", "exception", "critical",
    "getLogger",
    # ---- common built-ins ----
    "close", "flush", "read", "write", "seek", "tell", "readline",
    "readlines", "writelines",
    # ---- subprocess / os ----
    "run", "check_output", "check_call", "Popen", "communicate",
    "getenv",
    # ---- typing / dataclasses ----
    "field", "fields", "asdict", "astuple",
    # ---- collections ----
    "deque", "OrderedDict", "defaultdict", "Counter",
    # ---- itertools / functools ----
    "chain", "product", "combinations", "permutations", "partial",
    "reduce", "wraps",
    # ---- datetime ----
    "now", "utcnow", "strftime", "strptime", "isoformat",
    # ---- re / regex ----
    "match", "search", "findall", "finditer", "sub", "subn", "compile",
    "fullmatch", "group", "groups", "groupdict", "start", "end", "span",
    # ---- enum ----
    "value",
    # ---- contextlib ----
    "contextmanager",
    # ---- uuid ----
    "uuid4", "UUID",
    # ---- hashlib ----
    "sha256", "md5", "hexdigest", "digest",
    # ---- asyncio ----
    "gather", "sleep", "create_task", "ensure_future", "get_event_loop",
    "run_until_complete",
    # ---- threading ----
    "Thread", "Lock", "Event", "set", "wait",
    # ---- common pytest/mock patterns ----
    "assert_called", "assert_called_once", "assert_called_with",
    "assert_any_call", "call_count", "called",
})


#: Every method of every Python builtin type, derived by introspection (#2526).
#: The hand-curated list above held `upper` but not `isupper`, and the gap
#: killed run-issue331-083839 at the completeness cap on correct, idiomatic
#: code (`node.id.isupper()` in an AST walk). A typed list lags the language
#: forever; `dir()` cannot. The curated list stays for the stdlib idioms and
#: third-party conventions that are not builtin-type methods.
_BUILTIN_TYPE_METHODS: frozenset[str] = frozenset(
    name
    for builtin_type in (
        object, type, str, bytes, bytearray, memoryview, list, tuple,
        dict, set, frozenset, int, float, complex, bool, range, slice,
        BaseException, BaseExceptionGroup,
    )
    for name in dir(builtin_type)
)


_SOURCE_ROOT_PREFIXES: tuple[str, ...] = (
    "", "src", "lib", "source", "python", "apps",
)


def _candidate_matches_new_file(candidate: Path, new_file_paths: set[str]) -> bool:
    """Suffix-match a candidate module path against the spec's Add file paths.

    Honors src-layout: `chiron/provenance.py` matches `src/chiron/provenance.py`
    in new_file_paths because the latter ends with `/` + the former.
    Closes #1461.
    """
    cand_str = str(candidate).replace("\\", "/")
    for new_path in new_file_paths:
        np = new_path.replace("\\", "/")
        if np == cand_str or np.endswith("/" + cand_str):
            return True
    return False


def _read_pyproject(pyproject: Path, purpose: str) -> dict:
    """The parsed pyproject.toml, or ``CompletenessCannotCheck`` naming it (#3585).

    The caller checks that the file exists first; absence is its answer.
    """
    try:
        return tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CompletenessCannotCheck(
            f"cannot read {pyproject} for {purpose}: {type(exc).__name__}: {exc}"
        ) from exc


def _discover_pyproject_source_roots(repo_root: Path) -> tuple[str, ...]:
    """Source roots the target repo's pyproject.toml declares.

    Reads `[tool.poetry.packages]` (with `from = "X"`) and
    `[tool.setuptools.packages.find]` (with `where = ["X"]`) entries.
    Closes #1477. No pyproject declares none, which is an answer. A pyproject
    that exists and cannot be read or parsed raises ``CompletenessCannotCheck``
    (#3585); it used to return (), so a src layout went unseen.
    """
    pyproject = repo_root / "pyproject.toml"
    if not pyproject.exists():
        return ()
    data = _read_pyproject(pyproject, "the source roots it declares")
    roots: list[str] = []
    poetry_packages = (
        data.get("tool", {}).get("poetry", {}).get("packages", [])
    )
    if isinstance(poetry_packages, list):
        for pkg in poetry_packages:
            if isinstance(pkg, dict):
                src = pkg.get("from")
                if isinstance(src, str) and src:
                    roots.append(src)
    setuptools_where = (
        data.get("tool", {}).get("setuptools", {})
            .get("packages", {}).get("find", {}).get("where", [])
    )
    if isinstance(setuptools_where, list):
        for w in setuptools_where:
            if isinstance(w, str) and w:
                roots.append(w)
    return tuple(roots)


def _candidate_exists_under_source_roots(
    candidate: Path, repo_root: Path
) -> bool:
    """Probe `repo_root / {prefix} / candidate` for common source-root prefixes
    plus any prefixes discovered from `pyproject.toml`. Closes #1461, #1477.
    """
    discovered = _discover_pyproject_source_roots(repo_root)
    all_prefixes = _SOURCE_ROOT_PREFIXES + discovered
    for prefix in all_prefixes:
        probe = (repo_root / prefix / candidate) if prefix else (repo_root / candidate)
        if probe.exists():
            return True
    return False


def _module_candidates(module_path: str) -> list[Path]:
    """The files that ARE module `a.b`: `a/b.py` or `a/b/__init__.py` (#3754).

    Both import shapes the check reads, `from X import ...` and `import X`,
    name a module in X, so only X itself can satisfy them. #842 also accepted
    X's parent (`a.py`, `a/__init__.py`) on the reading "from a.b import c --
    c might be a name inside a.b.py", but the module path captured there is
    `a.b`, which the two forms below already cover; the parent forms only let
    any `pkg.<anything>` pass. boostgauge #2 run-issue2-024542 imported
    `boostgauge.renderer`, which exists nowhere, and it passed on
    `boostgauge/__init__.py`.
    """
    parts = [p for p in module_path.split(".") if p]
    if not parts:
        return []
    return [Path(*parts).with_suffix(".py"), Path(*parts) / "__init__.py"]


def _import_resolves(
    module_path: str, repo_root: Path, new_file_paths: set[str]
) -> bool:
    """Check if an import resolves to an existing file or a new file in the spec.

    Recognizes both flat-layout (`chiron/provenance.py` at repo root) and
    src-layout (`src/chiron/provenance.py`). Closes #1461.

    Filters empty segments from the dotted path before constructing
    candidate file paths. A leading dot (`from . import X` → `module_path="."`)
    or doubled dot (`foo..bar`) would otherwise produce `Path("")` which
    pathlib treats as `Path(".")`, and `.with_suffix(".py")` raises
    ValueError on a path with no name. Closes #1513.
    """
    candidates = _module_candidates(module_path)
    if not candidates:
        return False

    for candidate in candidates:
        if _candidate_exists_under_source_roots(candidate, repo_root):
            return True
        if _candidate_matches_new_file(candidate, new_file_paths):
            return True

    return False


def _resolves_on_base(
    module_path: str, repo_root: Path, base_ref_name: str
) -> bool:
    """Mirror of `_import_resolves` against the run's base ref (#2667).

    Same candidate set (the module and package forms, `_module_candidates`),
    same source-root prefixes — probed with `git cat-file -e` instead of the
    filesystem, because the checkout is the default branch and mid-arc the
    base carries files the checkout does not.
    """
    candidates = _module_candidates(module_path)
    if not candidates:
        return False
    prefixes = _SOURCE_ROOT_PREFIXES + _discover_pyproject_source_roots(repo_root)
    for candidate in candidates:
        for prefix in prefixes:
            rel = (Path(prefix) / candidate) if prefix else candidate
            if exists_on_base(repo_root, base_ref_name, rel.as_posix()):
                return True
    return False


# Common stdlib top-level module names (subset for fast rejection)
def _pyproject_declared_package(repo_root: Path) -> set[str]:
    """Package names the repo DECLARES it ships (#2412).

    The authoritative signal, and the one that needs no filesystem heuristic:
    `[tool.poetry.packages].include`, `[project].name` and `[tool.poetry].name`
    all name the package the repo is. A distribution name uses dashes where the
    import name uses underscores, so both spellings are returned.

    No pyproject declares nothing. One that exists and cannot be read or
    parsed raises ``CompletenessCannotCheck`` (#3585); it used to return an
    empty set, so the repo's own package was judged as foreign.
    """
    pyproject = repo_root / "pyproject.toml"
    if not pyproject.exists():
        return set()
    data = _read_pyproject(pyproject, "the package it declares")

    names: set[str] = set()

    def _add(value: object) -> None:
        if isinstance(value, str) and value:
            names.add(value)
            names.add(value.replace("-", "_"))

    tool = data.get("tool", {}) if isinstance(data.get("tool"), dict) else {}
    poetry = tool.get("poetry", {}) if isinstance(tool.get("poetry"), dict) else {}
    _add(poetry.get("name"))
    project = data.get("project", {}) if isinstance(data.get("project"), dict) else {}
    _add(project.get("name"))

    packages = poetry.get("packages", [])
    if isinstance(packages, list):
        for pkg in packages:
            if isinstance(pkg, dict):
                _add(pkg.get("include"))
    return names


def _first_party_tops(repo_root: Path) -> set[str]:
    """Top-level package names that belong to the target repo itself (#1901).

    A dotted import whose top level is one of these gets the strict
    exists-or-created-by-this-spec rule (#842); anything else is
    third-party and validates against the target environment instead.
    Covers flat layout (pkg at repo root) and src layout.

    #2412: recognising a package ONLY by `__init__.py` made a mid-build repo
    blind to itself. Measured on boostgauge 2026-08-15: `src/boostgauge/`
    existed, `src/boostgauge/__init__.py` did not, and this returned the empty
    set -- so `boostgauge.gauge.nonexistent()` cleared instead of flagging,
    which is the #1527 founding true positive. Greenfield repos are the
    population this campaign runs against, so "no `__init__.py` yet" is the
    normal early state rather than an anomaly.

    Widening is not free in the other direction: a first-party top gets the
    STRICTER exists-or-created-by-this-spec rule, and over-strictness is what
    killed five rolls of the receiver-resolution class. So each signal is
    narrow on its own terms rather than "any directory with a .py in it":

      1. `__init__.py` present -- the original, unchanged;
      2. the name the repo DECLARES in pyproject.toml -- authoritative, no
         heuristic;
      3. a directory under `src/` -- in a src layout its children ARE the
         packages by definition, which is not true of the repo root, where
         `tests/`, `scripts/` and `docs/` all sit beside the package.

    Signal 3 is deliberately not applied at the repo root. A flat-layout
    mid-build repo is covered by signal 2 instead.

    A root or ``src/`` that is not a directory holds no packages, which is an
    answer. One that cannot be listed, and a pyproject that cannot be read,
    raise ``CompletenessCannotCheck`` (#3585); they used to be skipped, so a
    package the repo owns could be judged as foreign.
    """
    tops: set[str] = set()
    for base in (repo_root, repo_root / "src"):
        if not base.is_dir():
            continue
        try:
            for child in base.iterdir():
                if not child.is_dir():
                    continue
                if (child / "__init__.py").is_file():
                    tops.add(child.name)
                elif base.name == "src" and any(child.glob("*.py")):
                    tops.add(child.name)
        except OSError as exc:
            raise CompletenessCannotCheck(
                f"cannot list {base} to find the target repo's own packages: "
                f"{type(exc).__name__}: {exc}"
            ) from exc

    tops |= _pyproject_declared_package(repo_root)
    return tops


def _target_env_python(repo_root: Path) -> str:
    """Absolute python path of the TARGET repo's poetry venv.

    Asks poetry for the env path explicitly instead of `poetry run python`
    — poetry silently falls through to PATH when no venv exists (#1904),
    which would answer the probe from the WRONG environment.

    Raises ``CompletenessCannotCheck`` when poetry cannot run, exits non-zero
    (its stderr is quoted), or names an env that holds no python (#3585). Each
    used to return None, which the probe read as "cannot validate" and every
    caller passed over.

    #4495: asked with the workflow's own virtualenv shed. Inherited, it made
    poetry answer with AssemblyZero's environment on every real run, and this
    docstring's "WRONG environment" was what came back.
    """
    try:
        proc = subprocess.run(
            ["poetry", "env", "info", "--path"],
            cwd=str(repo_root),
            env=hook_environment(),
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CompletenessCannotCheck(
            f"cannot ask poetry for {repo_root}'s environment: "
            f"{type(exc).__name__}: {exc}"
        ) from exc
    if proc.returncode != 0:
        raise CompletenessCannotCheck(
            f"`poetry env info --path` in {repo_root} exited {proc.returncode}: "
            f"{proc.stderr.strip() or '(no stderr)'}"
        )
    reported = proc.stdout.strip()
    if not reported:
        raise CompletenessCannotCheck(
            f"`poetry env info --path` in {repo_root} printed no environment"
        )
    env_path = Path(reported)
    for candidate in (env_path / "Scripts" / "python.exe", env_path / "bin" / "python"):
        if candidate.is_file():
            return str(candidate)
    raise CompletenessCannotCheck(
        f"poetry names {env_path} as {repo_root}'s environment, which holds no "
        f"python (looked for Scripts/python.exe and bin/python)"
    )


def _probe_target_env(repo_root: Path, tops: list[str]) -> dict[str, bool]:
    """One batched find_spec probe inside the target repo's venv (#1901).

    Returns {top_level: importable}. A wrong-environment verdict is worse
    than no verdict (#1904), so when the environment cannot answer (no venv,
    a failed or timed-out probe, output that is not a JSON object) this raises
    ``CompletenessCannotCheck`` with the return code and stderr (#3585). It
    used to return None, and every caller passed the imports it could not
    check.
    """
    if not tops:
        return {}
    python = _target_env_python(repo_root)
    script = (
        "import importlib.util, json, sys; "
        "print(json.dumps({n: importlib.util.find_spec(n) is not None "
        "for n in sys.argv[1:]}))"
    )
    where = f"the import probe in {repo_root}'s environment ({python})"
    try:
        proc = subprocess.run(
            [python, "-c", script, *tops],
            cwd=str(repo_root),
            env=hook_environment(),
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CompletenessCannotCheck(
            f"{where} could not run: {type(exc).__name__}: {exc}"
        ) from exc
    output = proc.stdout.strip()
    if proc.returncode != 0 or not output:
        raise CompletenessCannotCheck(
            f"{where} exited {proc.returncode} with "
            f"{'output' if output else 'no output'}: "
            f"{proc.stderr.strip() or '(no stderr)'}"
        )
    last = output.splitlines()[-1]
    try:
        result = json.loads(last)
    except ValueError as exc:
        raise CompletenessCannotCheck(
            f"{where} printed {last[:200]!r}, which is not JSON: {exc}"
        ) from exc
    if not isinstance(result, dict):
        raise CompletenessCannotCheck(
            f"{where} printed {last[:200]!r}, which is not a JSON object"
        )
    return {str(k): bool(v) for k, v in result.items()}


_KNOWN_STDLIB_TOPS: frozenset[str] = frozenset({
    "abc", "argparse", "ast", "asyncio", "base64", "builtins", "collections",
    "contextlib", "copy", "csv", "dataclasses", "datetime", "decimal",
    "difflib", "email", "enum", "functools", "glob", "gzip", "hashlib",
    "hmac", "html", "http", "importlib", "inspect", "io", "itertools",
    "json", "logging", "math", "mimetypes", "multiprocessing", "operator",
    "os", "pathlib", "pickle", "platform", "pprint", "queue", "random",
    "re", "secrets", "shlex", "shutil", "signal", "socket", "sqlite3",
    "string", "struct", "subprocess", "sys", "tempfile", "textwrap",
    "threading", "time", "timeit", "tomllib", "traceback", "types",
    "typing", "unittest", "urllib", "uuid", "warnings", "xml", "zipfile",
})


# =============================================================================
# Utility
# =============================================================================


def review_is_engaged(state: ImplementationSpecState) -> bool:
    """Is the adversarial reviewer going to judge this draft? (#2540)

    True for this graph, and that is a fact about its routing rather than an
    assumption: `route_after_validation` sends a passing draft to N5 directly,
    or to N4's human gate, which routes onward to N5 when the human approves.
    `test_check_classification.py::TestReviewIsReallyEngaged` reads both
    routers and pins those paths, so this cannot quietly become a lie.

    The one exit that reaches no reviewer is the human REJECTING the draft at
    N4, which ends the run. A demoted proxy goes unjudged there and nothing
    ships either, so the demotion costs nothing on that path.

    A state may say `review_engaged: False` explicitly, for a future graph that
    runs these checks WITHOUT a reviewer. There, proxies re-arm and gate again,
    because the demotion's whole justification is that a better judge is about
    to look at the same dimension. Absent that judge, a weak check is better
    than none.
    """
    declared = state.get("review_engaged")
    if declared is None:
        return True
    return bool(declared)


def _demote_proxies(
    check: CompletenessCheck, review_engaged: bool
) -> CompletenessCheck:
    """A failed proxy-heuristic reports instead of blocking (#2540).

    Only a FAILED check is touched, and only a declared proxy. A passing check
    is returned unchanged so the pass/na accounting downstream is unaffected,
    and an unclassified check keeps its authority -- the exhaustiveness lint,
    not a silent demotion, is what catches a check nobody classified.
    """
    if check["passed"] or not review_engaged:
        return check
    if not is_proxy(check["check_name"]):
        return check
    print(f"    [ADVISORY] {check['details']}")
    return CompletenessCheck(
        check_name=check["check_name"],
        passed=True,
        details=advisory_details(check["details"]),
    )


def _log_check(check: CompletenessCheck) -> None:
    """Log a single check result.

    Args:
        check: CompletenessCheck to log.
    """
    # #1870: a check with nothing to check is not a pass. Saying so keeps the
    # console honest about how much of the spec was actually verified.
    if not check["passed"]:
        status = "FAIL"
    elif "not applicable" in check["details"].lower():
        status = "N/A "
    else:
        status = "PASS"
    name = check["check_name"]
    print(f"    [{status}] {name}")