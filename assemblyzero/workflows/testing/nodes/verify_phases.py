"""N3 and N5: Verify Red/Green Phase nodes for TDD Testing Workflow.

N3 (verify_red_phase): Verify all tests fail before implementation
N5 (verify_green_phase): Verify all tests pass, and that they reach the lines
the run added or changed (#4436; ADR 0207)

Issue #292: Added pytest exit code routing. Exit codes 4/5 (syntax/collection
errors) route back to N2_scaffold_tests instead of endlessly looping through
N4_implement_code. Exit codes 2/3 (interrupt/internal error) stop the workflow.
"""

from assemblyzero.core.gate_registry import advised
from assemblyzero.utils.shell import run_command
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from assemblyzero.workflows.target_env import (
    TargetEnvironmentError,
    hook_environment,
    require_pytest,
)
from assemblyzero.workflows.testing.audit import (
    gate_log,
    get_repo_root,
    log_workflow_execution,
    next_file_number,
    parse_pytest_output,
    save_audit_file,
)
from assemblyzero.workflows.testing.changed_lines import (
    ChangedLineCoverage,
    changed_lines,
    describe_uncovered,
    is_code_under_test,
    judge_changed_lines,
    run_base_commit,
)
from assemblyzero.workflows.testing.checkpoints import CheckpointError, record_measurement
from assemblyzero.workflows.testing.circuit_breaker import check_circuit_breaker
from assemblyzero.workflows.testing.coverage_report import (
    FileLines,
    read_coverage,
    read_coverage_py_report,
)
from assemblyzero.workflows.testing.nodes.e2e_validation import _extract_failed_test_names
from assemblyzero.workflows.testing.nodes.implementation.decline_routing import (
    declines_outside_plan_text,
)
from assemblyzero.workflows.testing.nodes.implementation.keep_passing_tests import (
    align_spec_twins,
    passing_test_ids,
)
# `route_by_exit_code` is deliberately NOT imported here (#2671). It was, and
# was never called: the exit-code branching that actually runs is inline below
# on these same constants. Removing the import is the lint fix; the two
# implementations of one decision are #2690, which must not be resolved as a
# drive-by -- adopting the router would change routing on the path Phase 2 is
# rolling through, and the mapping diff has not been measured.
from assemblyzero.workflows.testing.exit_code_router import (
    EXIT_INTERRUPTED,
    EXIT_INTERNALERROR,
    EXIT_USAGEERROR,
    EXIT_NOTESTSCOLLECTED,
    describe_exit_code,
    describe_run_outcome,
)
from assemblyzero.workflows.testing.framework_detector import (
    CoverageType,
    TestFramework,
    source_extensions,
)
from assemblyzero.workflows.testing.framework_ownership import (
    RunFramework,
    TestFileOwnershipError,
    inside,
    judges_source,
    measures_lines,
    owner_of,
    run_frameworks,
    scenarios_for_framework,
)
from assemblyzero.workflows.testing.nodes.validate_tests_mechanical import (
    DETERMINISTIC_FAILURE,
    count_stub_tests,
)
from assemblyzero.workflows.testing.runner_registry import get_runner, resolve_framework
from assemblyzero.workflows.testing.runners.base_runner import (
    CoverageReportError,
    RunnerError,
)
from assemblyzero.workflows.testing.state import (
    DEFAULT_MAX_ITERATIONS,
    TestingWorkflowState,
)
from assemblyzero.workflows.testing.test_locations import try_resolve_vitest_locations


# Timeout for pytest execution
PYTEST_TIMEOUT_SECONDS = 300

# #2766: what `impl.red.import_errors` says about the run's fate now that it
# advises. The default sentence -- "Continuing; the budget decides" -- is
# true of a guard inside a bounded loop, and this one sits before the loop
# rather than inside it, so it says where the run actually goes instead.
RED_IMPORT_ADVISORY_CONTINUES = (
    "The red phase is satisfied by these errors either way; continuing to "
    "implementation, which is where this guard's own dead route pointed."
)

# Issue #498: Max chars for failure summary fed back to N4
# #2058: was 2000 -- roughly the first 16 lines of a 100-failure suite. With
# root-cause grouping in _build_failure_summary, 12000 comfortably holds every
# DISTINCT cause of even a large generated test plan.
MAX_FAILURE_SUMMARY_CHARS = 12000

# #2319: pytest truncates each `short test summary info` line to the terminal
# width. Captured through a pipe there is no terminal, so it assumes 80 columns
# and the ` - AssertionError: ...` half is cut off -- leaving the reviser a list
# of test names with no reason attached. Measured on boostgauge #7: identical
# command, identical config; at 80 columns every reason is gone, at 200 every
# reason is present. 200 clears a worktree-length path plus a typical assertion
# message without making pytest's separator rules absurdly wide.
#
# Where this bites, and why CI disagrees: pytest skips the trim entirely when
# it believes it is on CI (`_pytest/terminal.py`: `running_on_ci() or
# config.option.verbose >= 2`, keyed off CI / BUILD_NUMBER). GitHub Actions
# sets CI=true, so the defect does NOT reproduce there -- and the speedrun runs
# on the operator's workstation, where nothing sets it. The one environment
# that would have shown a green suite is the one the pipeline never runs in.
PYTEST_OUTPUT_COLUMNS = "200"

# #2320: how many distinct failure tracebacks to carry back. Tracebacks are the
# only part of pytest's output that states WHY a test failed in full -- they are
# not width-truncated -- and they were being captured and discarded.
MAX_TRACEBACK_BLOCKS = 8

#: #2337: marks a failure the same stage cannot fix by running again. Same
#: rule as #2298's MISSING_REQUIRED_INPUT, different cause: green-at-red on an
#: unchanged worktree is deterministic, and run-issue7-192332 retried it three
#: times in twelve seconds. The orchestrator's transience classifier keys off
#: this token, so retry behaviour follows from the failure's kind rather than
#: from prose a later reword could silently change.
#:
#: #2331 moved the definition down to validate_tests_mechanical, which now
#: writes a halt of the same kind and cannot import from here without a cycle.
#: It is imported at the top of this module and named here so every existing
#: import of it from verify_phases keeps working.
_ = DETERMINISTIC_FAILURE

# Issue #562: Critical skip keywords (aligned with tools/test-gate.py)
_CRITICAL_SKIP_KEYWORDS = ["security", "auth", "payment", "critical"]

# Regex for verbose pytest skip lines: "test_name SKIPPED"
_SKIP_PATTERN = re.compile(r"([\w/\\.\-]+::[\w\[\]\-]+)\s+SKIPPED")


class PhaseStepError(RuntimeError):
    """A step N3 or N5 depends on failed (ADR 0236, #3585).

    Raised after an ERROR line at the point of failure, naming what failed
    and why. The phase's entry point turns it into its halt
    (`_halt_phase_step_failed`), which `route_after_red` and
    `route_after_green` send to HALT, which alerts. These steps used to print
    "(non-fatal)" or a warning and go on, so a phase graded a run its own
    bookkeeping had not served."""


def _step_failed(node: str, message: str) -> PhaseStepError:
    """Say the failure at ERROR on stderr; return the error to raise."""
    print(f"    ERROR [{node}] {message}", file=sys.stderr, flush=True)
    return PhaseStepError(f"[{node}] {message}")


def _halt_phase_step_failed(
    node: str, output_key: str, error: PhaseStepError,
) -> dict[str, Any]:
    """The phase's halt when a step it depends on failed (#3585). Routed to
    HALT, which alerts the operator with the step and its cause."""
    message = (
        f"PHASE STEP FAILED: {error}. The phase stops here: going on would "
        f"grade a run that this step did not serve (ADR 0236)."
    )
    print(f"    [{node}] ERROR {message}", file=sys.stderr, flush=True)
    return {output_key: message, "next_node": "end", "error_message": message}


def _halts_on_a_failed_step(node: str, output_key: str):
    """Wrap a phase's entry point so a `PhaseStepError` from any step under
    it becomes the phase's halt rather than an exception out of the graph."""
    import functools

    def wrap(phase):
        @functools.wraps(phase)
        def guarded(state):
            try:
                return phase(state)
            except PhaseStepError as error:
                return _halt_phase_step_failed(node, output_key, error)
        return guarded
    return wrap


def _save_phase_output(state: TestingWorkflowState, node: str, name: str, output: str) -> int:
    """Write a phase's output into the run's audit directory; the file number.

    No ``audit_dir`` in the state is a caller that asked for no audit trail
    (N0 always names one, so only a direct call omits it): the state's
    ``file_counter`` stands and nothing is written. A named directory that is
    not there, or a write that fails, is a failure (#3585, ledger 0908 lines
    1293 and 2431): the phase's record of what it ran would be missing.
    """
    audit_dir_str = state.get("audit_dir", "")
    if not audit_dir_str:
        return state.get("file_counter", 0)
    audit_dir = Path(audit_dir_str)
    if not audit_dir.is_dir():
        raise _step_failed(
            node, f"the audit directory {audit_dir} is not there, so {name} cannot be written",
        )
    try:
        file_num = next_file_number(audit_dir)
        save_audit_file(audit_dir, file_num, name, output)
    except OSError as exc:
        raise _step_failed(
            node, f"{name} cannot be written into {audit_dir}: {type(exc).__name__}: {exc}",
        ) from exc
    return file_num


def _validate_skip_audit(output: str) -> dict[str, Any]:
    """Post-run validation of skipped tests (Issue #562).

    Parses pytest verbose output for SKIPPED tests, checks for critical
    keywords. Returns audit info for state tracking and logging.

    Args:
        output: Combined stdout+stderr from pytest.

    Returns:
        Dict with skip_count, critical_count, critical_tests, gate_passed.
    """
    skipped_names = _SKIP_PATTERN.findall(output)
    if not skipped_names:
        return {
            "skip_count": 0,
            "critical_count": 0,
            "critical_tests": [],
            "gate_passed": True,
        }

    critical = []
    for name in skipped_names:
        name_lower = name.lower()
        if any(kw in name_lower for kw in _CRITICAL_SKIP_KEYWORDS):
            critical.append(name)

    return {
        "skip_count": len(skipped_names),
        "critical_count": len(critical),
        "critical_tests": critical,
        "gate_passed": len(critical) == 0,
    }


def _build_failure_summary(output: str) -> str:
    """Extract a concise failure summary from pytest output.

    Issue #498: Instead of feeding N4 the entire pytest output, extract
    only the "short test summary info" section which contains test names
    and one-line error messages. This tells N4 exactly what to fix.

    Args:
        output: Combined stdout + stderr from pytest.

    Returns:
        Concise failure summary, truncated to MAX_FAILURE_SUMMARY_CHARS.
        Empty string if no failures found.
    """
    import re

    lines = output.split("\n")
    summary_lines: list[str] = []

    # Extract "short test summary info" section
    in_summary = False
    for line in lines:
        if "short test summary info" in line:
            in_summary = True
            continue
        if in_summary:
            # Section ends at the next separator line (====)
            if line.startswith("=" * 10):
                # Capture the final summary (e.g., "2 failed, 1 passed in 0.15s")
                summary_lines.append(line.strip("= \n"))
                break
            if line.strip():
                summary_lines.append(line.strip())

    if not summary_lines:
        # Fallback: extract FAILED lines from anywhere in output
        for line in lines:
            if re.match(r"FAILED\s+", line):
                summary_lines.append(line.strip())

    if not summary_lines:
        return ""

    # #2058: group by root cause before spending the budget. Three consecutive
    # runs of boostgauge #2 rewrote all 7 files and landed on an identical pass
    # count -- N4 was revising against the first ~16 of 100+ failure lines the
    # 2000-char cap let through, blind to the rest. 41 tests failing on one
    # TypeError are ONE fact; grouping says so in one line and leaves budget
    # for every other distinct cause.
    grouped: dict[str, list[str]] = {}
    ungrouped: list[str] = []
    for line in summary_lines:
        m = re.match(r"FAILED\s+(\S+?)(?:\s+-\s+(.*))?$", line)
        if m and m.group(2):
            grouped.setdefault(m.group(2).strip(), []).append(m.group(1))
        else:
            ungrouped.append(line)

    if grouped:
        blocks: list[str] = []
        for reason, tests in sorted(
            grouped.items(), key=lambda kv: len(kv[1]), reverse=True
        ):
            shown = ", ".join(tests[:3])
            more = f" (and {len(tests) - 3} more)" if len(tests) > 3 else ""
            blocks.append(f"{len(tests)} test(s): {reason}\n    e.g. {shown}{more}")
        blocks.extend(ungrouped)
        result = "\n".join(blocks)
    else:
        result = "\n".join(summary_lines)

    # #2320: the short summary says WHICH tests failed. The tracebacks say WHY,
    # and run_pytest already asks for them with --tb=short. Reading only the
    # summary section threw the diagnosis away: on boostgauge #7 the discarded
    # block held `assert False` on the source line, which identified the tests
    # as unconditional stubs. The reviser instead saw 36 bare names and made a
    # six-line cosmetic edit, because nothing it was shown was actionable.
    tracebacks = _extract_traceback_blocks(output)
    if tracebacks:
        result = f"{result}\n\nFailure detail (source line and error):\n{tracebacks}"

    if len(result) > MAX_FAILURE_SUMMARY_CHARS:
        result = result[:MAX_FAILURE_SUMMARY_CHARS] + "\n... (truncated)"
    return result


#: A pytest `--tb=short` frame: `path/to/file.py:116: in some_function`.
#: Matched on the stripped line, so indentation and Windows backslashes are
#: both fine (#2851).
_TRACEBACK_FRAME = re.compile(r"^\S+?\.py:\d+: in \S+")


_FRAME_LINE_RE = re.compile(r"^(?P<path>[^\s:]+\.py):(?P<line>\d+): in (?P<where>\S+)\s*$")
_CIRCULAR_MARKERS = ("partially initialized module", "circular import")
# #2922: the name and module of a circular-import error line, which reads
# `cannot import name 'X' from partially initialized module 'M'`.
_CIRCULAR_IMPORT_NAME_RE = re.compile(
    r"cannot import name ['\"](?P<name>[\w.]+)['\"] from "
    r"(?:partially initialized module )?['\"](?P<module>[\w.]+)['\"]"
)


def collection_error_blocks(output: str) -> str:
    """The cause of each collection error in pytest's ERRORS section, as blocks
    the implementer can attribute (#2914).

    run-issue4-135112: the first green pass of boostgauge #4, and the full-suite
    check found `Interrupted: 2 errors during collection`. What N4 was handed
    was the short summary's `ERROR tests/integration/...` -- a file name and
    nothing under it -- so attribution matched the test files and windows.py
    (the importer), and the file that closes the cycle, collector.py:114,
    was left alone. The ERRORS section had the whole chain.

    Each distinct error becomes one block: the frames from the first source
    frame onward (the importing test file's own frame is omitted, since the
    fix is never there), the `E` lines, and for a circular import a sentence
    naming the innermost source frame as the import to move. One block per
    distinct error line, however many test files tripped over it.
    """
    match = re.search(
        r"^=+ ERRORS =+$(?P<body>.*?)(?=^=+ (?:short test summary|warnings summary|"
        r"FAILURES|[\w ]*coverage)|\Z)",
        output or "", re.MULTILINE | re.DOTALL,
    )
    if not match:
        return ""
    blocks: list[str] = []
    seen: set[str] = set()
    for section in re.split(r"^_+ ERROR collecting \S+ _+$", match.group("body"), flags=re.MULTILINE)[1:]:
        lines = section.splitlines()
        frames: list[str] = []
        errors: list[str] = []
        innermost: tuple[str, str] | None = None
        i = 0
        while i < len(lines):
            frame = _FRAME_LINE_RE.match(lines[i].strip())
            if frame:
                path = frame.group("path").replace("\\", "/")
                is_test = path.startswith("tests/") or path.startswith("test/") or "/tests/" in path
                if not is_test:
                    frames.append(lines[i].rstrip())
                    if i + 1 < len(lines) and not _FRAME_LINE_RE.match(lines[i + 1].strip()) and not lines[i + 1].startswith("E "):
                        frames.append(lines[i + 1].rstrip())
                    innermost = (path, frame.group("line"))
                i += 1
                continue
            if lines[i].startswith("E "):
                errors.append(lines[i].rstrip())
            i += 1
        if not errors:
            continue
        key = "\n".join(errors)
        if key in seen:
            continue
        seen.add(key)
        circular = any(marker in key for marker in _CIRCULAR_MARKERS)
        if circular and innermost:
            # #2922: the import at the innermost frame is, on the shape this
            # was built for, a RE-EXPORT the tests depend on -- "move it
            # inside a function" removed the name and the spec suite died.
            # State the constraint and the one repair that satisfies it.
            imported = _CIRCULAR_IMPORT_NAME_RE.search(key)
            name = imported.group("name") if imported else "the name"
            source_module = imported.group("module") if imported else "the other module"
            heading = (
                f"Collection failed with a circular import (#2914, #2922): "
                f"{innermost[0]}:{innermost[1]} imports `{name}` from "
                f"{source_module} at module level, and {source_module} imports "
                f"this file back at module level, so whichever loads first, "
                f"the other fails. `{name}` must stay importable from this "
                f"module -- tests import it from here -- so do NOT remove or "
                f"move that import. Replace it with a lazy re-export: a "
                f"module-level `def __getattr__(attr):` that imports `{name}` "
                f"from {source_module} on first access and raises "
                f"AttributeError for any other attr. Only {innermost[0]} "
                f"changes; every other file named here answers NO-EDIT."
            )
        elif innermost:
            heading = (
                f"Collection failed (#2914): the test suite could not be imported; "
                f"the failing import is at {innermost[0]}:{innermost[1]}."
            )
        else:
            heading = "Collection failed (#2914): the test suite could not be imported."
        blocks.append("\n".join([heading, *frames, *errors]))
    return "\n\n".join(blocks)


def _extract_traceback_blocks(output: str) -> str:
    """Pull distinct failure tracebacks out of pytest's FAILURES section.

    #2320: returns the failing source line and the `E ...` error lines for up
    to MAX_TRACEBACK_BLOCKS DISTINCT failures. Blocks whose error lines are
    identical are collapsed with a count, because N tests failing on one cause
    is one fact and repeating it N times only spends the budget.

    Unlike the short-summary line, traceback content is not truncated to the
    terminal width, so this is informative regardless of #2319's environment
    fix -- the two repairs are independent on purpose.
    """
    import re

    failures_match = re.search(
        r"^=+ FAILURES =+$(.*?)(?=^=+ (?:short test summary|warnings summary|"
        r"ERRORS|[\w ]*coverage)|\Z)",
        output,
        re.MULTILINE | re.DOTALL,
    )
    if not failures_match:
        return ""

    section = failures_match.group(1)
    # Blocks are introduced by a centred `____ test_name ____` rule.
    parts = re.split(r"^_+ (.+?) _+$", section, flags=re.MULTILINE)
    if len(parts) < 3:
        return ""

    seen: dict[str, dict[str, Any]] = {}
    # parts alternates: [preamble, name, body, name, body, ...]
    for i in range(1, len(parts) - 1, 2):
        name = parts[i].strip()
        body = parts[i + 1]

        error_lines = [
            line.rstrip() for line in body.splitlines()
            if line.startswith("E ")
        ]
        if not error_lines:
            continue

        # The innermost frame before the errors names the file that raised,
        # and the line after it is the source line -- the two most useful
        # lines in the block. #2851: this used to keep "the last non-blank
        # line before E", which on Python 3.11+ is the caret underline
        # (`    ^^^^^^^`), not the code, and it never kept the frame at all.
        # So the reviser was shown carets, and the edit-script attribution
        # downstream never saw `src\boostgauge\collector.py:116: in
        # _is_unleashed_session` -- the one line that says which file owns
        # the failure -- and handed every file the whole corpus.
        frame_line = ""
        source_line = ""
        pre_error = []
        for line in body.splitlines():
            if line.startswith("E "):
                break
            pre_error.append(line)
        for idx, line in enumerate(pre_error):
            if _TRACEBACK_FRAME.match(line.strip()):
                frame_line = line.strip().replace("\\", "/")
                # The source line follows its frame; skip a caret underline.
                source_line = ""
                for following in pre_error[idx + 1:]:
                    stripped = following.strip()
                    if not stripped or set(stripped) <= {"^", "~"}:
                        continue
                    if _TRACEBACK_FRAME.match(stripped):
                        break
                    source_line = stripped
                    break
        if not frame_line:
            # Pre-3.11 shape, or a frame-less block: the old rule, minus the
            # caret case it could never have hit.
            for line in pre_error:
                stripped = line.strip()
                if stripped and not set(stripped) <= {"^", "~"}:
                    source_line = stripped

        signature = "\n".join(error_lines)
        if signature in seen:
            seen[signature]["tests"].append(name)
            continue
        seen[signature] = {
            "tests": [name],
            "frame": frame_line,
            "source": source_line,
            "errors": error_lines,
        }

    if not seen:
        return ""

    blocks: list[str] = []
    for entry in list(seen.values())[:MAX_TRACEBACK_BLOCKS]:
        tests = entry["tests"]
        header = tests[0]
        if len(tests) > 1:
            header = f"{tests[0]} (and {len(tests) - 1} more with the same error)"
        lines = [header]
        if entry.get("frame"):
            lines.append(f"    {entry['frame']}")
        if entry["source"]:
            lines.append(f"    {entry['source']}")
        lines.extend(f"    {e}" for e in entry["errors"])
        blocks.append("\n".join(lines))

    if len(seen) > MAX_TRACEBACK_BLOCKS:
        blocks.append(
            f"... {len(seen) - MAX_TRACEBACK_BLOCKS} further distinct "
            f"failure cause(s) not shown"
        )
    return "\n\n".join(blocks)


def _classify_import_errors(
    output: str, expected_module_paths: list[str]
) -> tuple[int, int, list[str]]:
    """Classify ImportErrors in pytest output as expected or unexpected.

    Issue #842: In TDD red phase, ImportError on the module-under-test is
    expected (it doesn't exist yet). But ImportError on other modules means
    the generated code has hallucinated imports (e.g., assemblyzero.core.metrics).

    Args:
        output: Combined stdout + stderr from pytest.
        expected_module_paths: File paths of modules being implemented
            (e.g., ["assemblyzero/utils/foo.py"]). Converted to dotted
            module names for matching.

    Returns:
        Tuple of (expected_count, unexpected_count, unexpected_module_names).
    """
    # Convert file paths to dotted module names for matching
    # e.g., "assemblyzero/utils/foo.py" -> "assemblyzero.utils.foo"
    # Closes #1492: also strip common source-root prefixes so src-layout
    # repos (src/chiron/provenance.py -> chiron.provenance per Python
    # import resolution) match the names pytest actually reports.
    # Aligned with #1477's source-root list in implementation_spec.
    _SOURCE_ROOT_DOTTED = ("src.", "lib.", "source.", "python.", "apps.")
    expected_dotted: set[str] = set()
    for path in expected_module_paths:
        dotted = path.replace("/", ".").replace("\\", ".")
        if dotted.endswith(".py"):
            dotted = dotted[:-3]
        # Add raw form (flat-layout repos)
        expected_dotted.add(dotted)
        # Also add the source-root-stripped form (src-layout, lib-layout, etc.)
        for prefix in _SOURCE_ROOT_DOTTED:
            if dotted.startswith(prefix):
                expected_dotted.add(dotted[len(prefix):])
        # And each parent package of every form recorded so far so that
        # "from assemblyzero.utils import foo" matches as expected.
        for form in list(expected_dotted):
            parts = form.split(".")
            for i in range(1, len(parts)):
                expected_dotted.add(".".join(parts[:i]))

    # Parse ModuleNotFoundError / ImportError from pytest output
    # Patterns: "ModuleNotFoundError: No module named 'X'"
    #           "ImportError: cannot import name 'Y' from 'X'"
    import_error_pattern = re.compile(
        r"(?:ModuleNotFoundError|ImportError):\s*(?:No module named\s+['\"]([^'\"]+)['\"]"
        r"|cannot import name\s+['\"]?\w+['\"]?\s+from\s+['\"]([^'\"]+)['\"])"
    )

    expected_count = 0
    unexpected_count = 0
    unexpected_modules: list[str] = []
    seen_modules: set[str] = set()

    for match in import_error_pattern.finditer(output):
        module_name = match.group(1) or match.group(2)
        if not module_name or module_name in seen_modules:
            continue
        seen_modules.add(module_name)

        # Check if this module is one we expect to be missing
        is_expected = any(
            module_name == exp or module_name.startswith(exp + ".")
            or exp.startswith(module_name + ".")
            for exp in expected_dotted
        )

        if is_expected:
            expected_count += 1
        else:
            unexpected_count += 1
            unexpected_modules.append(module_name)

    return expected_count, unexpected_count, unexpected_modules


# Closes #1502: src-layout repos store importable packages under a
# source-root prefix dir which is NOT itself a package. The earlier
# is_package check only looked at top_level/__init__.py; for src-layout
# that returned False and the function fell back to file-path form,
# which pytest-cov measured as 0.0% (it expects module names or
# discoverable directories, not file paths inside a nested layout).
# Mirrors #1477's source-root list.
_COV_SOURCE_ROOT_PREFIXES: tuple[str, ...] = (
    "src", "lib", "source", "python", "apps",
)


def _is_python_package_dir(d: Path) -> bool:
    """True if `d` is a Python package — regular (`__init__.py`), PEP 420
    namespace (holds `.py` files), or a namespace whose modules all live in
    SUBPACKAGES (#2636).

    The third case is what broke boostgauge #331. The check used to ask only
    whether `d` held a `.py` file at its own top level:

        return any(f.suffix == ".py" for f in d.iterdir() if f.is_file())

    `src/boostgauge/` held exactly one entry — the directory `skins/` — so
    `is_file()` filtered it out, the answer was False, and
    `_path_to_cov_target` fell through to its file-path form, which measures
    nothing. A package whose modules all live one level deeper answered "not
    a package".

    State-sensitive, not a code regression: the same function returned module
    form on 08-26, when that worktree still carried `src/boostgauge/__init__.py`
    and several sibling modules. Nothing in the derivation changed between the
    runs; the tree did.

    A directory it cannot read raises PhaseStepError (#3585, ledger 0908 line
    594): it used to answer "not a package", and the coverage target then
    fell through to a directory form that may measure the wrong scope. A path
    that is not a directory is still "not a package".
    """
    try:
        if not d.is_dir():
            return False
        if (d / "__init__.py").exists():
            return True
        entries = list(d.iterdir())
        if any(f.suffix == ".py" for f in entries if f.is_file()):
            return True
        # A directory of directories is still a package root when one of them
        # is itself a package. Bounded to a single level deliberately: this
        # answers "is `d` importable as a package", and an unbounded walk would
        # call any directory with a stray .py file anywhere beneath it one.
        return any(
            sub.is_dir()
            and (
                (sub / "__init__.py").exists()
                or any(f.suffix == ".py" for f in sub.iterdir() if f.is_file())
            )
            for sub in entries
        )
    except OSError as exc:
        raise _step_failed(
            "N5",
            f"cannot read {d} to decide whether it is a package, so its coverage "
            f"target is unknown: {type(exc).__name__}: {exc}",
        ) from exc


def _path_to_cov_target(rel_path: str | Path, repo_root: Path | None) -> str:
    """Convert a relative file path to the correct --cov target.

    For Python packages (top-level dir has ``__init__.py``), returns dotted
    module format (e.g., ``assemblyzero.utils.file_type``).
    For src-layout packages (``src/<pkg>/...``), strips the source-root
    prefix and returns the dotted module form (Closes #1502). The nested
    package may be a regular or PEP 420 namespace package (Closes #1506).
    For standalone scripts (no ``__init__.py``, e.g., ``tools/``), returns
    the file path so pytest-cov measures the right file.
    """
    rel = Path(rel_path)
    top_level = rel.parts[0] if rel.parts else None

    # Flat-layout package: repo_root/<top>/__init__.py exists.
    is_flat_package = bool(
        top_level
        and repo_root
        and (repo_root / top_level / "__init__.py").exists()
    )

    # src-layout package: top_level is a source-root prefix and the
    # immediately-nested dir is a package. Accept BOTH regular packages
    # (have __init__.py) and PEP 420 namespace packages (no __init__.py
    # but the dir contains .py files). Without this, namespace-package
    # src-layouts fall through to file-path form and pytest-cov reports
    # 0% coverage (Closes #1506).
    is_src_layout_package = bool(
        top_level
        and top_level in _COV_SOURCE_ROOT_PREFIXES
        and len(rel.parts) > 1
        and repo_root is not None
        and _is_python_package_dir(repo_root / top_level / rel.parts[1])
    )

    rel_str = str(rel)
    if rel_str.endswith(".py"):
        rel_str = rel_str[:-3]

    if is_flat_package or is_src_layout_package:
        module = rel_str.replace("/", ".").replace("\\", ".")
        # Strip a known source-root prefix (Issue #387 / #1502).
        for prefix in _COV_SOURCE_ROOT_PREFIXES:
            if module.startswith(prefix + "."):
                module = module[len(prefix) + 1:]
                break
        return module

    # #2636: NEVER a path ending in `.py`. `--cov` takes a module name or a
    # directory; a file path is treated as a module name, is never imported,
    # and collects nothing at all -- coverage warns `module-not-imported`,
    # then `no-data-collected`, and pytest-cov emits no report. The target file
    # is then ABSENT from the report rather than present at 0%, which is what
    # N5 renders as "0.0%" while N4c finds no uncovered lines to name (#2637).
    #
    # Measured, with PYTHONPATH pointing at the very directory holding the
    # measured file, so the import resolved to exactly it:
    #
    #     --cov=src/pkg/mod.py  -> "Module src/pkg/mod.py was never imported"
    #     --cov=pkg.mod         -> src\pkg\mod.py   7   0   100%
    #
    # The same is true of the standalone-script case this branch was written
    # for (#475): `--cov=tools/thing.py` collects nothing, while `--cov=tools`
    # and `--cov=thing` both measure it. So the fallback degrades to the
    # containing DIRECTORY, which pytest-cov does accept and does report.
    # Normalise separators BEFORE splitting. On POSIX a backslash is an
    # ordinary filename character, so `Path("tools\\x.py").parent` is `.` and
    # the stem keeps the backslash -- the target then differs by platform for
    # the same input. Caught by CI on Linux while Windows passed.
    normalised = str(rel).replace("\\", "/")
    if normalised.endswith(".py"):
        normalised = normalised[:-3]
    head, sep, _tail = normalised.rpartition("/")
    if sep and head:
        return head
    # A script at the repo root has no directory to fall back to; its own stem
    # is the importable module name.
    return normalised


def _pytest_env() -> dict[str, str]:
    """Environment for a captured pytest run (#2319).

    Sets COLUMNS so pytest does not truncate its short-summary lines to the
    80-column default it assumes when stdout is a pipe. Without this the
    ` - AssertionError: ...` half of every FAILED line is cut, the reviser
    receives test names with no reasons, and the #2058 root-cause grouping
    cannot fire because its regex needs the reason it never receives.

    The target's environment, never the workflow's (#4490): `hook_environment`
    drops AssemblyZero's virtualenv, which poetry would otherwise take as
    already active, so the run tested in AssemblyZero's dependencies. The rest
    is inherited, for the repo-specific variables a run needs.
    """
    env = hook_environment()
    env["COLUMNS"] = PYTEST_OUTPUT_COLUMNS
    return env


def _summarize_collection_failure(output: str) -> str:
    """The last exception line of a zero-collection run, for the halt (#2546).

    A collection death prints a traceback and collects nothing; the final
    ``SomethingError: ...`` line is the fact a repair needs (the live case:
    ``ValueError: option names {'--generate-baselines'} already added``).
    Purely mechanical; an output with no such line returns "" and the caller
    says so rather than inventing one.
    """
    lines = [line.strip() for line in (output or "").splitlines() if line.strip()]
    exception_lines = [
        line for line in lines
        if re.match(r"(?:E\s+)?[\w.]*(?:Error|Exception)\b\s*:", line)
    ]
    if exception_lines:
        return exception_lines[-1][:300]
    error_lines = [line for line in lines if "error" in line.lower()]
    return error_lines[-1][:300] if error_lines else ""


def run_pytest(
    test_files: list[str],
    coverage_module: str | list[str] | None = None,
    coverage_report: Path | str | None = None,
    repo_root: Path | None = None,
    continue_on_collection_errors: bool = False,
) -> dict:
    """Run pytest on the specified test files.

    Args:
        test_files: List of test file paths.
        coverage_module: Module(s) to measure coverage for -- one ``--cov``
            per entry, and pytest-cov reports their union (#2710). A string
            is a one-entry list.
        coverage_report: Where to write coverage.py's JSON report, the
            per-line data the green phase judges changed lines by (#4436).
        repo_root: Repository root for running pytest.
        continue_on_collection_errors: #2893 -- run the files that collect
            when one does not, so a single broken import does not silence
            the rest of the suite. The green phase asks for it; the red
            phase keeps pytest's default, where a collection error IS the
            signal.

    Returns:
        Dict with returncode, stdout, stderr, and parsed results.

    Raises:
        PhaseStepError: the target's own environment cannot run this
            (`require_pytest`, #4490: no project of its own, no environment,
            no pytest, or no pytest-cov when coverage was asked for), or
            pytest timed out, or poetry or pytest could not start (#3585,
            ledger 0908 lines 767, 791 and 798). Each used to come back as a
            run: without --cov, or as a synthetic -1 read as test errors that
            sent the loop back to N4.
    """
    # #4490: asked of the target's interpreter before anything runs. Importing
    # pytest_cov here only proved AssemblyZero has it, and a target with no
    # pytest would run the next one on PATH.
    try:
        require_pytest(repo_root or Path.cwd(), coverage=bool(coverage_module))
    except TargetEnvironmentError as exc:
        raise _step_failed("pytest", str(exc)) from exc

    # Issue #268: Use poetry run to ensure correct virtualenv with dependencies
    # #2924: -vv, not -v. At verbosity 1 pytest truncates the reprs in an
    # assertion's comparison -- run-issue4-145211 handed N4
    # `Thresholds(co...0, red=50000)) == Thresholds(co...0, red=20000))` for a
    # regression whose only fix was the four elided bands, and N4 guessed.
    # At -vv the comparison is printed whole.
    cmd = ["poetry", "run", "pytest", "-vv", "--tb=short"]
    if continue_on_collection_errors:
        cmd.append("--continue-on-collection-errors")
    cmd.extend(test_files)

    # Issue #789: --cov without pytest-cov is pytest's exit 4 ("unrecognized
    # arguments"), which the workflow misclassifies as "collection/syntax
    # error" and loops, so `require_pytest` has already refused that above.
    if coverage_module:
        targets = (
            [coverage_module] if isinstance(coverage_module, str)
            else [t for t in coverage_module if t]
        )
        cmd.extend(f"--cov={target}" for target in targets)
        cmd.append("--cov-report=term-missing")
        if coverage_report:
            cmd.append(f"--cov-report=json:{coverage_report}")
        # #4436: whole-file coverage decides nothing. An explicit 0 also
        # overrides a `fail_under` in the target's own coverage config, which
        # pytest-cov would otherwise enforce on the whole module.
        cmd.append("--cov-fail-under=0")

    where = str(repo_root) if repo_root else "the current directory"
    try:
        result = run_command(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=PYTEST_TIMEOUT_SECONDS,
            cwd=str(repo_root) if repo_root else None,
            env=_pytest_env(),
        )

        parsed = parse_pytest_output(result.stdout + result.stderr)

        return {
            "returncode": result.returncode,
            "stdout": result.stdout,
            "stderr": result.stderr,
            "parsed": parsed,
        }

    except subprocess.TimeoutExpired as exc:
        raise _step_failed(
            "pytest",
            f"`{' '.join(cmd)}` timed out after {PYTEST_TIMEOUT_SECONDS}s in {where}",
        ) from exc
    except FileNotFoundError as exc:
        raise _step_failed(
            "pytest",
            f"`{' '.join(cmd)}` could not start in {where}: {type(exc).__name__}: {exc}",
        ) from exc


def restore_best_on_failure(state: TestingWorkflowState) -> str:
    """Put the best measured state back before the stage ends (#2338).

    `_hill_climb` (#2050) is a WITHIN-loop ratchet: a worse iteration restores
    the best files so the next revision starts from there. No terminal path
    consulted it, so a stage that died ended holding the wreckage while a
    coherent best state sat in the snapshot directory unused.

    On run-issue7-192332 that meant ending on a test file that could not be
    collected, thirteen seconds after logging "best iteration so far: 23
    passing at 78.0% — snapshotted 3 file(s)". The worktree is what a resume
    picks up and what the operator inspects; leaving it at the worst point
    the run reached is the opposite of what the snapshot exists for.

    Returns a description of what was restored and of every file that could
    not be, or '' when there was nothing to restore. It is called only on a
    halt, which carries the description into its error_message and so to the
    operator through HALT's alert. A file that cannot be restored is said at
    ERROR on stderr and named in the description (#3585, ledger 0908 line
    841): it used to be a "(non-fatal)" stdout line, and a restore that failed
    for every file returned '' as if there had been nothing to restore. It
    still never raises, so it cannot mask the original failure.
    """
    import shutil

    best = state.get("best_iteration") or None
    if not best:
        return ""
    files = best.get("files") or {}
    if not files:
        return ""

    restored = 0
    unrestored: list[str] = []
    for src_str, snap_str in files.items():
        try:
            if Path(snap_str).is_file():
                shutil.copy2(snap_str, src_str)
                restored += 1
        except OSError as exc:
            print(
                f"    ERROR [N5] could not restore {src_str} from {snap_str}: "
                f"{type(exc).__name__}: {exc}",
                file=sys.stderr, flush=True,
            )
            unrestored.append(f"{src_str} ({type(exc).__name__}: {exc})")

    failed = (
        f"{len(unrestored)} file(s) could not be restored and still hold the "
        f"failed attempt: {'; '.join(unrestored)}"
        if unrestored else ""
    )
    if not restored:
        return failed

    description = (
        f"{best.get('passed', '?')} passing at "
        f"{float(best.get('coverage', 0.0)):.1f}% coverage"
    )
    print(
        f"    [N5] restored the best measured state ({description}) from "
        f"{restored} snapshotted file(s) — the worktree holds that, not the "
        f"failed attempt"
    )
    return f"{description}; {failed}" if failed else description


#: Repair passes a full-suite regression found after green may have past the
#: targeted loop's cap (#2920).
MAX_FULL_SUITE_REPAIR_PASSES = 2


def _full_suite_repair_grace(
    state: dict, iteration_count: int, max_iterations: int,
) -> int | None:
    """The cap a full-suite regression found at the cap may run under (#2920).

    run-issue4-141929 went green at 50 tests / 97 % on its fourth iteration;
    the full-suite check then found a collection error and routed it to N4
    with `iteration_count + 1`, the router read 5/5 and stopped the loop
    "with its last result standing", the stage failed, and the orchestrator
    regenerated the scaffold from a tree that was green a minute earlier.
    A regression found after green is a new task; it gets a small budget of
    its own -- ``MAX_FULL_SUITE_REPAIR_PASSES`` passes -- and the cap holds
    again once that is spent. Returns the new cap, or None when the route
    is not at the cap or the passes are spent; the caller writes the cap
    into state so the graph's routers honour it.
    """
    if iteration_count + 1 < max_iterations:
        return None
    passes = int(state.get("full_suite_repair_passes", 0) or 0)
    if passes >= MAX_FULL_SUITE_REPAIR_PASSES:
        print(
            f"    [N5] full-suite regression at the cap and "
            f"{MAX_FULL_SUITE_REPAIR_PASSES} repair pass(es) already spent; "
            f"the cap holds (#2920)"
        )
        return None
    granted = iteration_count + 2
    print(
        f"    [N5] full-suite regression at the cap ({iteration_count + 1}/"
        f"{max_iterations}): repair pass {passes + 1} of "
        f"{MAX_FULL_SUITE_REPAIR_PASSES} granted, cap now {granted} (#2920)"
    )
    return granted


def _cap_grace(
    state: dict,
    iteration_count: int,
    max_iterations: int,
    passed_count: int,
    coverage_achieved: float,
) -> int | None:
    """One more iteration past the cap when this one improved (#2841).

    The base cap is a budget and stays one. But a loop that gains passing
    tests every iteration is converging, not stagnating, and a fixed number
    that ends it there is the coverage guard that killed run 9 wearing a
    budget's clothes. So at the cap: if the iteration that just finished
    passed more tests than the one before it -- or the same tests at higher
    coverage -- the cap grows by one, up to ``GREEN_ITERATION_CEILING``. An
    iteration that did not improve gets nothing, and the cap ends the loop
    exactly as before.

    Returns the new cap, or None when no grace applies. The caller writes the
    new cap into state so the graph's routers, which read ``max_iterations``
    from state, honour it too.
    """
    from assemblyzero.workflows.testing.state import GREEN_ITERATION_CEILING

    if max_iterations >= GREEN_ITERATION_CEILING:
        print(
            f"    [N5] iteration cap {max_iterations} is the ceiling; no further "
            f"grace (#2841)"
        )
        return None
    previous_passed = int(state.get("previous_passed", -1) or -1)
    previous_coverage = float(state.get("previous_coverage", -1.0) or -1.0)
    improved = passed_count > previous_passed or (
        passed_count == previous_passed and coverage_achieved > previous_coverage
    )
    if not improved:
        return None
    new_cap = max_iterations + 1
    print(
        f"    [N5] cap grace (#2841): iteration {iteration_count + 1} improved on "
        f"the last ({previous_passed} -> {passed_count} passing, "
        f"{previous_coverage:.1f}% -> {coverage_achieved:.1f}%); one more "
        f"iteration, cap now {new_cap} of a ceiling of {GREEN_ITERATION_CEILING}"
    )
    return new_cap


#: #2347: exception types that mean the TEST is wrong, not the code. Each one
#: names a condition no implementation choice can satisfy on the host running
#: it -- a platform-specific pathlib operation, a module that is not
#: installed, a fixture that could not be built. An AssertionError is
#: deliberately absent: that is the freeze protocol's proper domain.
_UNSATISFIABLE_ERRORS = (
    "pathlib.UnsupportedOperation",
    "UnsupportedOperation",
    "ModuleNotFoundError",
    "ImportError",
    "NotImplementedError",
)


def _unsatisfiable_test_failures(output: str) -> set[str]:
    """Tests failing for a reason no implementation can fix (#2347).

    Reads pytest's short summary, where each failure carries its exception
    type. Returns the test ids whose reason is an environment or platform
    error rather than an assertion.

    Conservative on purpose: a line whose reason cannot be read contributes
    nothing. Mistaking a real assertion failure for an unsatisfiable one would
    disable the freeze protocol, which is load-bearing when the tests are
    right and the implementation is not.
    """
    import re

    found: set[str] = set()
    for line in output.splitlines():
        match = re.match(r"^FAILED\s+(\S+::\S+)\s+-\s+(.*)$", line.strip())
        if not match:
            continue
        test_id, reason = match.group(1), match.group(2)
        if any(err in reason for err in _UNSATISFIABLE_ERRORS):
            found.add(test_id)
    return found


#: #2542: the stage-entry record that red WAS verified, written into the
#: audit dir (which lives in the worktree, so the marker's scope is exactly
#: the stage entry's worktree). Red is a property of STAGE ENTRY, not of
#: every attempt: attempt restarts consult this instead of re-demanding a
#: precondition their own prior attempt destroyed by design.
RED_MARKER_NAME = "red-verified.json"


def _red_marker_path(state: TestingWorkflowState) -> Path | None:
    audit_dir = state.get("audit_dir", "")
    return Path(audit_dir) / RED_MARKER_NAME if audit_dir else None


def write_red_marker(
    state: TestingWorkflowState, *, failing: int, exit_code: int
) -> None:
    """Record that THIS stage entry verified red (#2542).

    Written on every valid red outcome — the import-error red and the
    all-tests-failed red — and overwritten by a fresh first attempt, so a
    stale marker can never suppress a genuine entry's red demand (it is only
    ever CONSULTED on a later attempt of the same stage entry).

    No ``audit_dir`` in the state writes nothing: N0 always names one, so
    only a direct call omits it, and it asked for no trail. A named audit
    directory that is not there, or a write that fails, raises PhaseStepError
    (#3585, ledger 0908 lines 1009 and 1022): it used to return silently or
    warn, and a later attempt then lost the marker without anyone being told.
    """
    path = _red_marker_path(state)
    if path is None:
        return
    if not path.parent.is_dir():
        raise _step_failed(
            "N3",
            f"the red marker cannot be written: the audit directory "
            f"{path.parent} is not there",
        )
    try:
        path.write_text(
            json.dumps({
                "issue": state.get("issue_number", 0),
                "verified_at": datetime.now(tz=timezone.utc).isoformat(),
                "failing": failing,
                "exit_code": exit_code,
            }, indent=2),
            encoding="utf-8",
        )
    except OSError as exc:
        raise _step_failed(
            "N3",
            f"the red marker {path} cannot be written: {type(exc).__name__}: {exc}",
        ) from exc


def read_red_marker(state: TestingWorkflowState) -> dict | None:
    """The stage entry's red marker (#2542), or None when none was written.

    A marker that is there and cannot be read or parsed raises PhaseStepError
    (#3585, ledger 0908 line 1036): it used to read as no marker.
    """
    path = _red_marker_path(state)
    if path is None or not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise _step_failed(
            "N3",
            f"the red marker {path} cannot be read: {type(exc).__name__}: {exc}",
        ) from exc


def _implementation_already_exists(
    state: TestingWorkflowState, suffixes: tuple[str, ...] = (".py",),
) -> bool:
    """True when THIS RUN's own prior work explains passing tests (#2337, #2542, #4689).

    Two signals, either sufficient once this is a later attempt (a retry sets
    retry_mode, a resume sets resume_pass / is_resumed_run regardless of
    iteration_count, or iteration_count > 0 — a first attempt never consults
    either signal, so the pre-existing-implementation guard it was built for
    still fires there):

    * the stage entry's red marker — red was verified against this worktree
      before anything was written, so passing tests now are the loop's own
      progress;
    * ANY planned .py file present on disk. #2542 changed this from ALL:
      run-issue331-230544's attempt 1 wrote 2 of its 3 planned files and
      died on the third's LLM call, so attempt 2 found 8 tests passing —
      explained entirely by the run's own surviving implementation — and the
      all() predicate refused to recognise it. In the only branch that
      consults this (tests PASSING), a partial write that leaves tests
      passing is this run's work; a cleared implementation cannot reach the
      branch at all, because its tests fail on ImportError.
    """
    is_later_attempt = (
        bool(state.get("retry_mode"))
        or bool(state.get("resume_pass"))
        or bool(state.get("is_resumed_run"))
        or int(state.get("iteration_count", 0) or 0) > 0
    )
    if not is_later_attempt:
        return False

    if read_red_marker(state) is not None:
        return True

    repo_root = Path(state.get("repo_root", "") or ".")
    # #2805: which extensions count as "the implementation" is a property of
    # the framework, not a constant. It was `.py` outright, so this helper
    # selected nothing -- and therefore always returned False -- on every
    # Playwright, Jest and Vitest target. `suffixes` defaults to `.py`, so
    # the pytest path behaves exactly as before.
    targets = [
        f.get("path", "") for f in (state.get("files_to_modify") or [])
        if f.get("path", "").endswith(suffixes)
    ]
    if not targets:
        return False
    return any((repo_root / path).is_file() for path in targets)


def _is_test_path(path: str) -> bool:
    """N4's rule for which written files are tests, plus the TS shapes (#2897)."""
    posix = path.replace("\\", "/")
    name = Path(posix).name
    in_test_dir = any(part in ("tests", "test", "__tests__") for part in Path(posix).parts)
    return (in_test_dir and name.startswith("test_")) or ".test." in name or ".spec." in name


def _register_prior_attempt_files(
    state: TestingWorkflowState, suffixes: tuple[str, ...] = (".py",),
) -> dict[str, list[str]]:
    """The planned files present in the worktree, registered as N4 would have (#2897).

    `test_files` is N2's scaffold until N4 grows it, and `implementation_files`
    is empty until N4 writes. The #2337/#2542 branch of the red phase --
    "the prior attempt's files are present; resume via the green gate" --
    routes to N5 without N4, so on run-issue4-020617 the green gate measured
    the scaffold's 13 tests at 83 % over one module while 38 tests and two
    modules sat on disk, and N4c set out to close a gap that did not exist.

    Every planned file present joins the list N4 would have put it in --
    tests through `registered_test_files`, N4's own helper, so the scaffold
    rule keeps its one home. Nothing present, nothing registered: an empty
    dict leaves the state as it was.

    #4245: with several frameworks the helper merges each framework's files
    with that framework's own scaffold. It used pytest's for every leg, so a
    Vitest leg with the spec suite on disk had `tests/test_issue_<N>.py`
    pulled into its files and its own stub scaffold dropped. A planned test
    file no framework of the run owns raises FrameworkLegError, which halts
    the phase.
    """
    repo_root = Path(state.get("repo_root", "") or ".")
    planned = [
        str(f.get("path", "") or "")
        for f in (state.get("files_to_modify") or [])
    ]
    present = [
        p for p in planned
        if p and p.endswith(suffixes) and (repo_root / p).is_file()
    ]
    if not present:
        return {}

    absolute = [str(repo_root / p) for p in present]
    tests = [p for p in absolute if _is_test_path(p)]
    sources = [p for p in absolute if not _is_test_path(p)]

    from assemblyzero.workflows.testing.nodes.implementation.orchestrator import (
        registered_test_files,
    )

    try:
        merged_tests = registered_test_files(state, tests, repo_root)
    except TestFileOwnershipError as e:
        raise FrameworkLegError(str(e)) from e
    prior_sources = list(state.get("implementation_files", []) or [])
    merged_sources = prior_sources + [p for p in sources if p not in prior_sources]
    print(
        f"    [N3] registered the prior attempt's {len(tests)} test file(s) and "
        f"{len(sources)} source file(s) from the plan, as N4 would have (#2897)"
    )
    return {"test_files": merged_tests, "implementation_files": merged_sources}


def _base_ships_the_implementation(
    state: TestingWorkflowState, suffixes: tuple[str, ...] = (".py",),
) -> bool:
    """True when the PLAN says the implementation predates this run (#2670).

    A Modify issue's base legitimately satisfies conjunction-partner and
    regression-guard tests at a first-attempt red entry: boostgauge #379
    plans `stingray.py` as Modify against an arc that ships it, and three of
    eight tests passed on the pristine worktree — which IS the base, since a
    first attempt has written nothing. That is the declared state of the
    plan, not an anomaly.

    Every planned .py must be change_type Modify AND present on disk. A
    single Add among them means the tests import something this run is
    supposed to create, so passing tests stay unexplained (fatal); a missing
    change_type is treated the same way, never forgiven. An empty plan
    explains nothing.
    """
    repo_root = Path(state.get("repo_root", "") or ".")
    # #2805: framework-derived, for the same reason as the helper above.
    planned = [
        f for f in (state.get("files_to_modify") or [])
        if f.get("path", "").endswith(suffixes)
    ]
    if not planned:
        return False
    for f in planned:
        if str(f.get("change_type", "")).lower() != "modify":
            return False
        if not (repo_root / f.get("path", "")).is_file():
            return False
    return True


def _tests_are_an_implementation_target(state: TestingWorkflowState) -> bool:
    """Will the implementation stage rewrite the test file(s)? (#2638)

    When it will, "no implementation can make this suite green" is true of the
    bodies in front of us and irrelevant to the run: the bodies are about to be
    replaced. boostgauge `run-issue331-201554` printed the non-convergence
    prediction and then listed `tests/visual/test_stingray_static.py` among its
    implementation targets four lines later; 22 placeholders became 15 real
    tests and the suite went green.

    Read from the same state the stage itself uses, so the claim and the
    evidence cannot disagree.
    """
    targets = state.get("files_to_implement") or state.get("implementation_files") or []
    paths: list[str] = []
    for entry in targets:
        if isinstance(entry, dict):
            candidate = entry.get("path", "")
        else:
            candidate = str(entry)
        if candidate:
            paths.append(candidate.replace("\\", "/").lower())
    if not paths:
        return False
    test_files = [
        str(t).replace("\\", "/").lower() for t in (state.get("test_files") or [])
    ]
    if test_files:
        return any(
            any(path.endswith(tf) or tf.endswith(path) for path in paths)
            for tf in test_files
        )
    # No test-file list to match against: fall back to the shape of the target.
    return any("test" in Path(p).name for p in paths)


def _describe_hollow_suite(state: TestingWorkflowState) -> str:
    """Describe a scaffold that cannot pass, or '' when it might (#2322).

    The red phase's job is to confirm the tests fail for the RIGHT reason.
    An ImportError says only that the module under test is missing; every
    test body is still unexecuted, so a suite made entirely of unconditional
    failures is indistinguishable from a healthy red phase at that moment.

    Reads the scaffold's source rather than its behaviour, which is what
    makes the distinction available at all while the implementation does not
    yet exist. A suite with no stub-only shape returns '' -- this must never
    invent a failure. A test file it cannot read raises PhaseStepError
    (#3585, ledger 0908 line 1241): it used to be skipped, so "could not
    check" read as "not hollow".
    """
    source = state.get("generated_tests", "") or ""
    if not source:
        for path in state.get("test_files", []) or []:
            try:
                source += Path(path).read_text(encoding="utf-8") + "\n"
            except OSError as exc:
                raise _step_failed(
                    "N3",
                    f"test file {path} cannot be read for the hollow-suite "
                    f"check: {type(exc).__name__}: {exc}",
                ) from exc
    if not source.strip():
        return ""

    total, stubs, names = count_stub_tests(source)
    if total == 0 or stubs != total:
        return ""

    shown = ", ".join(names[:3])
    more = f" (and {stubs - 3} more)" if stubs > 3 else ""
    # ASCII only: printed to a Windows console, where #1493 showed a non-ASCII
    # character raises UnicodeEncodeError mid-stream.
    return (
        f"all {total} test(s) fail unconditionally ({shown}{more}) -- no "
        f"implementation can make this suite green"
    )


# =============================================================================
# #4236: one run, every framework, each in its own directory on its own files
# =============================================================================


class FrameworkLegError(ValueError):
    """A phase cannot say which framework runs a test file, or a framework of
    the run cannot run at all (#4236). Halts the phase; never skipped."""


@dataclass(frozen=True)
class _Leg:
    """One framework of the run: its config, the directory it runs in
    (relative to the repository root, "." for the root), and the test files
    of this run that belong to it."""

    config: dict
    framework: TestFramework
    directory: str
    test_files: tuple[str, ...]

    @property
    def label(self) -> str:
        return _framework_label(self.framework, self.config)


def _framework_label(framework: TestFramework, config: dict | None) -> str:
    """`pytest` at the root; `vitest (web)` in a subdirectory."""
    directory = (config or {}).get("working_directory")
    if not directory or directory == ".":
        return framework.value
    return f"{framework.value} ({directory})"


def _framework_legs(state: TestingWorkflowState) -> list[_Leg]:
    """Every framework of the run, with the test files that belong to it (#4236).

    `framework_configs` is what N0 wrote. A state without it (a checkpoint
    from before #4236) has `framework_config` alone, and that one framework
    runs every test file, exactly as before. With more than one framework,
    each test file belongs to exactly one, or the phase halts: a file no
    framework owns would never run, and a pass would hide it. The rule is
    `framework_ownership.owner_of`, which N2 and N4 read too (#4243, #4245).

    Two halts the phase used to step past (#3585, ledger 0908 lines 1697,
    1729 and 3355): a run with no framework at all, which ran nothing and
    reported success, and a single framework_config naming a framework
    nobody recognises, which ran as pytest. A config that names none is
    still pytest, the single-framework default.
    """
    try:
        described = run_frameworks(state)
    except TestFileOwnershipError as e:
        raise FrameworkLegError(str(e)) from e
    if not described:
        raise FrameworkLegError(
            "the run names no framework to run its tests: framework_configs "
            "holds no configuration, so no phase would run and none would be graded"
        )

    test_files = [str(f) for f in (state.get("test_files") or [])]
    if len(described) == 1:
        run = described[0]
        named = (run.config or {}).get("framework")
        if named and resolve_framework(run.config) is None:
            raise FrameworkLegError(
                f"framework_config names {named!r}, which is not a test "
                f"framework; running it as pytest would grade the wrong suite"
            )
        return [_Leg(run.config, run.framework, run.directory, tuple(test_files))]

    repo_root_str = state.get("repo_root", "")
    root = os.path.abspath(repo_root_str) if repo_root_str else str(get_repo_root())
    owned: list[list[str]] = [[] for _ in described]
    for path in test_files:
        try:
            owned[owner_of(path, described, root)].append(path)
        except TestFileOwnershipError as e:
            raise FrameworkLegError(str(e)) from e
    return [
        _Leg(run.config, run.framework, run.directory, tuple(owned[index]))
        for index, run in enumerate(described)
    ]


def _gate_only_legs(state: TestingWorkflowState) -> list[_Leg]:
    """The frameworks the project has beyond the run's own (#4437), for N5.

    Each is a leg with no test file of this run, which N5 already knows how to
    treat: its whole suite runs at the gate, and it is judged on that suite
    when the run changed its source (#3087, #4436). An empty list is N0's own
    answer that the project has nothing else, and a checkpoint from before
    #4437 carries none.
    """
    configs = state.get("gate_only_framework_configs") or []
    try:
        described = run_frameworks({"framework_configs": configs}) if configs else []
    except TestFileOwnershipError as e:
        raise FrameworkLegError(str(e)) from e
    return [_Leg(run.config, run.framework, run.directory, ()) for run in described]


def _preflight_legs(state: TestingWorkflowState, legs: list[_Leg]) -> None:
    """Every JavaScript framework of a multi-framework run can start: its
    runner exists and its project's packages are installed (#4236). Raises
    FrameworkLegError naming the framework, its directory and the cause, so
    the phase halts before any suite runs rather than testing half the run.

    #4686: a leg with no test file of this run is asked only for what running
    its suite needs. If the run changed none of its source, the full-suite
    gate runs it without coverage; if the run did, `_verify_green_non_pytest`
    asks for its coverage provider before it measures, and halts there."""
    repo_root_str = state.get("repo_root", "")
    repo_root = repo_root_str or str(get_repo_root())
    for leg in legs:
        if leg.framework == TestFramework.PYTEST:
            continue
        try:
            runner = get_runner(
                leg.framework, repo_root,
                working_directory=leg.config.get("working_directory"),
            )
            runner.require_dependencies(measure_coverage=bool(leg.test_files))
        except (ValueError, OSError) as e:
            raise FrameworkLegError(
                f"{leg.label} cannot run: {type(e).__name__}: {e}"
            ) from e


def _halt_legs_cannot_run(node: str, output_key: str, error: FrameworkLegError) -> dict[str, Any]:
    """The phase's halt when its frameworks cannot be run (#4236). Routed to
    HALT, which alerts the operator; deterministic, because the same tree
    gives the same answer on a retry."""
    message = (
        f"{DETERMINISTIC_FAILURE}: [{node}] {error}. The phase stops here: "
        f"every framework of the run runs, or none is graded (#4236)."
    )
    print(f"    [{node}] ERROR {message}")
    return {output_key: message, "next_node": "end", "error_message": message}


def _owned_scenarios_for_leg(
    state: TestingWorkflowState,
    framework: TestFramework,
    framework_config: dict | None,
    root: str,
) -> list[dict] | None:
    """Scenarios owned by `(framework, framework_config)` under the run's
    ownership rule (#4267), or None when `test_scenarios` is absent."""
    scenarios = state.get("test_scenarios")
    if not scenarios:
        return None
    described = run_frameworks(state)
    directory = os.path.normpath((framework_config or {}).get("working_directory") or ".")
    run = RunFramework(framework_config or {}, framework, directory)
    return scenarios_for_framework(list(scenarios), run, described, root)


def _leg_state(state: TestingWorkflowState, leg: _Leg) -> dict[str, Any]:
    """The state one framework's phase reads: its own test files, and the
    implementation files of its own language in its own directory, so its
    snapshot and restore (#2050) never reach another framework's files.
    #3089: and its own `framework_config`, so the pytest leg, which reads the
    config from its state, is judged by its own coverage target.
    #4267: and its own `test_scenarios` / `total_scenarios`, so scenario
    coverage counts only the scenarios this framework owns."""
    repo_root_str = state.get("repo_root", "")
    root = os.path.abspath(repo_root_str) if repo_root_str else str(get_repo_root())
    leg_state = dict(state)
    leg_state["test_files"] = list(leg.test_files)
    leg_state["implementation_files"] = _leg_sources(state, leg, root)
    leg_state["framework_config"] = leg.config
    owned_scenarios = _owned_scenarios_for_leg(state, leg.framework, leg.config, root)
    if owned_scenarios is not None:
        leg_state["test_scenarios"] = owned_scenarios
        leg_state["total_scenarios"] = len(owned_scenarios)
    return leg_state


def _coverage_target(state: TestingWorkflowState, framework_config: dict | None) -> int | float:
    """The coverage target one framework is judged by (#3089): its config's
    `coverage_target_percent`, which N0 writes on every framework.

    A config without one is from a checkpoint written before #3089, when the
    run's `coverage_target` governed every framework, so that is the answer
    for it, quietly: it is the target that run was already being judged by.
    The registry's old fractional `coverage_target` (0.95) is never read; a
    fraction read as a percentage is a gate nothing can fail.
    """
    value = (framework_config or {}).get("coverage_target_percent")
    if value is None:
        return state.get("coverage_target", 90)
    return value


#: Where the green phase's coverage.py JSON report goes, beneath the worktree
#: (#4436). `.assemblyzero/` is what a checkpoint never commits.
GREEN_COVERAGE_REPORT = Path(".assemblyzero") / "green-coverage.json"


def _measured_directories(changed: dict[str, set[int]]) -> list[str]:
    """The `--cov` directories that make the report answer for every changed
    file (#4436).

    A module target no test imports is left out of the report; a directory
    target reports the file at zero. So a changed file no test reaches reads
    as a real zero with nameable lines, and the only file left absent is one
    the project itself omits, which halts (#2637).

    A run that changed no source measures the repository root, so that "no
    changed executable lines" comes from a report that was written: with
    nothing but a module target, coverage collects no data when no test
    imports it, writes no report, and a legitimate test-only run would halt.
    The whole-file figure widens with the scope, and decides nothing.
    """
    return sorted({os.path.dirname(path) or "." for path in changed}) or ["."]


def _fresh_coverage_report(repo_root: Path) -> Path:
    """The path this run's JSON report goes to, with its directory made and
    any earlier run's report gone, so it can never be read as this one's
    (#4436, the rule #4246 set for the json-summary)."""
    report = repo_root / GREEN_COVERAGE_REPORT
    try:
        report.parent.mkdir(parents=True, exist_ok=True)
        report.unlink(missing_ok=True)
    except OSError as e:
        raise CoverageReportError(
            f"an earlier run's coverage report at {report} cannot be cleared, "
            f"so this run's could not be told from it: {type(e).__name__}: {e}"
        ) from e
    return report


def _discard_coverage_report(report: Path) -> None:
    """Take the report out of the worktree once it has been read (#4436). It
    is this phase's own working file. `.assemblyzero/` keeps it out of a
    checkpoint, but a target need not ignore that directory, and an untracked
    file there reads as a dirty worktree to the landing, which refuses it."""
    try:
        report.unlink(missing_ok=True)
    except OSError as e:
        raise _step_failed(
            "N5",
            f"the coverage report at {report} cannot be removed, so the "
            f"worktree cannot land clean: {type(e).__name__}: {e}",
        ) from e


def _changed_source_lines(
    state: TestingWorkflowState, framework: TestFramework, framework_config: dict | None,
) -> dict[str, set[int]]:
    """The lines of this framework's source the run added or changed against
    its base commit, by repository path (#4436). See `changed_lines`.

    Raises CoverageReportError (ChangedLinesError) when the base cannot be
    determined or git cannot say. An empty answer is a real one: git ran, and
    no source of this framework changed.
    """
    repo_root_str = state.get("repo_root", "")
    repo_root = Path(repo_root_str) if repo_root_str else get_repo_root()
    base = run_base_commit(
        repo_root, state.get("base_branch", ""), state.get("base_commit", ""),
    )
    directory = os.path.normpath((framework_config or {}).get("working_directory") or ".")
    run = RunFramework(framework_config or {}, framework, directory)
    frameworks = run_frameworks(state)
    changed = changed_lines(
        repo_root, base,
        lambda path: is_code_under_test(path) and judges_source(path, run, frameworks),
    )
    print(
        f"    [N5] {_framework_label(framework, framework_config)}: "
        f"{sum(len(lines) for lines in changed.values())} line(s) of "
        f"{len(changed)} source file(s) changed since {base[:12]} (#4436)"
    )
    return changed


def _judge_coverage(
    state: TestingWorkflowState,
    repo_root: Path,
    label: str,
    changed: dict[str, set[int]],
    read_report: Callable[[], dict[str, FileLines]],
    whole_file: float,
    target: float,
) -> ChangedLineCoverage:
    """Judge the run's changed lines and say what was judged (#4436).

    The report is read whether or not anything changed (R5): "no changed
    executable lines" comes from a measurement that succeeded, or it does not
    come at all. A framework with nothing to judge says so in the log (R2).
    Whole-file coverage is reported either way, and decides nothing (R3).

    Raises CoverageReportError when the report cannot be read or a changed
    file is not in it.
    """
    verdict = judge_changed_lines(changed, read_report(), repo_root)
    if verdict.judged:
        print(
            f"    [N5] {label}: {verdict.covered} of {verdict.total} changed "
            f"executable line(s) covered ({verdict.percent:.1f}%, target "
            f"{target}%); whole-file coverage {whole_file:.1f}% is reported "
            f"and decides nothing (#4436)"
        )
    else:
        print(
            f"    [N5] {label}: no changed executable lines, so coverage is "
            f"not judged; whole-file coverage {whole_file:.1f}% is reported "
            f"and decides nothing (#4436)"
        )
    log_workflow_execution(
        target_repo=repo_root,
        issue_number=state.get("issue_number", 0),
        workflow_type="testing",
        event="changed_line_coverage" if verdict.judged else "coverage_not_judged",
        details={
            "framework": label,
            "covered": verdict.covered,
            "total": verdict.total,
            "percent": verdict.percent if verdict.judged else None,
            "target": target,
            "whole_file_coverage": whole_file,
            "uncovered": describe_uncovered(verdict.uncovered),
        },
    )
    return verdict


def _shortfall_summary(verdict: ChangedLineCoverage, target: float) -> str:
    """The sentence that names a shortfall's lines (#4436, R4), for N4c, the
    implementer's next round, and any halt."""
    return (
        f"Coverage of the lines this run changed is {verdict.percent:.1f}% "
        f"against a target of {target}%. Uncovered changed lines: "
        f"{describe_uncovered(verdict.uncovered)}."
    )


def _leg_sources(state: TestingWorkflowState, leg: _Leg, root: str) -> list[str]:
    sources: list[str] = []
    for path in state.get("implementation_files") or []:
        absolute = os.path.normpath(path if os.path.isabs(path) else os.path.join(root, path))
        relative = os.path.relpath(absolute, root)
        if str(path).endswith(source_extensions(leg.framework)) and inside(relative, leg.directory):
            sources.append(path)
    return sources


def _rejoin(full: list[str], leg_part: list[str], returned: list[str]) -> list[str]:
    """`full` with the leg's part replaced by what the leg returned, in order."""
    kept = [f for f in full if f not in leg_part or f in returned]
    return kept + [f for f in returned if f not in kept]


def _rejoin_leg_files(
    state: TestingWorkflowState, leg: _Leg, result: dict[str, Any],
) -> dict[str, Any]:
    """A leg that registers files (#2897) registers them into the run's lists,
    never in place of the other frameworks' files."""
    repo_root_str = state.get("repo_root", "")
    root = os.path.abspath(repo_root_str) if repo_root_str else str(get_repo_root())
    if "test_files" in result:
        result["test_files"] = _rejoin(
            list(state.get("test_files") or []), list(leg.test_files), list(result["test_files"]),
        )
    if "implementation_files" in result:
        result["implementation_files"] = _rejoin(
            list(state.get("implementation_files") or []),
            _leg_sources(state, leg, root), list(result["implementation_files"]),
        )
    return result


def _no_targeted_tests(node: str, phase: str, state: TestingWorkflowState, leg: _Leg) -> None:
    """Said out loud and logged: a framework of the run that no test file of
    this run belongs to has nothing of its own to verify here. Its whole
    suite still runs at the full-suite gate (#3087)."""
    print(
        f"    [{node}] {leg.label}: no test file of this run belongs to it -- "
        f"nothing of it to verify in the {phase} phase; its whole suite runs "
        f"at the full-suite gate (#4236)"
    )
    repo_root_str = state.get("repo_root", "")
    log_workflow_execution(
        target_repo=Path(repo_root_str) if repo_root_str else get_repo_root(),
        issue_number=state.get("issue_number", 0),
        workflow_type="testing",
        event=f"{phase}_phase_framework_without_tests",
        details={"framework": leg.framework.value, "directory": leg.directory},
    )


def _zero_collected_route(
    state: TestingWorkflowState,
    *,
    runner_name: str,
    output: str,
    repo_root: Path,
    file_num: int,
    iteration_count: int,
    exit_code: int,
    carried: dict[str, Any],
) -> dict[str, Any]:
    """The green phase's answer to a run that collected zero tests (#2546,
    #3085), for every framework.

    #2546: a zero needs a denominator. run-issue331-235455 collected ZERO
    tests (a generated conftest re-registered a parent conftest's option;
    pytest died at conftest load with exit 1), and the gate read the empty
    collection as "all 0 test(s) pass", diagnosed the 0% coverage as a test
    GAP, prescribed more tests for a suite that cannot load, and halted as
    coverage stagnation blaming the LLD and spec -- which had just passed
    five rounds of review. Zero collected is a COLLECTION failure, never a
    pass and never a coverage problem: the first occurrence hands the
    implement-iterate loop a named repair task (#2547 -- the defect lives in
    the run's own planned files), and a second occurrence halts with the
    collection error named, so the resume reads the true cause.

    #3085: the guard was the pytest branch's alone, so a Jest, Vitest or
    Playwright suite that collected nothing fell through to the coverage
    branch and was sent to the implementer as undertested. Both branches
    call this, so there is nowhere for the two to disagree. `carried` is
    the branch's own record of the run (`pytest_exit_code`, or the runner's
    `test_run_result`).
    """
    collection_error = _summarize_collection_failure(output)
    strikes = int(state.get("zero_collected_strikes", 0) or 0) + 1
    repaired = "test/conftest files" if runner_name == "pytest" else "test files"
    print(
        f"    [N5] {runner_name} collected 0 tests -- collection is broken; "
        "this is not a pass and not a coverage gap (#2546)"
    )
    if collection_error:
        print(f"    [N5] collection error: {collection_error[:200]}")
    log_workflow_execution(
        target_repo=repo_root,
        issue_number=state.get("issue_number", 0),
        workflow_type="testing",
        event="green_phase_zero_collected",
        details={"strikes": strikes, "exit_code": exit_code,
                 "framework": runner_name,
                 "collection_error": collection_error[:300]},
    )
    if strikes >= 2:
        error_msg = (
            f"Green phase failed: {runner_name} collected 0 tests on "
            f"{strikes} iterations -- collection is broken, not a "
            f"coverage problem. Collection error: "
            f"{collection_error or '(no exception line captured; see green_phase_output)'}. "
            f"The generated {repaired} need repair; the LLD and "
            f"spec are not implicated (#2546)."
        )
        return {
            "green_phase_output": output,
            "coverage_achieved": 0,
            "previous_coverage": 0,
            "previous_passed": 0,
            "previous_green_failures": [],
            "test_failure_summary": collection_error,
            "zero_collected_strikes": strikes,
            "file_counter": file_num,
            **carried,
            "iteration_count": iteration_count + 1,
            "next_node": "end",
            "error_message": error_msg,
        }
    print(
        "    [N5] routing the collection failure to the implement-iterate "
        "loop as a named repair task (the defect is in this run's own "
        "planned files)"
    )
    return {
        "green_phase_output": output,
        "coverage_achieved": 0,
        "previous_coverage": 0,
        "previous_passed": 0,
        "previous_green_failures": [],
        "test_failure_summary": (
            f"{runner_name} collected 0 tests -- collection is broken, and no "
            f"test can run until it is repaired. Collection error: "
            f"{collection_error or '(see output)'}. Fix the named defect "
            f"in the planned files; do not add tests."
        ),
        "zero_collected_strikes": strikes,
        "file_counter": file_num,
        **carried,
        "iteration_count": iteration_count + 1,
        "next_node": "N4_implement_code",
        "error_message": "",
    }


def _verify_red_pytest_single(state: TestingWorkflowState) -> dict[str, Any]:
    # Get data from state
    test_files = state.get("test_files", [])
    repo_root_str = state.get("repo_root", "")
    repo_root = Path(repo_root_str) if repo_root_str else get_repo_root()

    # --------------------------------------------------------------------------
    # GUARD: Validate test files exist
    # --------------------------------------------------------------------------
    if not test_files:
        print("    [GUARD] BLOCKED: No test files to run")
        return {"error_message": "GUARD: No test files generated"}

    for tf in test_files:
        if not Path(tf).exists():
            print(f"    [GUARD] BLOCKED: Test file not found: {tf}")
            return {"error_message": f"GUARD: Test file not found: {tf}"}
    # --------------------------------------------------------------------------

    print(f"    Running pytest on {len(test_files)} test file(s)...")

    # Run pytest
    result = run_pytest(test_files, repo_root=repo_root)
    exit_code = result["returncode"]
    output = result["stdout"] + "\n" + result["stderr"]
    parsed = result["parsed"]

    print(f"    Results: {parsed.get('passed', 0)} passed, {parsed.get('failed', 0)} failed")
    print(f"    Exit code: {exit_code} ({describe_exit_code(exit_code)})")

    # Save output to audit trail (#3585: a named audit dir that is gone halts)
    file_num = _save_phase_output(state, "N3", "red-phase.txt", output)

    # Issue #292: Check exit code FIRST for routing decisions
    # Exit codes 4 (syntax/collection error) and 5 (no tests collected) mean
    # the scaffold itself is broken — route back to N2 to regenerate.
    # Exit codes 2 (interrupted) and 3 (internal error) stop the workflow.
    if exit_code in (EXIT_USAGEERROR, EXIT_NOTESTSCOLLECTED):
        reason = describe_exit_code(exit_code)
        print(f"    [EXIT CODE {exit_code}] {reason} — routing to re-scaffold")

        log_workflow_execution(
            target_repo=repo_root,
            issue_number=state.get("issue_number", 0),
            workflow_type="testing",
            event="red_phase_scaffold_error",
            details={"exit_code": exit_code, "reason": reason},
        )

        return {
            "red_phase_output": output,
            "file_counter": file_num,
            "pytest_exit_code": exit_code,
            "next_node": "N2_scaffold_tests",
            "error_message": "",
        }

    if exit_code == EXIT_INTERRUPTED:
        # Closes #1492: exit 2 is documented as "interrupted by user", but
        # pytest also returns 2 when collection fails because of
        # ImportError on a module that doesn't exist yet — i.e. the
        # expected red signal at the start of TDD. Classify the output
        # first; route to N4_implement_code if the missing module is one
        # the spec said it would Add. Only END on genuine interruption.
        files_to_modify_for_red = state.get("files_to_modify", [])
        expected_modules_for_red = [
            f["path"] for f in files_to_modify_for_red
            if f.get("path", "").endswith(".py")
        ]
        exp_count_red, unexp_count_red, _ = _classify_import_errors(
            output, expected_modules_for_red
        )
        if exp_count_red > 0 and unexp_count_red == 0:
            # #2322: an ImportError proves the module is ABSENT. It does not
            # prove the tests discriminate. Collection died before a single
            # body ran, so a suite of unconditional `assert False` stubs
            # produces exactly this signal -- and on boostgauge #7 it did,
            # which is how a suite no implementation could pass reached the
            # implementation stage and spent two iterations there.
            #
            # The bodies are visible statically even while the module is
            # missing, so the check that collection cannot make is made here.
            hollow = _describe_hollow_suite(state)
            if hollow:
                print(
                    f"    [EXIT CODE {exit_code}] ImportError on expected "
                    f"module(s), but the suite cannot pass either: {hollow}"
                )
                # Re-scaffold only where it can produce something better --
                # since #2316 that means the spec ships executable Section 10
                # functions the scaffold did not use. Otherwise a reroute just
                # regenerates the same stubs, so the finding is stated and the
                # run continues rather than circling.
                if (state.get("spec_test_suite") or {}).get("functions"):
                    print(
                        "    the spec supplies executable test functions "
                        "-> routing to re-scaffold, not to implementation"
                    )
                    return {
                        "red_phase_output": output,
                        "file_counter": file_num,
                        "pytest_exit_code": exit_code,
                        "next_node": "N2_scaffold_tests",
                        "scaffold_validation_errors": [hollow],
                        "error_message": "",
                    }
                # #2638: the non-convergence claim is a PREDICTION, and it was
                # false on run-issue331-201554. The implementation stage lists
                # the test file among its own targets and rewrites it: 22
                # placeholders named `test_tNNN` became 15 real tests named
                # `test_req_NNN_...`, and the suite went green two iterations
                # later. The evidence that would have prevented the claim was
                # in state -- `files_to_implement` -- and was printed four
                # lines afterwards. Registry class 2: a message naming a cause
                # it did not read evidence for.
                if _tests_are_an_implementation_target(state):
                    print(
                        "    the spec supplies no test bodies, but the "
                        "implementation stage owns the test file(s) and will "
                        "rewrite them -- these placeholders are replaced, not "
                        "satisfied"
                    )
                else:
                    print(
                        "    the spec supplies no test bodies, so "
                        "re-scaffolding cannot improve on this -- continuing, "
                        "but the implementation loop cannot converge against "
                        "these tests"
                    )
            print(
                f"    [EXIT CODE {exit_code}] ImportError on expected module(s) "
                f"-> valid red signal, routing to implementation"
            )
            # #2542: red is a property of STAGE ENTRY. Record it, so an
            # attempt restart resumes the loop instead of re-demanding a
            # precondition its own prior attempt destroyed by design.
            write_red_marker(state, failing=exp_count_red, exit_code=exit_code)
            return {
                "red_phase_output": output,
                "file_counter": file_num,
                "pytest_exit_code": exit_code,
                "next_node": "N4_implement_code",
                "error_message": "",
            }
        # Fall through to the generic interrupted handler below.

    if exit_code in (EXIT_INTERRUPTED, EXIT_INTERNALERROR):
        reason = describe_exit_code(exit_code)
        # Closes #1493: ASCII-only print, no Unicode arrows. Windows cp1252
        # otherwise raises UnicodeEncodeError mid-stream.
        print(f"    [EXIT CODE {exit_code}] {reason} -- stopping workflow")

        return {
            "red_phase_output": output,
            "file_counter": file_num,
            "pytest_exit_code": exit_code,
            "next_node": "end",
            "error_message": f"Red phase stopped: pytest {reason} (exit code {exit_code})",
        }

    # Analyze pass/fail counts (exit codes 0 and 1)
    passed_count = parsed.get("passed", 0)
    failed_count = parsed.get("failed", 0)
    error_count = parsed.get("errors", 0)

    # Issue #842: Classify import errors — expected (module-under-test) vs
    # unexpected (hallucinated imports like assemblyzero.core.metrics).
    files_to_modify = state.get("files_to_modify", [])
    expected_modules = [f["path"] for f in files_to_modify if f.get("path", "").endswith(".py")]
    expected_import_count, unexpected_import_count, unexpected_modules = _classify_import_errors(
        output, expected_modules
    )

    if unexpected_import_count > 0:
        # Issue #842 wrote this to "route back to N4 with specific feedback
        # about broken imports", and the return below said so -- it set
        # `next_node="N4_implement_code"`. It also set `error_message`, and
        # `route_after_red` reads the error first, so the route was dead code
        # and the run ended here instead. #2766 (operator pre-authorised:
        # retire the site or make it advise).
        #
        # Advise, for two reasons.
        #
        # The judgement underneath it was overturned. `expected_modules` is
        # built from the LLD's Section 2.1 file plan, so "unexpected" means
        # "not in the plan" -- and #2736 ruled that the plan is a plan, not a
        # contract. `impl.path_enforcement` became advisory on exactly that
        # reading; a gate that ends the run on the same inference cannot
        # stand while the other one advises.
        #
        # And the state it fires on is close to the red phase's normal one.
        # In the red phase the module under test does not exist yet, so
        # ImportError is what SHOULD happen. The line this gate draws is
        # between an import the plan accounts for and one it does not, which
        # is worth SAYING and is not worth stopping a run over: the import
        # errors satisfy the red phase either way, and falling through sends
        # the run to N4 -- the destination the dead route already named.
        bad_modules_str = ", ".join(unexpected_modules[:5])
        advisory = advised(
            "impl.red.import_errors",
            f"Red phase detected {unexpected_import_count} unexpected "
            f"ImportError(s): {bad_modules_str}. These modules are not in "
            f"the LLD's Section 2.1 file plan, so nothing in this run is "
            f"scheduled to create them.",
            continues=RED_IMPORT_ADVISORY_CONTINUES,
        )
        print(f"    [ADVISORY] {advisory}")

        log_workflow_execution(
            target_repo=repo_root,
            issue_number=state.get("issue_number", 0),
            workflow_type="testing",
            event="red_phase_unexpected_imports",
            details={
                "unexpected_modules": unexpected_modules,
                "expected_import_count": expected_import_count,
            },
        )

    # Issue #263: Expected import errors are valid RED phase behavior.
    # With import-based TDD scaffolding, ImportError on the module-under-test
    # means "module doesn't exist yet" which is exactly what RED should catch.
    total_red = failed_count + error_count

    # Red phase success = ALL tests fail or error (none pass)
    if passed_count > 0:
        # #2337: green-at-red is fatal on a FIRST attempt -- tests that pass
        # before any code exists are not testing anything. It is the wrong
        # reading whenever implementation legitimately exists: a retry after
        # an N4c failure, or a resume into a worktree carrying prior work.
        #
        # On run-issue7-192332 attempt 1 died at N5, and attempts 2 and 3 both
        # scaffolded, found the surviving implementation, went green here and
        # ended the stage -- roughly two seconds of work each. The correct
        # reading of "23 passed" there is: the previous attempt's
        # implementation is still present and still works, which is the state
        # N4 is trying to reach.
        if _implementation_already_exists(state):
            # #2542: say WHICH evidence explains the passing tests — the
            # loop's own state, never an anomaly. Ask 3's distinction.
            marker = read_red_marker(state)
            if marker:
                print(
                    f"    [N3] {passed_count} test(s) pass — red was verified "
                    f"at this stage entry ({marker.get('verified_at', '?')}, "
                    f"{marker.get('failing', '?')} failing then), so the "
                    f"passing tests are this run's own progress."
                )
            else:
                print(
                    f"    [N3] {passed_count} test(s) pass, and files this "
                    f"run's prior attempt wrote are present in the worktree."
                )
            print(
                f"    Not a failed red phase: resuming the implement-iterate "
                f"loop against the {failed_count + error_count} current "
                f"failure(s) via the green/coverage gate."
            )
            log_workflow_execution(
                target_repo=repo_root,
                issue_number=state.get("issue_number", 0),
                workflow_type="testing",
                event="red_phase_implementation_present",
                details={
                    "passed": passed_count,
                    "failed": failed_count + error_count,
                    "retry": True,
                    "red_marker": bool(marker),
                },
            )
            return {
                "red_phase_output": output,
                "file_counter": file_num,
                "pytest_exit_code": exit_code,
                "error_message": "",
                "next_node": "N5_verify_green",
                # #2897: this route skips N4, which is where the plan's files
                # would have joined the lists the green gate measures.
                **_register_prior_attempt_files(state),
            }

        if _base_ships_the_implementation(state) and total_red > 0:
            # #2670: on a Modify issue the base predates the run BY PLAN —
            # every planned file is change_type Modify and present in the
            # pristine worktree. The passing tests are base-satisfied
            # regression guards; the failing set is the red signal that
            # drives the implementation, and the green phase's all-green
            # requirement already guarantees the guards survive the change.
            print(
                f"    [N3] {passed_count} test(s) pass at entry on a Modify "
                f"issue — the base ships every planned file, so they are "
                f"base-satisfied regression guards, not an anomaly (#2670)."
            )
            print(
                f"    Red signal: the {total_red} failing test(s) drive the "
                f"implementation; the green phase holds all "
                f"{passed_count + total_red} green."
            )
            log_workflow_execution(
                target_repo=repo_root,
                issue_number=state.get("issue_number", 0),
                workflow_type="testing",
                event="red_phase_base_satisfied",
                details={
                    "passed": passed_count,
                    "failed": failed_count,
                    "errors": error_count,
                },
            )
            return {
                "red_phase_output": output,
                "file_counter": file_num,
                "pytest_exit_code": exit_code,
                "error_message": "",
                "next_node": "N4_implement_code",
            }

        print(f"    [GUARD] WARNING: {passed_count} tests passed unexpectedly!")
        print(
            "    No red-entry marker and no prior-attempt writes explain "
            "them: the implementation existed BEFORE this stage entered."
        )

        log_workflow_execution(
            target_repo=repo_root,
            issue_number=state.get("issue_number", 0),
            workflow_type="testing",
            event="red_phase_unexpected_pass",
            details={"passed": passed_count, "failed": failed_count, "errors": error_count},
        )

        return {
            "red_phase_output": output,
            "file_counter": file_num,
            "pytest_exit_code": exit_code,
            # #2337: deterministic on an unchanged worktree -- running the same
            # stage again reproduces it exactly, which is the #2298 rule. The
            # token keeps it out of the retry loop that spent three attempts
            # on it in twelve seconds.
            "error_message": (
                f"{DETERMINISTIC_FAILURE}: Red phase failed: {passed_count} "
                f"tests passed unexpectedly, and neither a red-entry marker "
                f"nor this run's own prior writes explain them — the "
                f"implementation existed before this stage entered. Tests "
                f"should fail before implementation exists (#2542)."
            ),
            "next_node": "END",
        }

    if total_red == 0:
        # #2767 (operator ruling 2026-09-04): a suite that collects nothing is
        # a suite to write again, not a run to end. The route back to the
        # scaffolder already existed; what it lacked was a bound, and the same
        # ruling gave it one -- the scaffold budget now counts every
        # regeneration, so the third pass through N2.5 spends the cap and
        # halts on `impl.scaffold_suite_invalid`, which is registered, halting
        # and `upstream_artifact`.
        #
        # No `error_message`: since #2756 a recorded reason routes to HALT, so
        # leaving one here would end the run instead of rerouting it.
        print("    [GUARD] No tests ran -- rerouting to the scaffolder; "
              "the scaffold cap decides when to stop (#2767)")
        return {
            "red_phase_output": output,
            "file_counter": file_num,
            "pytest_exit_code": exit_code,
            "error_message": "",
            "next_node": "N2_scaffold_tests",
        }

    # Success: all tests failed or errored as expected
    if expected_import_count > 0:
        print(f"    Red phase PASSED: {expected_import_count} expected import errors (module doesn't exist yet)")
    if failed_count > 0:
        print(f"    Red phase PASSED: {failed_count} tests failed as expected")

    log_workflow_execution(
        target_repo=repo_root,
        issue_number=state.get("issue_number", 0),
        workflow_type="testing",
        event="red_phase_complete",
        details={"failed": failed_count, "errors": error_count, "exit_code": exit_code},
    )

    # #2542: record the stage entry's verified red, so attempt restarts
    # resume the loop instead of re-demanding it over their own output.
    write_red_marker(
        state, failing=failed_count + error_count, exit_code=exit_code
    )

    return {
        "red_phase_output": output,
        "file_counter": file_num,
        "pytest_exit_code": exit_code,
        "next_node": "N4_implement_code",
        "error_message": "",
    }


COVERAGE_IMPROVEMENT_THRESHOLD = 1.0




@_halts_on_a_failed_step("N3", "red_phase_output")
def verify_red_phase(state: TestingWorkflowState) -> dict[str, Any]:
    """N3: Verify all tests fail (TDD red phase).

    #4236: every framework of the run (`framework_configs`) verifies its own
    test files, in its own directory. A framework no test file of this run
    belongs to has nothing to verify here and says so; one that cannot run,
    or a test file no framework owns, halts the phase. #3585: so does any
    step under it that raises PhaseStepError.
    """
    gate_log("[N3] Verifying red phase (all tests should fail)...")

    if state.get("mock_mode"):
        return _mock_verify_red_phase(state)

    try:
        legs = _framework_legs(state)
        multi = len(legs) > 1
        if multi:
            _preflight_legs(state, legs)
    except FrameworkLegError as e:
        return _halt_legs_cannot_run("N3", "red_phase_output", e)
    if multi and not any(leg.test_files for leg in legs):
        print("    [GUARD] BLOCKED: No test files to run")
        return {"error_message": "GUARD: No test files generated"}

    aggregated_output = ""
    aggregated_passed = 0
    aggregated_failed = 0
    aggregated_errors = 0
    aggregated_total = 0
    highest_exit = 0
    final_next_node = "N4_implement_code"
    file_counter = state.get("file_counter", 0)
    merged: dict[str, Any] = {}

    for leg in legs:
        if multi and not leg.test_files:
            _no_targeted_tests("N3", "red", state, leg)
            continue
        leg_state = _leg_state(state, leg) if multi else state

        try:
            if leg.framework != TestFramework.PYTEST:
                res = _verify_red_non_pytest(leg_state, leg.config, leg.framework)
            else:
                res = _verify_red_pytest_single(leg_state)
        except FrameworkLegError as e:
            # #4245: a prior attempt's planned test file no framework owns.
            return _halt_legs_cannot_run("N3", "red_phase_output", e)
        if multi:
            res = _rejoin_leg_files(state, leg, res)

        aggregated_output += f"=== Framework: {leg.label} ===\n"
        aggregated_output += res.get("red_phase_output", "") + "\n\n"

        trr = res.get("test_run_result", {})
        if trr:
            aggregated_passed += trr.get("passed", 0)
            aggregated_failed += trr.get("failed", 0)
            aggregated_errors += trr.get("errors", 0)
            aggregated_total += trr.get("total", 0)

        exit_code = res.get("pytest_exit_code", 0)
        highest_exit = max(highest_exit, exit_code)

        file_counter = max(file_counter, res.get("file_counter", 0))
        state["file_counter"] = file_counter
        merged.update(res)

        next_node = res.get("next_node")
        if next_node not in ("N4_implement_code", "N5_verify_green") or res.get("error_message"):
            merged["red_phase_output"] = aggregated_output
            merged["file_counter"] = file_counter
            if highest_exit:
                merged["pytest_exit_code"] = highest_exit
            return merged

        if next_node == "N5_verify_green":
            final_next_node = "N5_verify_green"

    merged["red_phase_output"] = aggregated_output
    merged["file_counter"] = file_counter
    merged["pytest_exit_code"] = highest_exit
    merged["next_node"] = final_next_node
    merged["error_message"] = ""
    merged["test_run_result"] = {
        "passed": aggregated_passed,
        "failed": aggregated_failed,
        "errors": aggregated_errors,
        "total": aggregated_total,
    }
    return merged
def _hill_climb(
    state, repo_root, passed_count, coverage_achieved, current_green_failures,
    updates, passing_tests: list[str] | None = None,
) -> None:
    """Never revise from a state worse than the best one seen (#2050).

    boostgauge #2 oscillated 36% -> 99% (39/41 passing) -> 36% (7/15) and
    halted holding the WORST state it had produced: iteration 2 was one
    revision from done and iteration 3 threw it away. The loop was a random
    walk over drafter variance with no memory of its best result.

    After each measurement: a new best snapshots the implementation and test
    files; a worse iteration restores the best files to the worktree before N4
    revises again and carries the BEST metrics as previous_*, so the stagnation
    guards compare against the best rather than the latest roll of the dice.
    A worse iteration then costs one revision instead of the run.

    Mutates `updates` in place. A snapshot or a restore that fails raises
    PhaseStepError (#3585, ledger 0908 lines 1798 and 1821): it used to be a
    "(non-fatal)" line, after which the loop had no best to return to, or
    revised from a worktree that was half best and half the worse attempt.
    """
    import shutil

    impl_files = state.get("implementation_files", []) or []
    test_files = state.get("test_files", []) or []
    tracked = [f for f in (*impl_files, *test_files) if f]
    if not tracked:
        return

    best = state.get("best_iteration") or None
    score = (passed_count, coverage_achieved)
    # #2905: the tests N4 must keep as written are the ones that passed at
    # the measurement the worktree reflects -- this one, unless the restore
    # below puts the best iteration's files back, in which case the best's.
    updates["contract_tests"] = sorted(passing_tests or [])
    best_score = (
        (best.get("passed", -1), best.get("coverage", -1.0)) if best else None
    )

    if best_score is None or score > best_score:
        snap_root = Path(state.get("audit_dir") or Path(repo_root) / ".az-best-iteration")
        snap_dir = snap_root / "best-iteration"
        manifest: dict[str, str] = {}
        try:
            if snap_dir.exists():
                # #3518: this function's own snapshot, rewritten below with
                # the new best. The assertion is the ownership gate.
                assert snap_dir.name == "best-iteration" and snap_dir.parent == snap_root
                shutil.rmtree(snap_dir)
            snap_dir.mkdir(parents=True, exist_ok=True)
            for idx, file_str in enumerate(tracked):
                src = Path(file_str)
                if src.is_file():
                    dst = snap_dir / f"{idx:02d}-{src.name}"
                    shutil.copy2(src, dst)
                    manifest[str(src)] = str(dst)
        except OSError as exc:
            raise _step_failed(
                "N5",
                f"the best-iteration snapshot into {snap_dir} failed: "
                f"{type(exc).__name__}: {exc}",
            ) from exc
        updates["best_iteration"] = {
            "passed": passed_count,
            "coverage": coverage_achieved,
            "green_failures": list(current_green_failures or []),
            "passing": sorted(passing_tests or []),
            "files": manifest,
        }
        print(
            f"    [N5] best iteration so far: {passed_count} passing at "
            f"{coverage_achieved:.1f}% — snapshotted {len(manifest)} file(s)"
        )
        return

    if score < best_score:
        restored = 0
        unrestored: list[str] = []
        for src_str, snap_str in (best.get("files") or {}).items():
            try:
                if Path(snap_str).is_file():
                    shutil.copy2(snap_str, src_str)
                    restored += 1
            except OSError as exc:
                unrestored.append(f"{src_str} ({type(exc).__name__}: {exc})")
        if unrestored:
            raise _step_failed(
                "N5",
                f"restoring the best iteration failed for {len(unrestored)} "
                f"file(s), so the next revision would start from a mixed "
                f"state: {'; '.join(unrestored)}",
            )
        updates["previous_passed"] = best.get("passed", passed_count)
        updates["previous_coverage"] = best.get("coverage", coverage_achieved)
        updates["previous_green_failures"] = best.get("green_failures", [])
        updates["contract_tests"] = list(best.get("passing") or [])
        print(
            f"    [N5] iteration regressed ({passed_count} passing at "
            f"{coverage_achieved:.1f}% vs best {best.get('passed')} at "
            f"{best.get('coverage'):.1f}%) — restored {restored} file(s) from "
            f"the best iteration; revising from there instead"
        )


def _snapshot_untracked(repo_root) -> set[str]:
    """Untracked paths right now (#2048).

    A git that cannot run or that fails raises PhaseStepError with its exit
    code and stderr (#3585, ledger 0908 lines 1846 and 1849). It used to
    return None, so the droppings were never removed and the next iteration
    was judged against the last one's leftovers.
    """
    # -uall: without it git collapses an untracked directory to "dir/" and the
    # files inside never appear -- exactly where generated baselines land
    # (tests/visual/baselines/ is born whole during the run).
    try:
        result = subprocess.run(
            ["git", "status", "--porcelain", "-uall"],
            cwd=str(repo_root), capture_output=True, text=True,
            encoding="utf-8", errors="replace",
        )
    except OSError as exc:
        raise _step_failed(
            "N5",
            f"`git status` cannot run in {repo_root} to list the test run's "
            f"droppings: {type(exc).__name__}: {exc}",
        ) from exc
    if result.returncode != 0:
        raise _step_failed(
            "N5",
            f"`git status` failed in {repo_root} (exit {result.returncode}) "
            f"listing the test run's droppings: {(result.stderr or '').strip()[:300]}",
        )
    return {
        line[3:].strip().strip('"')
        for line in result.stdout.splitlines()
        if line.startswith("??")
    }


def _remove_test_run_droppings(repo_root, before: set[str]) -> None:
    """Delete untracked files a pytest run just created (#2048).

    Scope is exact: only paths untracked NOW that were not untracked BEFORE the
    run started. Implementation files are written by N4 before pytest ever
    runs, so they are in the before-set; anything newer was created by the test
    execution itself -- generated baselines, caches, stray outputs -- and
    carrying it into the next iteration makes iterations judge each other. The
    poisoning case: a generated visual test saved its baseline in iteration 1
    and every later iteration failed against it, unwinnable by revision.

    A snapshot git cannot take raises in `_snapshot_untracked` ("could not
    measure" is not "nothing was there" -- #2028's rule, now said and halted
    on rather than skipped). A dropping that cannot be removed is named, the
    rest are still removed, and then PhaseStepError is raised (#3585, ledger
    0908 line 1885): it used to be printed while the poison stayed.
    """
    after = _snapshot_untracked(repo_root)
    from pathlib import Path as _Path

    kept: list[str] = []
    for rel in sorted(after - before):
        target = _Path(repo_root) / rel
        try:
            if target.is_file():
                target.unlink()
                print(f"    [N5] removed test-run dropping: {rel}")
        except OSError as exc:
            kept.append(f"{rel} ({type(exc).__name__}: {exc})")
    if kept:
        raise _step_failed(
            "N5",
            f"{len(kept)} test-run dropping(s) could not be removed and would "
            f"be judged by the next iteration: {'; '.join(kept)}",
        )


#: #2443: image formats a visual test plausibly renders. Extension match is
#: deliberate -- the set of images the run drew IS the set worth showing.
_VISUAL_SAMPLE_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp", ".gif"}


def _preserve_visual_samples(
    repo_root, audit_dir_str: str
) -> tuple[str, list[str]]:
    """Copy the images this run drew into the run's lineage (#2443).

    #1902: a visual-regression baseline generated by the run under test is
    self-referential -- a systematically wrong render validates itself and
    stays green forever, and only a human looking at a picture breaks that
    loop. The tests render at the spec's own discriminating values, so the
    pictures worth showing are exactly the ones the run already drew.

    Runs at the full-suite gate, BEFORE #2048's droppings removal deletes
    generated images as iteration poison. Isolation and preservation are
    both right: the next iteration must not see these files, the operator
    must. Untracked AND modified image paths are taken, so a regenerated
    tracked baseline is preserved the same as a first-generation one.

    Returns (destination dir, copied relative paths); ("", []) when there
    is nothing to preserve or nowhere to put it. A git that cannot list the
    images, or an image that cannot be copied, raises PhaseStepError (#3585,
    ledger 0908 lines 1927, 1932 and 1956): a sample is the only check a
    self-referential baseline gets, and the run used to go on without it.
    The raise comes before the droppings removal, so the images stay in the
    worktree.
    """
    if not audit_dir_str:
        return "", []
    audit_dir = Path(audit_dir_str)
    if not audit_dir.exists():
        return "", []
    try:
        result = subprocess.run(
            ["git", "status", "--porcelain", "-uall"],
            cwd=str(repo_root), capture_output=True, text=True,
            encoding="utf-8", errors="replace",
        )
    except OSError as exc:
        raise _step_failed(
            "N5",
            f"`git status` cannot run in {repo_root} to find the visual "
            f"samples: {type(exc).__name__}: {exc}",
        ) from exc
    if result.returncode != 0:
        raise _step_failed(
            "N5",
            f"`git status` failed in {repo_root} (exit {result.returncode}) "
            f"finding the visual samples: {(result.stderr or '').strip()[:300]}",
        )
    images = sorted({
        line[3:].strip().strip('"')
        for line in result.stdout.splitlines()
        if len(line) > 3
        and Path(line[3:].strip().strip('"')).suffix.lower()
        in _VISUAL_SAMPLE_SUFFIXES
    })
    if not images:
        return "", []
    dest_root = audit_dir / "visual-samples"
    copied: list[str] = []
    for rel in images:
        src = Path(repo_root) / rel
        if not src.is_file():
            continue
        dest = dest_root / rel
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
        except OSError as exc:
            # Raised at the first failure, not after the loop as ledger 0908
            # line 1956 prescribed: the droppings removal that would delete
            # these images runs only after this returns, so every image the
            # run drew is still in the worktree for the operator.
            raise _step_failed(
                "N5",
                f"visual sample {rel} could not be preserved into {dest_root} "
                f"({len(copied)} of {len(images)} preserved before it; every "
                f"image is still in the worktree): {type(exc).__name__}: {exc}",
            ) from exc
        copied.append(rel)
    if not copied:
        return "", []
    return str(dest_root), copied


# "cannot import name 'render' from 'boostgauge.gauge'" — the shape pytest
# prints when a phase removed something an earlier phase published.
_MISSING_NAME_RE = re.compile(
    r"cannot import name ['\"](?P<name>[\w.]+)['\"] from ['\"](?P<module>[\w.]+)['\"]"
)
_MISSING_MODULE_RE = re.compile(
    r"No module named ['\"](?P<module>[\w.]+)['\"]"
)
_COLLECT_ERROR_RE = re.compile(r"ERROR collecting (?P<path>\S+)")


def describe_collection_failures(output: str, limit: int = 3) -> str:
    """Name what failed to import, from pytest's own output (#2035).

    Exit 2 is usually a collection failure, and pytest has already said which
    import broke. That was discarded, so a phase deleting a symbol an earlier
    phase published surfaced as "pytest test execution interrupted" with
    Error: unknown -- and diagnosing one took a manual worktree from a
    checkpoint commit plus a re-run by hand.

    Deliberately reports the symbol and its module rather than the traceback:
    "cannot import name render from boostgauge.gauge" is the whole diagnosis,
    and the phase that published `render` is then obvious.
    """
    if not output:
        return ""

    parts: list[str] = []
    seen: set[str] = set()

    for match in _MISSING_NAME_RE.finditer(output):
        item = f"{match.group('module')}.{match.group('name')} no longer exists"
        if item not in seen:
            seen.add(item)
            parts.append(item)
    for match in _MISSING_MODULE_RE.finditer(output):
        item = f"module {match.group('module')} not found"
        if item not in seen:
            seen.add(item)
            parts.append(item)

    if not parts:
        files = [m.group("path") for m in _COLLECT_ERROR_RE.finditer(output)]
        unique = list(dict.fromkeys(files))
        if unique:
            return f"Collection failed in: {', '.join(unique[:limit])}"
        return ""

    shown = "; ".join(parts[:limit])
    if len(parts) > limit:
        shown += f" (and {len(parts) - limit} more)"
    return f"Imports that no longer resolve: {shown}"


#: Source-root prefixes a planned path may carry, in dotted form -- the same
#: list `_classify_import_errors` strips (#1492, #1477).
_PLANNED_SOURCE_ROOTS = ("src.", "lib.", "source.", "python.", "apps.")


def _module_forms_of(planned_path: str) -> set[str]:
    """The module names a planned file answers to: raw and source-root-stripped.

    `src/boostgauge/collector.py` -> {`src.boostgauge.collector`,
    `boostgauge.collector`}; a package's `__init__.py` answers to the package.
    Parents are NOT included: `boostgauge` is not owned by a plan that adds
    `boostgauge/collector.py`, and a failure to import the package is not this
    plan's to repair.
    """
    dotted = planned_path.replace("/", ".").replace("\\", ".")
    if dotted.endswith(".py"):
        dotted = dotted[:-3]
    if dotted.endswith(".__init__"):
        dotted = dotted[: -len(".__init__")]
    forms = {dotted}
    for prefix in _PLANNED_SOURCE_ROOTS:
        if dotted.startswith(prefix):
            forms.add(dotted[len(prefix):])
    return forms


def collection_failures_the_plan_owns(
    output: str, files_to_modify: list[dict],
) -> tuple[list[tuple[str, str]], bool]:
    """(the broken imports a planned file owns, whether that is all of them) (#2893).

    Each owned entry is `("module.symbol" or "module", planned path)`. A
    `cannot import name S from M` is owned when M is a planned file's module;
    a `No module named M` is owned when M is a planned file's module (the
    file was never written). The boolean says whether EVERY collection
    failure in the output is owned -- the caller routes to the implementer
    only then, because a failure outside the plan is #2035's case and must
    still halt.
    """
    owners: dict[str, str] = {}
    for spec in files_to_modify or []:
        path = str(spec.get("path", "") or "")
        if not path.endswith(".py"):
            continue
        for form in _module_forms_of(path):
            owners[form] = path

    broken: list[tuple[str, str]] = []  # (item, module)
    seen: set[str] = set()
    for match in _MISSING_NAME_RE.finditer(output or ""):
        item = f"{match.group('module')}.{match.group('name')}"
        if item not in seen:
            seen.add(item)
            broken.append((item, match.group("module")))
    for match in _MISSING_MODULE_RE.finditer(output or ""):
        item = match.group("module")
        if item not in seen:
            seen.add(item)
            broken.append((item, item))

    owned = [(item, owners[module]) for item, module in broken if module in owners]
    return owned, bool(broken) and len(owned) == len(broken)


def plan_owned_collection_summary(
    owned: list[tuple[str, str]], output: str,
) -> str:
    """The repair task for N4, as one block the edit script can attribute (#2893).

    Names the module, the symbol and the planned path in the same block as
    pytest's own error line, so #2851's per-block attribution hands it to the
    file that owns the module and to no other.
    """
    importing = [m.group("path") for m in _COLLECT_ERROR_RE.finditer(output or "")]
    importer = list(dict.fromkeys(importing))[0] if importing else "the test suite"
    error_lines = [
        line.strip() for line in (output or "").splitlines()
        if _MISSING_NAME_RE.search(line) or _MISSING_MODULE_RE.search(line)
    ]
    lines: list[str] = []
    for item, path in owned:
        module, _, symbol = item.rpartition(".")
        if symbol and module in _module_forms_of(path):
            lines.append(
                f"Collection failed on a symbol this plan owns (#2893): "
                f"{importer} imports `{symbol}` from {module} ({path}), and "
                f"the module does not provide it."
            )
            lines.append(
                f"  Provide `{symbol}` in {path} -- define it there, or "
                f"re-export it from the module that defines it. The test "
                f"file is the contract; do not edit it."
            )
        else:
            lines.append(
                f"Collection failed on a module this plan owns (#2893): "
                f"{importer} imports {item} ({path}), and the file is not "
                f"there. Write {path} as the plan says."
            )
    for line in dict.fromkeys(error_lines):
        lines.append(f"  {line}")
    return "\n".join(lines)


def coverage_has_stagnated(
    coverage_achieved: float,
    previous_coverage: float,
    passed_count: int,
    previous_passed: int,
    current_green_failures: list[str],
    previous_green_failures: list[str],
) -> bool:
    """Whether this iteration earned another one (#2029, #2030).

    ONE decision, called from both branches of verify_green_phase. They carried
    near-identical copies of this check, and #2023 repaired only the branch
    whose symptom had been seen -- so the twin halted a plainly improving run on
    the very next live arc: 20 -> 22 passing, 3 -> 1 failing, 97.0% -> 98.0%,
    reported as stagnant. A duplicated guard is how a fix lands on one side
    only, so there is now nowhere for the two to disagree.

    Two things count that the old condition missed.

    Test outcomes are progress (#2029). The point of another iteration is that
    the last one moved something, and in the tests-failing branch the two guards
    immediately above compute exactly this and then it was thrown away.

    An improvement of exactly the threshold MEETS the threshold (#2030). The old
    `<= previous + 1.0` halted on a 1.0 point gain while printing
    "< 1% improvement", so the code and its own message described different
    rules.
    """
    if previous_coverage < 0:
        return False  # first iteration has nothing to compare against

    if coverage_achieved - previous_coverage >= COVERAGE_IMPROVEMENT_THRESHOLD:
        return False

    tests_improved = (
        (previous_passed >= 0 and passed_count > previous_passed)
        or (
            bool(previous_green_failures)
            and len(current_green_failures) < len(previous_green_failures)
        )
    )
    if tests_improved:
        print(
            f"    [N5] Coverage {previous_coverage:.1f}% -> {coverage_achieved:.1f}%, "
            f"but tests improved ({previous_passed} -> {passed_count} passing) — "
            f"continuing rather than halting."
        )
        return False

    return True


#: A coverage plateau halts on this many CONSECUTIVE non-improving iterations
#: (#2711). It was one, while the test-count guard beside it gave a nonzero
#: plateau two (#2062). boostgauge run-issue4-172600 halted on its first
#: comparison -- 72.0% -> 70.0% after a revision broke one test -- with four
#: iterations unspent and a best-iteration snapshot in hand, which is exactly
#: the state the next iteration exists to repair.
COVERAGE_PLATEAU_STRIKES = 2


def coverage_plateau_verdict(
    state: dict,
    coverage_achieved: float,
    previous_coverage: float,
    passed_count: int,
    previous_passed: int,
    current_green_failures: list[str],
    previous_green_failures: list[str],
) -> tuple[int, bool]:
    """(strikes after this iteration, halt now?) -- #2711.

    `coverage_has_stagnated` stays the ONE decision about whether an iteration
    moved anything (#2029, #2030). This wraps it with the plateau count the
    test-count guard already keeps: a stagnant iteration is a strike, an
    improving one clears the count, and the loop halts only once the plateau
    has persisted for COVERAGE_PLATEAU_STRIKES consecutive iterations. Both
    branches of verify_green_phase call this and nothing else, so there is
    still nowhere for the two to disagree.
    """
    strikes = int(state.get("coverage_plateau_strikes", 0) or 0)
    if not coverage_has_stagnated(
        coverage_achieved, previous_coverage, passed_count, previous_passed,
        current_green_failures, previous_green_failures,
    ):
        return 0, False
    strikes += 1
    if strikes < COVERAGE_PLATEAU_STRIKES:
        print(
            f"    [PLATEAU] Coverage {previous_coverage:.1f}% -> "
            f"{coverage_achieved:.1f}%: strike {strikes} of "
            f"{COVERAGE_PLATEAU_STRIKES}; one more revision to move it"
        )
    return strikes, strikes >= COVERAGE_PLATEAU_STRIKES


def _coverage_stagnant_message(
    previous_coverage: float, coverage_achieved: float, strikes: int
) -> str:
    # 'stagnant' is what the halt classifier matches (#1939); keep the word.
    return (
        f"Coverage stagnant: {previous_coverage:.1f}% -> {coverage_achieved:.1f}% "
        f"(< 1% improvement across {strikes + 1} iterations). "
        "Halting to prevent token waste."
    )


def count_plateau_verdict(
    state: dict, passed_count: int, previous_passed: int,
) -> tuple[int, bool]:
    """(strikes after this iteration, advise now?) -- the test-count guard.

    #2062: one strike for ZERO passing (the #457 import-death loop the guard
    was built for), two for a nonzero plateau. A repeated count is a strike,
    a changed one clears the count. #3086: both branches of verify_green_phase
    call this; the non-pytest branch kept a strikeless copy that fired on the
    first repeat.
    """
    strikes = state.get("count_plateau_strikes", 0)
    repeated = previous_passed >= 0 and passed_count == previous_passed
    if repeated:
        strikes += 1
    else:
        strikes = 0
    strikes_needed = 1 if passed_count == 0 else 2
    return strikes, repeated and strikes >= strikes_needed


def _count_stagnant_message(passed_count: int, failed_count: int, strikes: int) -> str:
    # 'stagnant' is what the halt classifier matches (#1939); keep the word.
    return (
        f"Test count stagnant: "
        f"{passed_count}/{passed_count + failed_count} passed "
        f"(unchanged across {strikes + 1} iterations)."
    )


def _align_plan_files_with_the_spec(
    state: TestingWorkflowState, repo_root: Path, test_files: list[str],
) -> list[str]:
    """Every plan-owned test file's twins carry the spec suite's text (#2912).

    run-issue4-135112: #2910 had released the plan file's `test_req_13` to
    the implementer, and the implementer read its failure -- `DID NOT RAISE
    OSError` -- as the implementation's fault, rewrote `make_collector` to
    raise `OSError`, failed the spec's copy, and was restored; twice. The
    copy is the spec's test by construction; the verifier makes it so before
    it measures, and reports what it aligned. Returns the relative paths it
    rewrote. No spec suite on disk aligns nothing, which is an answer.

    A spec suite or a plan file that cannot be read, and an aligned file that
    cannot be written, raise PhaseStepError (#3585, ledger 0908 lines 2249,
    2261 and 2270): each used to measure the drifted copy as it was, which is
    the state #2912 exists to prevent.
    """
    spec_suite = repo_root / "tests" / f"test_issue_{state.get('issue_number', 0)}.py"
    if not spec_suite.is_file():
        return []
    try:
        spec_source = spec_suite.read_text(encoding="utf-8")
    except OSError as exc:
        raise _step_failed(
            "N5",
            f"the spec suite {spec_suite} cannot be read to align the plan's "
            f"test files with it: {type(exc).__name__}: {exc}",
        ) from exc
    rewritten: list[str] = []
    for file_str in test_files or []:
        path = Path(file_str)
        if not path.is_file() or path.resolve() == spec_suite.resolve():
            continue
        try:
            plan_source = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise _step_failed(
                "N5",
                f"the plan test file {path} cannot be read to align it with "
                f"the spec suite: {type(exc).__name__}: {exc}",
            ) from exc
        aligned = align_spec_twins(plan_source, spec_source)
        if not aligned.aligned:
            continue
        try:
            path.write_text(aligned.source, encoding="utf-8")
        except OSError as exc:
            raise _step_failed(
                "N5",
                f"{path} cannot be written with the spec suite's copies of "
                f"{', '.join(aligned.aligned)}: {type(exc).__name__}: {exc}",
            ) from exc
        rel = str(path.relative_to(repo_root)).replace("\\", "/") if path.is_relative_to(repo_root) else str(path)
        print(
            f"    [N5] aligned {len(aligned.aligned)} test(s) in {rel} with the spec "
            f"suite's copies: {', '.join(aligned.aligned)} (#2912)"
        )
        if aligned.imports_added:
            print(f"    [N5] copied {len(aligned.imports_added)} import(s) from the spec suite into {rel}")
        rewritten.append(rel)
    return rewritten


def _verify_green_pytest_single(state: TestingWorkflowState) -> dict[str, Any]:
    # Get data from state
    test_files = state.get("test_files", [])
    # #3089: pytest's own target, from its config.
    coverage_target = _coverage_target(state, state.get("framework_config"))
    repo_root_str = state.get("repo_root", "")
    repo_root = Path(repo_root_str) if repo_root_str else get_repo_root()
    iteration_count = state.get("iteration_count", 0)

    # #2912: a plan file's copy of a spec test carries the spec's text before
    # anything is measured, so a drifted copy is never reported to N4.
    _align_plan_files_with_the_spec(state, repo_root, test_files)

    print(f"    Running pytest with coverage target: {coverage_target}%")

    # #4436: what the run changed comes first. It is what the gate judges, and
    # no base commit is a measurement that cannot be taken, so it halts before
    # the suite runs.
    label = _framework_label(TestFramework.PYTEST, state.get("framework_config"))
    try:
        changed = _changed_source_lines(
            state, TestFramework.PYTEST, state.get("framework_config"),
        )
        coverage_report = _fresh_coverage_report(repo_root)
    except CoverageReportError as e:
        return _halt_coverage_unreadable(label, e)

    # Determine coverage scope from implementation files: EVERY non-test
    # source file the run implements, never just the first (#2710).
    # run-issue4-172600 added collector.py and collectors/windows.py and was
    # graded on the abstract base alone; the sweep it existed to build was
    # never in the report.
    impl_files = state.get("implementation_files", [])
    coverage_targets: list[str] = []

    for impl_path in impl_files:
        # Skip test files (in tests/ directory)
        path_parts = Path(impl_path).parts
        if any(part.lower() in ("tests", "test") for part in path_parts):
            continue
        # Issue #265: Skip __init__.py - pytest-cov doesn't work with it
        if impl_path.endswith("__init__.py"):
            continue
        # Skip non-Python files (.gitkeep, .json, .yml, etc.)
        if not impl_path.endswith(".py"):
            print(f"    [N5] Skipping non-Python file for coverage: {impl_path}")
            continue
        rel_path = Path(impl_path).relative_to(repo_root) if repo_root else Path(impl_path)
        # Issue #474: Use helper that handles both packages and standalone scripts
        target = _path_to_cov_target(rel_path, repo_root)
        if target and target not in coverage_targets:
            coverage_targets.append(target)
    for directory in _measured_directories(changed):
        if directory not in coverage_targets:
            coverage_targets.append(directory)
    print(f"    Coverage module: {', '.join(coverage_targets) if coverage_targets else None}")

    result = run_pytest(
        test_files,
        coverage_module=coverage_targets or None,
        coverage_report=coverage_report,
        repo_root=repo_root,
        # #2893: one uncollectable file must not zero the measurement.
        continue_on_collection_errors=True,
    )
    exit_code = result["returncode"]
    output = result["stdout"] + "\n" + result["stderr"]
    parsed = result["parsed"]

    raw_coverage = parsed.get("coverage")
    shown_cov = f"{raw_coverage:.1f}%" if raw_coverage is not None else "not measured"
    print(f"    [N5] Results: {parsed.get('passed', 0)} passed, {parsed.get('failed', 0)} failed | "
          f"Whole-file coverage: {shown_cov} | Exit: {exit_code} "
          f"({describe_run_outcome(exit_code, parsed.get('failed'))})")

    # Save output to audit trail (#3585: a named audit dir that is gone halts)
    file_num = _save_phase_output(state, "N5", "green-phase.txt", output)

    passed_count = parsed.get("passed", 0)
    failed_count = parsed.get("failed", 0)
    error_count = parsed.get("errors", 0)
    # #4436 / #4312: the figure every route below reads. While tests fail
    # coverage decides nothing. When every test passed, an absent TOTAL row
    # (raw_coverage is None) halts below as a measurement failure, never 0.0%.
    coverage_achieved = float(raw_coverage) if raw_coverage is not None else 0.0
    verdict: ChangedLineCoverage | None = None

    # #2637: before any coverage arithmetic, establish that coverage was
    # MEASURED. A report with nothing in it used to yield 0.0, which is
    # indistinguishable from a genuinely untested module -- which is how 15
    # passing tests were routed to "test gap" while N4c, reading the same
    # empty report, found nothing to target and bounced back. Absence is a
    # measurement failure and halts as one, naming what was sought and what
    # the report held. It never blames the LLD or the spec, which is what the
    # stagnation halt did.
    # Three conditions, each of them narrowing this to the case it is for.
    #
    # * The run finished: exit 2 to 5 route below, and write no report.
    # * Tests passing and none failing -- while tests fail the run routes on
    #   the failures and never consults coverage.
    # * At least one test ACTUALLY RAN. Zero collected belongs to #2548's
    #   law, which names the collection error; that diagnosis is more specific
    #   and must not be preempted by a coverage complaint.
    if exit_code in (0, 1) and failed_count == 0 and error_count == 0 and passed_count > 0:
        try:
            if raw_coverage is None:
                raise CoverageReportError(
                    "pytest printed no coverage TOTAL row, so coverage was not measured"
                )
            verdict = _judge_coverage(
                state, repo_root, label, changed,
                lambda: read_coverage_py_report(coverage_report, repo_root),
                float(raw_coverage), coverage_target,
            )
        except CoverageReportError as e:
            _discard_coverage_report(coverage_report)
            reasons = read_coverage(output).reasons
            cause = f"{e}; coverage said: {'; '.join(reasons)}" if reasons else e
            _msg = _halt_coverage_unreadable(label, cause)["error_message"]
            return {
                "green_phase_output": output,
                "coverage_achieved": 0.0,
                "previous_passed": passed_count,
                "file_counter": file_num,
                "pytest_exit_code": exit_code,
                "iteration_count": iteration_count + 1,
                "next_node": "end",
                "error_message": _msg,
            }
        if verdict.judged:
            coverage_achieved = verdict.percent
    _discard_coverage_report(coverage_report)

    # #2867: the measurement rides the checkpoint it describes -- HEAD is the
    # post-impl commit N4 just cut -- so a later resume can prefer the best
    # preserved attempt over the newest.
    _n5_passed = int(passed_count or 0)
    _n5_failed = int(failed_count or 0)
    noted = _note_measurement(
        repo_root, _n5_passed, _n5_passed + _n5_failed, float(coverage_achieved or 0.0),
    )
    if noted is not None:
        return noted

    # Issue #292: Check exit code FIRST for routing decisions
    # Exit codes 4/5 mean scaffold is broken — not an implementation problem.
    # Route back to N2 to regenerate tests instead of looping through N4.
    if exit_code in (EXIT_USAGEERROR, EXIT_NOTESTSCOLLECTED):
        reason = describe_exit_code(exit_code)
        print(f"    [EXIT CODE {exit_code}] {reason} — routing to re-scaffold")

        log_workflow_execution(
            target_repo=repo_root,
            issue_number=state.get("issue_number", 0),
            workflow_type="testing",
            event="green_phase_scaffold_error",
            details={"exit_code": exit_code, "reason": reason, "iteration": iteration_count},
        )

        return {
            "green_phase_output": output,
            "coverage_achieved": 0,
            "file_counter": file_num,
            "pytest_exit_code": exit_code,
            "iteration_count": iteration_count + 1,
            "next_node": "N2_scaffold_tests",
            "error_message": "",
        }

    if exit_code in (EXIT_INTERRUPTED, EXIT_INTERNALERROR):
        reason = describe_exit_code(exit_code)

        # #2893: a collection failure on a symbol the plan OWNS is the loop's
        # own work, not #2035's regression. run-issue4-012341: the scaffold's
        # named red-phase import (#2888) asked boostgauge.collector for
        # `_psutil_cmdline`, the plan's collector.py did not provide it, and
        # pytest said so with the module, the symbol and the path -- which is
        # exactly what the edit script needs to add a one-line re-export.
        # Ending the workflow there threw that away. When EVERY broken import
        # resolves to a planned file, the failure is handed to N4 as a named
        # repair; one outside the plan still halts below, as #2035 intends.
        owned, all_owned = collection_failures_the_plan_owns(
            output, state.get("files_to_modify") or []
        )
        if exit_code == EXIT_INTERRUPTED and owned and all_owned:
            names = ", ".join(item for item, _ in owned)
            print(
                f"    [N5] collection failed on a symbol the plan owns: "
                f"{names} -- handing it to the implementer (#2893)"
            )
            return {
                "green_phase_output": output,
                "coverage_achieved": 0,
                "previous_coverage": 0,
                "previous_passed": 0,
                "previous_green_failures": [],
                "test_failure_summary": plan_owned_collection_summary(owned, output),
                "file_counter": file_num,
                "pytest_exit_code": exit_code,
                "iteration_count": iteration_count + 1,
                "next_node": "N4_implement_code",
                "error_message": "",
            }

        print(f"    [EXIT CODE {exit_code}] {reason} — stopping workflow")

        # #2035: exit 2 is usually a COLLECTION failure, and pytest has already
        # said exactly which import broke. That detail was discarded, so a phase
        # that deleted a symbol an earlier phase published surfaced as
        # "pytest test execution interrupted" with Error: unknown -- diagnosing
        # one took a manual worktree from a checkpoint commit and a re-run by
        # hand. Everything below was in the output all along.
        broken = describe_collection_failures(output)
        detail = f" {broken}" if broken else ""
        if broken:
            print(f"    [EXIT CODE {exit_code}] {broken}")

        # #2338: end AT the best measured state rather than on the wreckage.
        # The snapshot existed and nothing consulted it, so the worktree a
        # resume picks up was the worst point the run reached.
        restored = restore_best_on_failure(state)
        if restored:
            detail += f" Restoring the best measured state: {restored}."

        return {
            "green_phase_output": output,
            "coverage_achieved": 0,
            "file_counter": file_num,
            "pytest_exit_code": exit_code,
            "iteration_count": iteration_count,
            "next_node": "end",
            "error_message": (
                f"Green phase stopped: pytest {reason} "
                f"(exit code {exit_code}).{detail}"
            ),
        }

    # Analyze results (exit codes 0 and 1): the counts and the coverage figure
    # are read above, ahead of the measurement note.

    # Stagnation detection: coverage must improve by >=1% each iteration
    previous_coverage = state.get("previous_coverage", -1.0)
    max_iterations = state.get("max_iterations", DEFAULT_MAX_ITERATIONS)

    # Issue #498: Build concise failure summary for N4 feedback
    failure_summary = _build_failure_summary(output)

    # #2893: with --continue-on-collection-errors the suite runs past a broken
    # file and pytest exits 1 -- and then the short summary says only
    # `ERROR tests/test_issue_4.py`, while `_extract_traceback_blocks` reads
    # the FAILURES section and never ERRORS. Run 31 of boostgauge #4 spent an
    # iteration rewriting every file without the one line it needed. The
    # owned collection failure rides the summary as the same one-block repair
    # task the exit-2 route hands N4, ahead of everything else, so #2851's
    # attribution sends it to the file that owns the module.
    owned_collection, _ = collection_failures_the_plan_owns(
        output, state.get("files_to_modify") or []
    )
    if owned_collection:
        print(
            "    [N5] collection failed on a symbol the plan owns: "
            + ", ".join(item for item, _ in owned_collection)
            + " -- carried in the repair task (#2893)"
        )
        task = plan_owned_collection_summary(owned_collection, output)
        failure_summary = f"{task}\n\n{failure_summary}" if failure_summary else task

    # Issue #501: Extract failed test names for identity-based stagnation
    current_green_failures = _extract_failed_test_names(output)

    # #2546: a zero needs a denominator -- zero collected is a COLLECTION
    # failure, never a pass and never a coverage problem. #3085: the guard is
    # one helper both green branches call.
    total_collected = passed_count + failed_count + error_count
    if total_collected == 0:
        return _zero_collected_route(
            state, runner_name="pytest", output=output, repo_root=repo_root,
            file_num=file_num, iteration_count=iteration_count,
            exit_code=exit_code, carried={"pytest_exit_code": exit_code},
        )

    # Check for failures
    if failed_count > 0 or error_count > 0:
        # #2841: at the cap, an iteration that improved on the last earns one
        # more, up to the ceiling. The grant travels in state (below).
        if iteration_count + 1 >= max_iterations:
            granted = _cap_grace(
                state, iteration_count, max_iterations, passed_count, coverage_achieved
            )
            if granted is not None:
                max_iterations = granted
        # Check if we've exhausted iterations
        if iteration_count + 1 >= max_iterations:
            print(f"    [ERROR] Max iterations ({max_iterations}) reached with {failed_count} failures")
            error_msg = _with_the_stall(
                f"Green phase failed after {max_iterations} iterations: {failed_count} tests still failing",
                state,
            )
            return {
                "green_phase_output": output,
                "coverage_achieved": coverage_achieved,
                "previous_coverage": coverage_achieved,
                "previous_passed": passed_count,
                "previous_green_failures": current_green_failures,
                "test_failure_summary": failure_summary,
                "file_counter": file_num,
                "pytest_exit_code": exit_code,
                "iteration_count": iteration_count + 1,
                "next_node": "end",
                "error_message": error_msg,
            }

        # Stagnation check: if passed count unchanged from previous iteration, halt.
        # Catches 0/N->0/N loops (e.g., circular imports, total import failures).
        #
        # #2062: two strikes for ZERO passing (the #457 import-death loop this
        # guard was built for), three for a nonzero plateau. Five boostgauge #2
        # runs halted on the SECOND identical count with three iterations
        # unspent -- and the first of those seconds was judged while the
        # revision was starving on a 2000-char feedback window (#2058). With
        # full-cause feedback now flowing, one identical count is one revision
        # that did not move the needle, not proof no revision can.
        # #3086: the rule is count_plateau_verdict, which the non-pytest
        # branch calls too.
        previous_passed = state.get("previous_passed", -1)
        plateau_strikes, count_stagnant = count_plateau_verdict(
            state, passed_count, previous_passed,
        )
        if count_stagnant:
            # #2723: advisory. It says what it sees and does not route. The
            # iteration cap checked above and the circuit breaker below are
            # what end this loop, and both are budgets.
            stagnant_msg = advised(
                "impl.stagnation.test_count",
                _count_stagnant_message(passed_count, failed_count, plateau_strikes),
            )
            print(f"    [STAGNANT] {stagnant_msg}")

        # Issue #501: Identity-based stagnation — same tests failing across iterations.
        # Catches cases where pass count fluctuates but the SAME tests keep failing.
        #
        # #2064: a repeated failing set is a FIXED POINT, not just fatigue. Both
        # tests and impl are regenerated from the same spec that causes their
        # disagreement, so a deterministic drafter reproduces the exact failure
        # set — six boostgauge #2 runs repeated their counts to the digit. The
        # first repeat now breaks the symmetry instead of halting: the tests
        # become a frozen contract (the passing ones prove they can run) and N4
        # rewrites ONLY the implementation to satisfy them. Halt on the third
        # identical set, when the symmetry-break has had its chance.
        previous_green_failures = state.get("previous_green_failures", [])
        identity_stagnant = (
            bool(current_green_failures)
            and bool(previous_green_failures)
            and current_green_failures == sorted(previous_green_failures)
        )
        identity_strikes = state.get("identity_plateau_strikes", 0)
        if identity_stagnant:
            identity_strikes += 1
        else:
            identity_strikes = 0

        # #2347: freezing the tests as the contract is right when the tests
        # are correct and the implementation is not. It is exactly inverted
        # when a test cannot pass on this platform under ANY implementation --
        # then "rewrite the implementation until it does" is a loop with no
        # bottom, and the strike counter is a timer on it rather than an exit.
        #
        # Measured twice independently (run-issue7-192332, run-issue7-231606):
        # N4c generated a test patching os.name to "posix" and calling code
        # that reaches Path.home(), which raises UnsupportedOperation on
        # Windows. The second run had 100% coverage and was one unsatisfiable
        # test away from a clean pass.
        unsatisfiable = _unsatisfiable_test_failures(output)
        if identity_stagnant and unsatisfiable:
            names = ", ".join(sorted(unsatisfiable)[:3])
            message = (
                f"Test(s) failing for a reason no implementation can fix: "
                f"{names}. These fail on an environment or platform error "
                f"rather than an assertion, so freezing them as the contract "
                f"would point the loop at rewriting correct code. The TEST is "
                f"the wrong side here -- fix or remove it, then resume."
            )
            print(f"    [N5] {message}")
            return {
                "green_phase_output": output,
                "coverage_achieved": coverage_achieved,
                "previous_coverage": coverage_achieved,
                "previous_passed": passed_count,
                "previous_green_failures": current_green_failures,
                "test_failure_summary": failure_summary,
                "file_counter": file_num,
                "pytest_exit_code": exit_code,
                "iteration_count": iteration_count + 1,
                "next_node": "end",
                "error_message": f"{DETERMINISTIC_FAILURE}: {message}",
            }
        if identity_stagnant and identity_strikes >= 2:
            # #2723: advisory. Same sentence, no routing.
            stagnant_msg = advised(
                "impl.stagnation.test_identity",
                f"Test identity stagnant: same {len(current_green_failures)} "
                f"test(s) failing across {identity_strikes + 1} iterations "
                f"(tests were frozen for the retry).",
            )
            print(f"    [STAGNANT] {stagnant_msg}")
        if identity_stagnant:
            # #2066: the armed break LOOPS BACK HERE, before any further guard.
            # The first version printed this and fell through -- the coverage
            # guard then saw the same flat numbers and halted the run before
            # the frozen iteration ever executed. A break that never runs is
            # the old halt with extra words. If the frozen attempt also fails
            # to move anything, the NEXT pass halts through the normal guards,
            # which is the break having had its chance.
            print(
                f"    [N5] same {len(current_green_failures)} test(s) failing again — "
                f"freezing tests as the contract; next revision rewrites only the "
                f"implementation (strike {identity_strikes})"
            )
            return {
                "green_phase_output": output,
                "coverage_achieved": coverage_achieved,
                "previous_coverage": coverage_achieved,
                "previous_passed": passed_count,
                "previous_green_failures": current_green_failures,
                "test_failure_summary": failure_summary,
                "file_counter": file_num,
                "pytest_exit_code": exit_code,
                "iteration_count": iteration_count + 1,
                "next_node": "N4_implement_code",
                "error_message": "",
                "count_plateau_strikes": plateau_strikes,
                "identity_plateau_strikes": identity_strikes,
                "freeze_tests": True,
                # #2905: no restore on this path; the latest output governs.
                "contract_tests": [],
            }

        # Stagnation check: one shared decision, see coverage_has_stagnated,
        # counted as strikes by coverage_plateau_verdict (#2711).
        # Skip when passed_count == 0: coverage is vacuously 100% with no passing
        # tests, so the metric is meaningless. The test-count check above handles that case.
        coverage_strikes = int(state.get("coverage_plateau_strikes", 0) or 0)
        if passed_count > 0:
            coverage_strikes, coverage_halt = coverage_plateau_verdict(
                state, coverage_achieved, previous_coverage, passed_count,
                previous_passed, current_green_failures, previous_green_failures,
            )
            if coverage_halt:
                # #2723: advisory. This is the guard that ended run
                # run-issue4-172600 -- the furthest any run has reached, green
                # phase with three passing at 72% -- with four iterations
                # unspent. It now says so and lets the iteration cap decide.
                print("    [STAGNANT] " + advised(
                    "impl.stagnation.coverage",
                    _coverage_stagnant_message(
                        previous_coverage, coverage_achieved, coverage_strikes
                    ),
                ))

        # Circuit breaker check before looping
        should_trip, trip_reason = check_circuit_breaker(state)
        if should_trip:
            print(f"    {trip_reason}")
            return {
                "green_phase_output": output,
                "coverage_achieved": coverage_achieved,
                "previous_coverage": coverage_achieved,
                "previous_passed": passed_count,
                "previous_green_failures": current_green_failures,
                "test_failure_summary": failure_summary,
                "file_counter": file_num,
                "pytest_exit_code": exit_code,
                "iteration_count": iteration_count + 1,
                "next_node": "end",
                "error_message": trip_reason,
            }

        print(f"    [N5] Iteration {iteration_count + 1}/{max_iterations} | "
              f"Tests: {passed_count}/{passed_count + failed_count} passed | "
              f"Coverage: {coverage_achieved:.1f}% (was {previous_coverage:.1f}%) | "
              f"Target: {coverage_target}%")

        log_workflow_execution(
            target_repo=repo_root,
            issue_number=state.get("issue_number", 0),
            workflow_type="testing",
            event="green_phase_failed",
            details={
                "passed": passed_count,
                "failed": failed_count,
                "errors": error_count,
                "iteration": iteration_count,
            },
        )

        # Loop back to implementation with failure feedback
        updates = {
            "green_phase_output": output,
            "coverage_achieved": coverage_achieved,
            "previous_coverage": coverage_achieved,
            "previous_passed": passed_count,
            "previous_green_failures": current_green_failures,
            "test_failure_summary": failure_summary,
            "file_counter": file_num,
            "pytest_exit_code": exit_code,
            "iteration_count": iteration_count + 1,
            "next_node": "N4_implement_code",
            "error_message": "",
            "count_plateau_strikes": plateau_strikes,
            "identity_plateau_strikes": identity_strikes,
            "coverage_plateau_strikes": coverage_strikes,
            "freeze_tests": identity_stagnant,
        }
        # #2841: a granted cap must reach the routers, which read it from state.
        updates["max_iterations"] = max_iterations
        _hill_climb(state, repo_root, passed_count, coverage_achieved,
                    current_green_failures, updates,
                    passing_tests=sorted(passing_test_ids(output)))
        return updates

    # Check coverage. #4436: of the lines the run changed; a run with none to
    # judge has no shortfall, whatever the whole-file figure says (R2).
    if verdict is not None and verdict.judged and coverage_achieved < coverage_target:
        # R4: the shortfall names its lines, to whoever reads this next.
        named = _shortfall_summary(verdict, coverage_target)
        print(f"    [N5] {named}")
        failure_summary = f"{named}\n\n{failure_summary}" if failure_summary else named
        # #2841: the same grace for a loop still gaining coverage.
        if iteration_count + 1 >= max_iterations:
            granted = _cap_grace(
                state, iteration_count, max_iterations, passed_count, coverage_achieved
            )
            if granted is not None:
                max_iterations = granted
        # Check if we've exhausted iterations
        if iteration_count + 1 >= max_iterations:
            print(f"    [ERROR] Max iterations ({max_iterations}) reached with {coverage_achieved:.1f}% coverage")
            return {
                "green_phase_output": output,
                "coverage_achieved": coverage_achieved,
                "previous_coverage": coverage_achieved,
                "previous_passed": passed_count,
                "previous_green_failures": current_green_failures,
                "test_failure_summary": failure_summary,
                "uncovered_changed_lines": verdict.uncovered,
                "coverage_module": coverage_targets,
                "file_counter": file_num,
                "pytest_exit_code": exit_code,
                "iteration_count": iteration_count + 1,
                "next_node": "end",
                "error_message": f"Green phase failed after {max_iterations} iterations: coverage {coverage_achieved:.1f}% < target {coverage_target}%. {named}",
            }

        # Stagnation check: one shared decision, see coverage_has_stagnated,
        # counted as strikes by coverage_plateau_verdict (#2711).
        previous_passed = state.get("previous_passed", -1)
        previous_green_failures = state.get("previous_green_failures", [])
        coverage_strikes, coverage_halt = coverage_plateau_verdict(
            state, coverage_achieved, previous_coverage, passed_count,
            previous_passed, current_green_failures, previous_green_failures,
        )
        if coverage_halt:
            # #2723: advisory, same as the sibling above.
            print("    [STAGNANT] " + advised(
                "impl.stagnation.coverage",
                _coverage_stagnant_message(
                    previous_coverage, coverage_achieved, coverage_strikes
                ),
            ))

        # Circuit breaker check before looping
        should_trip, trip_reason = check_circuit_breaker(state)
        if should_trip:
            print(f"    {trip_reason}")
            return {
                "green_phase_output": output,
                "coverage_achieved": coverage_achieved,
                "previous_coverage": coverage_achieved,
                "previous_passed": passed_count,
                "previous_green_failures": current_green_failures,
                "test_failure_summary": failure_summary,
                "uncovered_changed_lines": verdict.uncovered,
                "coverage_module": coverage_targets,
                "file_counter": file_num,
                "pytest_exit_code": exit_code,
                "iteration_count": iteration_count + 1,
                "next_node": "end",
                "error_message": trip_reason,
            }

        print(f"    [N5] Iteration {iteration_count + 1}/{max_iterations} | "
              f"Tests: {passed_count}/{passed_count + failed_count} passed | "
              f"Coverage: {coverage_achieved:.1f}% (was {previous_coverage:.1f}%) | "
              f"Target: {coverage_target}%")

        log_workflow_execution(
            target_repo=repo_root,
            issue_number=state.get("issue_number", 0),
            workflow_type="testing",
            event="green_phase_low_coverage",
            details={
                "coverage": coverage_achieved,
                "target": coverage_target,
                "iteration": iteration_count,
            },
        )

        # #2327: every test passes and the shortfall is in lines no test
        # reaches, so this is a TEST gap, not an implementation gap. It used
        # to route to N4_implement_code, which is worse than useless: the
        # cheapest edit that raises statement coverage is to DELETE the
        # uncovered code, and the uncovered code is characteristically the
        # error handling the spec mandates. The loop was pointed at removing
        # it, and nothing downstream would have noticed.
        #
        # Route to test-side additions instead. The implementation is not
        # touched on this path at all.
        print(
            f"    [N5] all {passed_count} test(s) pass; coverage "
            f"{coverage_achieved:.1f}% < {coverage_target}% target -- this is "
            f"a test gap, routing to test additions (never to implementation)"
        )
        updates = {
            "green_phase_output": output,
            "coverage_achieved": coverage_achieved,
            "previous_coverage": coverage_achieved,
            "previous_passed": passed_count,
            "previous_green_failures": current_green_failures,
            "test_failure_summary": failure_summary,
            "uncovered_changed_lines": verdict.uncovered,  # #4436: N4c's lines
            "coverage_module": coverage_targets,
            "file_counter": file_num,
            "pytest_exit_code": exit_code,
            "iteration_count": iteration_count + 1,
            "coverage_gap_framework": "pytest",  # #4246: N4c's to fill
            "next_node": "N4c_augment_tests",
            "error_message": "",
            # All tests pass here; a count plateau is a failing-branch concept.
            "count_plateau_strikes": 0,
            "identity_plateau_strikes": 0,
            "coverage_plateau_strikes": coverage_strikes,
            "freeze_tests": False,
            # #2841: a granted cap must reach the routers.
            "max_iterations": max_iterations,
        }
        _hill_climb(state, repo_root, passed_count, coverage_achieved,
                    current_green_failures, updates,
                    passing_tests=sorted(passing_test_ids(output)))
        return updates

    # Success: all tests pass and coverage meets target
    print(f"    [N5] Green phase PASSED: {passed_count} tests, {coverage_achieved:.1f}% coverage")
    judged_keys = {
        "coverage_judged": bool(verdict and verdict.judged),
        "uncovered_changed_lines": {},
    }

    # #2919: the green state is the best state, and it is snapshotted before
    # anything downstream can regress from it. run-issue4-141929 went green
    # at 48 tests / 97 %, the full-suite check routed a collection error to
    # N4, N4's patch broke the suite, and the hill-climb restored the best
    # it knew -- 38 tests at 90 %, from before the coverage stage -- because
    # this path never called it. The ten coverage tests were re-derived on
    # every pass through here.
    green_updates: dict[str, Any] = {}
    _hill_climb(state, repo_root, passed_count, coverage_achieved,
                current_green_failures, green_updates,
                passing_tests=sorted(passing_test_ids(output)))

    # --------------------------------------------------------------------------
    # Issue #842: Full suite regression gate — run ONCE after new tests pass.
    # #3087: one gate for every framework, `_full_suite_gate`.
    # --------------------------------------------------------------------------
    if not state.get("full_suite_validated", False):
        gate = _full_suite_gate(
            state, repo_root, TestFramework.PYTEST, None, iteration_count, max_iterations,
        )
        if gate is not None:
            return {
                **green_updates,
                **judged_keys,
                "green_phase_output": output,
                "coverage_achieved": coverage_achieved,
                "previous_coverage": coverage_achieved,
                "previous_passed": passed_count,
                "previous_green_failures": [],
                "file_counter": file_num,
                "pytest_exit_code": exit_code,
                "iteration_count": iteration_count + 1,
                **gate,
            }
    # --------------------------------------------------------------------------

    # --------------------------------------------------------------------------
    # Issue #562: Skip audit gate — validate skipped tests post-run
    # --------------------------------------------------------------------------
    skipped_count = parsed.get("skipped", 0)
    skip_audit = _validate_skip_audit(output)
    if skip_audit["skip_count"] > 0:
        if skip_audit["critical_count"] == 0:
            print(f"    [SKIP-GATE] {skip_audit['skip_count']} skipped test(s) (none critical)")

        log_workflow_execution(
            target_repo=repo_root,
            issue_number=state.get("issue_number", 0),
            workflow_type="testing",
            event="skip_audit",
            details={
                "skip_count": skip_audit["skip_count"],
                "critical_count": skip_audit["critical_count"],
                "critical_tests": skip_audit["critical_tests"],
                "gate_passed": skip_audit["gate_passed"],
            },
        )
        if not skip_audit["gate_passed"]:
            # #3585 (ledger 0908 line 3192): a skipped security, auth, payment
            # or critical test is a check that did not run. It used to be a
            # WARNING and the phase passed anyway.
            raise _step_failed(
                "N5",
                f"the skip-audit gate fails: {skip_audit['critical_count']} "
                f"critical test(s) were skipped, so what they check was never "
                f"checked: {', '.join(skip_audit['critical_tests'])}",
            )
    # --------------------------------------------------------------------------

    log_workflow_execution(
        target_repo=repo_root,
        issue_number=state.get("issue_number", 0),
        workflow_type="testing",
        event="green_phase_complete",
        details={
            "passed": passed_count,
            "coverage": coverage_achieved,
            "iterations": iteration_count,
            "skipped": skipped_count,
        },
    )

    # Check if E2E should be skipped
    if state.get("skip_e2e"):
        return {
            **green_updates,
            **judged_keys,
            "green_phase_output": output,
            "coverage_achieved": coverage_achieved,
            "previous_coverage": coverage_achieved,
            "previous_passed": passed_count,
            "previous_green_failures": [],
            "test_failure_summary": "",
            "full_suite_validated": True,
            "full_suite_regressions": [],
            "file_counter": file_num,
            "pytest_exit_code": exit_code,
            "skip_audit": skip_audit,
            "next_node": "N7_finalize",  # Skip E2E
            "error_message": "",
        }

    return {
        **green_updates,
        **judged_keys,
        "green_phase_output": output,
        "coverage_achieved": coverage_achieved,
        "previous_coverage": coverage_achieved,
        "previous_passed": passed_count,
        "previous_green_failures": [],
        "test_failure_summary": "",
        "full_suite_validated": True,
        "full_suite_regressions": [],
        "file_counter": file_num,
        "pytest_exit_code": exit_code,
        "skip_audit": skip_audit,
        "next_node": "N6_e2e_validation",
        "error_message": "",
    }




def _note_measurement(
    repo_root: Path | str | None, passed: int, total: int, coverage: float,
) -> dict[str, Any] | None:
    """Note N5's result on the checkpoint it measured (#2867), or N5's halt.

    None when the note was written. When git cannot write it,
    ``record_measurement`` has already said so at ERROR and raised
    ``CheckpointError`` (#3810); this returns the halt, routed to HALT by
    ``route_after_green``, which alerts. The note is what a later resume reads
    to start from the best attempt, so a run that cannot leave it stops
    rather than leaving a resume to pick the newest attempt unawares.
    """
    try:
        record_measurement(repo_root, passed, total, coverage)
    except CheckpointError as error:
        return {
            "next_node": "end",
            "error_message": (
                f"[N5] the measurement ({passed} passing of {total}, "
                f"{coverage:.1f}% coverage) could not be noted on the "
                f"checkpoint it measured, so a later resume could not choose "
                f"the best attempt: {error}"
            ),
        }
    return None


def _halt_coverage_unreadable(label: str, error: Exception | str) -> dict[str, Any]:
    """The green phase's halt when a run whose tests all passed has no
    coverage measurement it can read (#4246): the report is missing or
    broken, a changed file is not in it, or what the run changed cannot be
    established (#4436). Never 0% in its place, and never zero changed lines:
    a figure no report backs would be read as a test gap, or as nothing to
    judge. Routed to HALT, which alerts."""
    message = (
        f"COVERAGE MEASUREMENT FAILED: [N5] {label}: {error}. No percentage "
        f"exists to judge. This is a harness or measurement defect, not a "
        f"test gap and not a defect in the LLD or spec (#4246)."
    )
    print(f"    [N5] ERROR {message}", file=sys.stderr)
    return {"next_node": "end", "error_message": message}


def _halt_runner_failed(node: str, label: str, error: Exception) -> dict[str, Any]:
    """Halt when a test runner raises RunnerError or CoverageReportError (#4309).

    Writes one ERROR line to stderr and returns error_message so the router
    sends the run to HALT (preserving halt state, recovery plan, and alert).
    """
    message = f"[{node}] Runner error for {label}: {type(error).__name__}: {error}"
    print(f"    [{node}] ERROR {message}", file=sys.stderr)
    return {"next_node": "end", "error_message": message}


def _halt_full_suite_gate(label: str, why: str, node: str = "N5") -> dict[str, Any]:
    """The gate's halt when the whole suite cannot run, or collects nothing
    (#3087). A gate that cannot run cannot be told from one that passed, so
    `full_suite_validated` says False and the run stops (ADR 0236)."""
    message = (
        f"{DETERMINISTIC_FAILURE}: [{node}] the full-suite regression gate cannot "
        f"run for {label}: {why}. A gate that cannot run cannot be told from "
        f"one that passed, so the run stops here (#3087)."
    )
    print(f"    [{node}] ERROR {message}")
    return {
        "full_suite_validated": False,
        "full_suite_regressions": [],
        "next_node": "end",
        "error_message": message,
    }


def _vitest_empty_project_note(
    repo_root: Path,
    framework_config: dict | None,
    label: str,
) -> str | None:
    """Return the R2 skip note when a Vitest project's static include matches no files (#4696).

    Returns None when the config cannot be statically resolved (R4: run Vitest as
    today so #3087 decides) or when at least one file matches (R3: run Vitest).
    """
    working_dir = (framework_config or {}).get("working_directory")
    project_dir = (
        repo_root / working_dir
        if working_dir and working_dir != "."
        else repo_root
    )
    if not project_dir.is_dir():
        return None
    resolution = try_resolve_vitest_locations(project_dir, label=label)
    if resolution.locations is None:
        return None
    if resolution.locations.matching_files():
        return None
    globs = ", ".join(resolution.locations.include)
    return f"no test files: {label} includes {globs}, which match no file in this tree"


def _full_suite_gate(
    state: TestingWorkflowState,
    repo_root: Path,
    framework: TestFramework,
    framework_config: dict | None,
    iteration_count: int,
    max_iterations: int,
    node: str = "N5",
    skipped_projects: list[str] | None = None,
) -> dict[str, Any] | None:
    """Issue #842's full-suite regression gate, for every framework (#3087).

    `node` is the step running it, for its lines: N5, or N8.5 once the
    review's tests and the docs are written (#4523).

    Run ONCE after the targeted tests pass. Catches regressions in existing
    tests that the targeted test run misses. The framework's whole suite runs
    in its own directory: `run_pytest([])` for pytest, and for Jest, Vitest
    and Playwright the runner with no test paths, which runs every test its
    project configures.

    For Vitest (#4696): before running Vitest, count files matching its
    statically resolved `include`/`exclude` globs. When zero files match, print
    and record the `no test files:` note and pass for that project without
    invoking Vitest. When files match or the config cannot be statically
    resolved, Vitest runs as today so #3087 decides.

    Returns None when the whole suite ran and passed (or was skipped as empty
    under #4696). Otherwise the gate's own state updates, which the caller
    merges into its return: a regression goes back to N4 with its names (#842,
    #2914, #2920); a suite that cannot run, or that collects nothing, halts.
    """
    label = _framework_label(framework, framework_config)
    if framework == TestFramework.VITEST:
        empty_note = _vitest_empty_project_note(repo_root, framework_config, label)
        if empty_note is not None:
            print(f"    [{node}] {empty_note}")
            if skipped_projects is not None and empty_note not in skipped_projects:
                skipped_projects.append(empty_note)
            return None
    is_pytest = framework == TestFramework.PYTEST
    print(
        f"    [{node}] Running full test suite regression check"
        + ("" if is_pytest else f" ({label})") + "..."
    )
    # #2048: iterations must be independent. boostgauge #2's generated
    # visual test wrote its baseline PNG on first run; the revise loop then
    # changed the renderer, and every later iteration failed RMS-diff
    # against the stale baseline forever -- "2 regressions" became "same 4
    # failing, stagnant" without the model having any way to win. Files a
    # test RUN creates are droppings, not implementation: N4 writes its
    # files before the suite starts, so anything new afterwards was made by
    # the run itself and is removed before the next iteration judges.
    droppings_before = _snapshot_untracked(repo_root)
    if is_pytest:
        full_result = run_pytest([], repo_root=repo_root)
        full_output = full_result["stdout"] + "\n" + full_result["stderr"]
        full_parsed = full_result["parsed"]
        full_exit = full_result["returncode"]
    else:
        try:
            runner = get_runner(
                framework, str(repo_root),
                working_directory=(framework_config or {}).get("working_directory"),
            )
            # #4686: this run measures nothing, so it asks for no coverage
            # provider, only for what running the suite needs.
            runner.require_dependencies(measure_coverage=False)
        except (ValueError, OSError) as e:
            return _halt_full_suite_gate(
                label, f"its runner cannot run: {type(e).__name__}: {e}", node,
            )
        try:
            full_run = runner.run_tests(test_paths=None)
        except (CoverageReportError, RunnerError) as e:
            return _halt_full_suite_gate(
                label, f"its runner failed: {type(e).__name__}: {e}", node,
            )
        full_output = full_run["raw_output"]
        full_parsed = full_run
        full_exit = full_run["exit_code"]
    # #2443: copy rendered images into the lineage BEFORE the droppings
    # removal deletes them -- announced below only when the suite is
    # clean, since that is the moment the leg's baselines stand accepted.
    sample_dir, sample_files = _preserve_visual_samples(
        repo_root, state.get("audit_dir", "")
    )
    _remove_test_run_droppings(repo_root, droppings_before)
    full_failed = full_parsed.get("failed", 0)
    full_errors = full_parsed.get("errors", 0)
    full_passed = full_parsed.get("passed", 0)

    # #3087: a whole suite that collected nothing is not a clean suite.
    if full_passed + full_failed + full_errors == 0:
        cause = _summarize_collection_failure(full_output) or "no error line captured"
        return _halt_full_suite_gate(
            label, f"its whole suite collected 0 tests (exit {full_exit}): {cause}", node,
        )

    # #3585 (ledger 0908 line 3098): an exit that says the run failed while
    # the parse found no failure is a run the gate cannot read -- pytest's
    # 2 (interrupted), 3 (internal error) or 4 (usage), or a runner's -1
    # (timeout, missing command). It used to read as "no regressions".
    if full_exit != 0 and full_failed == 0 and full_errors == 0:
        cause = _summarize_collection_failure(full_output) or "no error line captured"
        return _halt_full_suite_gate(
            label,
            f"its whole suite ended with exit {full_exit} but reported no "
            f"failure ({full_passed} passed), so it cannot be read as clean: {cause}",
            node,
        )

    if full_failed > 0 or full_errors > 0:
        regression_summary = (
            _build_failure_summary(full_output) if is_pytest
            else full_output[-MAX_FAILURE_SUMMARY_CHARS:]
        )
        regression_names = _extract_failed_test_names(full_output)
        # #2914: a collection error's cause leads the summary, so
        # attribution reaches the file that owns it rather than the test
        # files that tripped over it.
        collection_cause = collection_error_blocks(full_output)
        if collection_cause:
            regression_summary = (collection_cause + "\n\n" + regression_summary).strip()
            print(
                f"    [{node}] Full suite: collection failed ({full_errors} error(s)); "
                f"nothing ran -- routing the cause to N4 (#2914)"
            )

        # Check for stagnation: same regressions across 2 iterations → halt
        previous_regressions = state.get("full_suite_regressions", [])
        if previous_regressions and sorted(regression_names) == sorted(previous_regressions):
            # #2048: name them. "same 4 test(s)" sent the diagnosis to a
            # manual worktree + full-suite re-run; the names were in hand.
            named = ", ".join(regression_names[:4])
            if len(regression_names) > 4:
                named += f" (and {len(regression_names) - 4} more)"
            # #2723: advisory. The route below already sends the same
            # regressions back to N4 with their names; halting here only
            # decided that a second look was not worth paying for, which
            # is a budget's decision and not this gate's.
            print("    [STAGNANT] " + advised(
                "impl.stagnation.full_suite",
                f"Full suite regression stagnant: same "
                f"{len(regression_names)} test(s) failing across "
                f"iterations: {named}.",
            ))

        print(f"    [{node}] Full suite ({label}): {full_failed + full_errors} regression(s) "
              f"detected ({full_passed} passed) — routing back to N4")

        log_workflow_execution(
            target_repo=repo_root,
            issue_number=state.get("issue_number", 0),
            workflow_type="testing",
            event="full_suite_regression",
            details={
                "framework": label,
                "full_passed": full_passed,
                "full_failed": full_failed,
                "full_errors": full_errors,
                "regression_names": regression_names[:10],
            },
        )

        # #2920: a regression found after green is a new task with a
        # small budget of its own, not the last breath of the loop's.
        repair_cap = _full_suite_repair_grace(state, iteration_count, max_iterations)
        repair_passes = int(state.get("full_suite_repair_passes", 0) or 0)
        return {
            "test_failure_summary": regression_summary,
            "full_suite_validated": False,
            "full_suite_regressions": regression_names,
            "full_suite_repair_passes": repair_passes + 1,
            "max_iterations": repair_cap if repair_cap is not None else max_iterations,
            "next_node": "N4_implement_code",
            "error_message": "",
        }

    print(f"    [{node}] Full suite ({label}): {full_passed} tests passed — no regressions")

    # #2443: the leg's baselines stand accepted here. Name the preserved
    # samples out loud -- a sample discoverable only by knowing where to
    # look is the state #1902 established as the hazard.
    if sample_dir:
        shown = ", ".join(sample_files[:4])
        if len(sample_files) > 4:
            shown += f" (and {len(sample_files) - 4} more)"
        print(
            f"    [N5] visual samples preserved for review: {sample_dir} "
            f"({len(sample_files)} file(s): {shown})"
        )
    return None


def _stop_rank(res: dict[str, Any]) -> int:
    """Which framework's stop decides the route, lowest first (#4516).

    A halt ends the run whatever the others said. A coverage gap comes last,
    because tests are not added to code another framework says is failing.
    Equal ranks keep the frameworks' order.
    """
    if res.get("error_message") or res.get("next_node") == "end":
        return 0
    if res.get("next_node") == "N4c_augment_tests":
        return 2
    return 1


def _every_frameworks_failures(stopped: list[dict[str, Any]]) -> dict[str, str]:
    """What each failing framework said, for N4 and for a halt (#4516).

    A framework with no summary of its own is read from its output, or its
    failures would vanish beside a framework that has one.
    """
    failing = [res for res in stopped if _stop_rank(res) < 2]
    joined: dict[str, str] = {}
    summaries = [
        (res.get("test_failure_summary") or res.get("green_phase_output") or "").strip()
        for res in failing
    ]
    if len(summaries) > 1:
        joined["test_failure_summary"] = "\n\n".join(s for s in summaries if s)
    reasons = list(dict.fromkeys(
        res["error_message"] for res in failing if res.get("error_message")
    ))
    if len(reasons) > 1:
        joined["error_message"] = "; ".join(reasons)
    return joined


def _late_files_named(state: TestingWorkflowState, summary: str) -> list[str]:
    """The files the review wrote after N5 that `summary` names, repository-
    relative, in the order the review wrote them (#4523)."""
    repo_root = Path(state.get("repo_root") or ".")
    named: list[str] = []
    for path in state.get("generated_test_files") or {}:
        rel = os.path.relpath(path, repo_root) if os.path.isabs(path) else path
        rel = rel.replace("\\", "/")
        if rel in summary and rel not in named:
            named.append(rel)
    return named


def _late_files_to_repair(
    state: TestingWorkflowState, regressions: list[str], summary: str,
) -> list[str]:
    """The files written after N5 that N4 may change to repair the suite.

    A file a failure outside it names, as a target's lint test names the
    files it found faults in. A test the review wrote that itself fails is
    evidence against the implementation and stays as written: handing it to
    N4 would let the run pass the review by editing it.
    """
    failing = {name.split("::")[0].replace("\\", "/") for name in regressions}
    return [rel for rel in _late_files_named(state, summary) if rel not in failing]


@_halts_on_a_failed_step("N8.5", "green_phase_output")
def verify_final_suite(state: TestingWorkflowState) -> dict[str, Any]:
    """N8.5: the full suite again, over what N7.5 and N8 wrote (#4523).

    N5's full-suite gate runs before the adversarial review writes its tests
    and before N8 writes the docs, so nothing checked those files: a real run
    passed all fourteen steps and its PR failed CI on 21 ruff findings in the
    adversarial tests, which the target's own lint test reported. This runs
    the same gate for every framework once more before N9 lands the run.

    A regression goes to N4, as N5's does, and the late files a failure names
    from outside become N4's to change. The iteration cap and the repair grace
    bound the loop, and the halt at the cap names the files. A gate that
    cannot run halts.
    """
    gate_log("[N8.5] Running the full suite over what the review and the docs wrote...")
    if state.get("mock_mode"):
        return {"next_node": "N9_cleanup", "error_message": "", "late_failures": []}
    try:
        legs = _framework_legs(state) + _gate_only_legs(state)
    except FrameworkLegError as e:
        return _halt_legs_cannot_run("N8.5", "green_phase_output", e)
    repo_root = Path(state["repo_root"]) if state.get("repo_root") else get_repo_root()
    iteration_count = state.get("iteration_count", 0)
    max_iterations = state.get("max_iterations", DEFAULT_MAX_ITERATIONS)

    failing: list[dict[str, Any]] = []
    skipped_projects: list[str] = list(state.get("full_suite_skipped_projects") or [])
    for leg in legs:
        gate = _full_suite_gate(
            state, repo_root, leg.framework, leg.config, iteration_count, max_iterations,
            node="N8.5",
            skipped_projects=skipped_projects,
        )
        if gate is None:
            continue
        if gate.get("error_message"):
            return gate
        failing.append(gate)

    if not failing:
        print("    [N8.5] The full suite passes with the review's tests and the docs in place")
        out: dict[str, Any] = {"next_node": "N9_cleanup", "error_message": "", "late_failures": []}
        if skipped_projects:
            out["full_suite_skipped_projects"] = skipped_projects
        return out

    summary = "\n\n".join(g.get("test_failure_summary", "") for g in failing).strip()
    regressions = [name for g in failing for name in g.get("full_suite_regressions", [])]
    late = _late_files_named(state, summary)
    repair = _late_files_to_repair(state, regressions, summary)
    files = list(state.get("files_to_modify") or [])
    planned = {f.get("path") for f in files}
    files.extend(
        {
            "path": rel, "change_type": "Modify",
            "description": "Repair what the target's own suite reports in this file (#4523).",
        }
        for rel in repair if rel not in planned
    )
    if late:
        print(
            f"    [N8.5] the failures name file(s) written after the green phase: "
            f"{', '.join(late)}"
            + (f"; N4 may now change {', '.join(repair)}" if repair else "")
        )
    return {
        **failing[0],
        "test_failure_summary": summary,
        "full_suite_regressions": regressions,
        "files_to_modify": files,
        "late_failures": late,
        "iteration_count": iteration_count + 1,
    }


@_halts_on_a_failed_step("N5", "green_phase_output")
def verify_green_phase(state: TestingWorkflowState) -> dict[str, Any]:
    """N5: Verify all tests pass (TDD green phase).

    #4236: every framework of the run (`framework_configs`) runs its own
    test files in its own directory, and the run goes on only when every one
    passes. A framework no test file of this run belongs to still runs its
    whole suite at the full-suite gate (#3087). One that cannot run, or a
    test file no framework owns, halts the phase. #3585: so does any step
    under it that raises PhaseStepError. #4437: the gate runs every framework
    the project has, whichever ones the LLD named. #4516: every framework
    runs in every green phase, and N4 and a halt hear from all of them.
    """
    gate_log("[N5] Verifying green phase (all tests should pass)...")

    if state.get("mock_mode"):
        return _mock_verify_green_phase(state)

    try:
        legs = _framework_legs(state) + _gate_only_legs(state)
        multi = len(legs) > 1
        if multi:
            _preflight_legs(state, legs)
    except FrameworkLegError as e:
        return _halt_legs_cannot_run("N5", "green_phase_output", e)
    if multi and not any(leg.test_files for leg in legs):
        print("    [GUARD] BLOCKED: No test files to run")
        return {"error_message": "GUARD: No test files generated"}

    aggregated_output = ""
    aggregated_passed = 0
    aggregated_failed = 0
    aggregated_errors = 0
    aggregated_total = 0
    min_coverage = 100.0
    min_unjudged = 100.0  # #4436: reported when no framework had a line to judge
    any_judged = False
    highest_exit = 0
    file_counter = state.get("file_counter", 0)
    final_next_node = None
    iteration_count = state.get("iteration_count", 0)
    previous_passed = state.get("previous_passed", 0)
    previous_coverage = state.get("previous_coverage", 0.0)
    already_validated = bool(state.get("full_suite_validated", False))
    validated: list[bool] = []
    whole_suite_only: list[_Leg] = []
    skipped_projects: list[str] = list(state.get("full_suite_skipped_projects") or [])
    merged: dict[str, Any] = {}
    stopped: list[dict[str, Any]] = []

    for leg in legs:
        if multi and not leg.test_files:
            # #4436: a framework with no test in this run and no changed
            # source has nothing to judge. One whose source the run did change
            # is judged like any other, on the suite it has: no test file here
            # means the run names none, not that nothing reaches those lines.
            try:
                changed = (
                    _changed_source_lines(state, leg.framework, leg.config)
                    if measures_lines(leg.framework) else {}
                )
            except CoverageReportError as e:
                return _halt_coverage_unreadable(leg.label, e)
            if not changed:
                _no_targeted_tests("N5", "green", state, leg)
                whole_suite_only.append(leg)
                continue
            print(
                f"    [N5] {leg.label}: no test file of this run belongs to it, "
                f"and the run changed its source; judged on its whole suite (#4436)"
            )
        leg_state = _leg_state(state, leg) if multi else state

        if leg.framework != TestFramework.PYTEST:
            res = _verify_green_non_pytest(leg_state, leg.config, leg.framework)
        else:
            res = _verify_green_pytest_single(leg_state)
        if multi:
            res = _rejoin_leg_files(state, leg, res)

        aggregated_output += f"=== Framework: {leg.label} ===\n"
        aggregated_output += res.get("green_phase_output", "") + "\n\n"

        trr = res.get("test_run_result", {})
        if trr:
            aggregated_passed += trr.get("passed", 0)
            aggregated_failed += trr.get("failed", 0)
            aggregated_errors += trr.get("errors", 0)
            aggregated_total += trr.get("total", 0)

        file_counter = max(file_counter, res.get("file_counter", 0))
        state["file_counter"] = file_counter

        if "iteration_count" in res:
            iteration_count = max(iteration_count, res["iteration_count"])
        if "previous_passed" in res:
            previous_passed = max(previous_passed, res["previous_passed"])
        if "previous_coverage" in res:
            previous_coverage = max(previous_coverage, res["previous_coverage"])

        exit_code = res.get("pytest_exit_code", 0)
        highest_exit = max(highest_exit, exit_code)
        validated.append(bool(res.get("full_suite_validated", False)))
        for note in res.get("full_suite_skipped_projects") or []:
            if note not in skipped_projects:
                skipped_projects.append(note)
        merged.update(res)

        next_node = res.get("next_node")

        if next_node in ("N4_implement_code", "N4c_augment_tests", "end", "N2_scaffold_tests") or res.get("error_message"):
            # #4516: the frameworks after this one still run. Returning here
            # left a second framework's failures unseen until the first was
            # green, so a run could spend its whole budget on one of them.
            stopped.append(res)
            continue

        # #3585 (ledger 0908 line 3310): a framework that passed must say
        # what coverage it reached. A result without the figure used to count
        # as 100%, so the run's minimum could pass on a number nobody measured.
        if res.get("coverage_achieved") is None:
            raise _step_failed(
                "N5",
                f"{leg.label}'s green result carries no coverage figure, so "
                f"the run's coverage cannot be judged",
            )
        # #4436: a framework with no changed line has a whole-file figure,
        # which reports and does not judge, so it is no part of the run's
        # minimum while any framework has lines to judge.
        if res.get("coverage_judged", True):
            any_judged = True
            min_coverage = min(min_coverage, res["coverage_achieved"])
        else:
            min_unjudged = min(min_unjudged, res["coverage_achieved"])

        if not final_next_node:
            final_next_node = next_node

    if stopped:
        route = min(stopped, key=_stop_rank)
        merged.update(route)
        merged["green_phase_output"] = aggregated_output
        merged["file_counter"] = file_counter
        if route.get("next_node") == "N2_scaffold_tests" or highest_exit:
            merged["pytest_exit_code"] = highest_exit
        if "iteration_count" not in route and iteration_count:
            merged["iteration_count"] = iteration_count
        if multi:
            # An earlier framework's clean gate does not validate the run
            # while this one fails: only this framework's own result, or
            # what the state already held, stands (#4236).
            merged["full_suite_validated"] = route.get("full_suite_validated", already_validated)
            merged.update(_every_frameworks_failures(stopped))
        return merged

    if not any_judged:
        min_coverage = min_unjudged
    merged["coverage_judged"] = any_judged

    # #3087: a framework with no test in this run still has its whole suite
    # run, once, after every targeted framework is green.
    if not already_validated:
        max_iterations = state.get("max_iterations", DEFAULT_MAX_ITERATIONS)
        for leg in whole_suite_only:
            repo_root_str = state.get("repo_root", "")
            repo_root = Path(repo_root_str) if repo_root_str else get_repo_root()
            gate = _full_suite_gate(
                state, repo_root, leg.framework, leg.config,
                state.get("iteration_count", 0), max_iterations,
                skipped_projects=skipped_projects,
            )
            if gate is not None:
                merged.update(gate)
                merged["green_phase_output"] = aggregated_output
                merged["coverage_achieved"] = min_coverage
                merged["file_counter"] = file_counter
                merged["pytest_exit_code"] = highest_exit
                merged["iteration_count"] = state.get("iteration_count", 0) + 1
                if skipped_projects:
                    merged["full_suite_skipped_projects"] = skipped_projects
                return merged
            validated.append(True)

    merged["green_phase_output"] = aggregated_output
    merged["coverage_achieved"] = min_coverage
    merged["previous_coverage"] = previous_coverage
    merged["previous_passed"] = previous_passed
    merged["file_counter"] = file_counter
    merged["pytest_exit_code"] = highest_exit
    merged["test_run_result"] = {
        "passed": aggregated_passed,
        "failed": aggregated_failed,
        "errors": aggregated_errors,
        "total": aggregated_total,
    }
    merged["full_suite_validated"] = all(validated)
    merged["full_suite_regressions"] = []
    if skipped_projects:
        merged["full_suite_skipped_projects"] = skipped_projects
    merged["next_node"] = final_next_node or "N6_e2e_validation"
    merged["error_message"] = ""
    return merged


def _verify_red_non_pytest(
    state: TestingWorkflowState,
    framework_config: dict,
    framework: TestFramework,
) -> dict[str, Any]:
    """Red phase verification for non-pytest frameworks (Playwright/Jest/Vitest).

    Issue #381: Uses the runner registry to execute tests. In red phase,
    ALL tests should fail (none should pass).
    """
    test_files = state.get("test_files", [])
    repo_root_str = state.get("repo_root", "")
    repo_root = Path(repo_root_str) if repo_root_str else get_repo_root()

    if not test_files:
        print("    [GUARD] BLOCKED: No test files to run")
        return {"error_message": "GUARD: No test files generated"}

    print(f"    Running {framework.value} on {len(test_files)} test file(s)...")

    try:
        runner = get_runner(
            framework, str(repo_root),
            working_directory=framework_config.get("working_directory"),  # #3707
        )
        runner.require_dependencies()  # #4236: never start a suite that cannot run
    except (ValueError, EnvironmentError) as e:
        message = f"Runner unavailable for {framework.value}: {e}"
        print(f"    [N3] ERROR {message}")
        return {"error_message": message}

    try:
        result = runner.run_tests(test_paths=test_files)
    except (CoverageReportError, RunnerError) as e:
        return _halt_runner_failed("N3", framework.value, e)

    output = result["raw_output"]
    passed = result["passed"]
    failed = result["failed"]
    errors = result["errors"]
    exit_code = result["exit_code"]

    print(f"    Results: {passed} passed, {failed} failed, {errors} errors")
    print(f"    Exit code: {exit_code}")

    # Save output to audit trail (#3585: the pytest twin's rule, one helper)
    file_num = _save_phase_output(state, "N3", "red-phase.txt", output)

    # Red phase: ALL tests must fail
    if passed > 0:
        # #2805 ports #2337/#2542/#2670 here. #2796 could not, because the
        # two deciding helpers filtered planned files on `.py` and this
        # path's are .ts/.tsx/.js/.jsx -- so both selected nothing and could
        # never return True. What was missing was not effort but a fact:
        # which extensions a framework's IMPLEMENTATION uses.
        # `framework_detector.SOURCE_EXTENSIONS` is that fact, enumerated per
        # `TestFramework` member and enforced closed by its own test.
        #
        # Same three readings as the pytest twin, in the same order.
        suffixes = source_extensions(framework)
        if _implementation_already_exists(state, suffixes):
            marker = read_red_marker(state)
            if marker:
                print(
                    f"    [N3] {passed} test(s) pass -- red was verified at "
                    f"this stage entry ({marker.get('verified_at', '?')}), so "
                    f"the passing tests are this run's own progress."
                )
            else:
                print(
                    f"    [N3] {passed} test(s) pass, and files this run's "
                    f"prior attempt wrote are present in the worktree."
                )
            log_workflow_execution(
                target_repo=repo_root,
                issue_number=state.get("issue_number", 0),
                workflow_type="testing",
                event="red_phase_implementation_present",
                details={"passed": passed, "failed": failed + errors,
                         "retry": True, "red_marker": bool(marker)},
            )
            return {
                "red_phase_output": output,
                "file_counter": file_num,
                "test_run_result": dict(result),
                "error_message": "",
                "next_node": "N5_verify_green",
                # #2897: same as the pytest twin -- this route skips N4.
                **_register_prior_attempt_files(state, suffixes),
            }

        if _base_ships_the_implementation(state, suffixes) and (failed + errors) > 0:
            print(
                f"    [N3] {passed} test(s) pass at entry on a Modify issue "
                f"-- the base ships every planned file, so they are "
                f"base-satisfied regression guards, not an anomaly (#2670)."
            )
            log_workflow_execution(
                target_repo=repo_root,
                issue_number=state.get("issue_number", 0),
                workflow_type="testing",
                event="red_phase_base_satisfied",
                details={"passed": passed, "failed": failed, "errors": errors},
            )
            return {
                "red_phase_output": output,
                "file_counter": file_num,
                "test_run_result": dict(result),
                "error_message": "",
                "next_node": "N4_implement_code",
            }

        # Nothing explains them: the implementation predates the stage. That
        # is deterministic on an unchanged worktree, which is why it carries
        # the token -- without it the orchestrator retried a reproducible
        # result, the twelve-second three-attempt loop #2337 removed from the
        # pytest path and #2796 stopped here.
        print(f"    [GUARD] WARNING: {passed} tests passed unexpectedly!")
        print(
            "    No red-entry marker and no prior-attempt writes explain "
            "them: the implementation existed BEFORE this stage entered."
        )
        return {
            "red_phase_output": output,
            "file_counter": file_num,
            "test_run_result": dict(result),
            "error_message": (
                f"{DETERMINISTIC_FAILURE}: Red phase failed: {passed} tests "
                f"passed unexpectedly, and neither a red-entry marker nor "
                f"this run's own prior writes explain them -- the "
                f"implementation existed before this stage entered. Tests "
                f"should fail before implementation exists (#2542)."
            ),
            "next_node": "END",
        }

    total_red = failed + errors
    if total_red == 0 and exit_code < 0:
        # #3585 (ledger 0908 line 3416): the runner reports a timeout, a
        # missing command or an OS error as exit -1 with nothing run. That is
        # a crash, not a scaffold that collected nothing, and re-scaffolding
        # cannot repair it.
        raise _step_failed(
            "N3",
            f"{framework.value} crashed before running a test (exit "
            f"{exit_code}): {output.strip()[-300:] or '(no output)'}",
        )
    if total_red == 0:
        # #2767: same reroute as the pytest path above, and bounded by the
        # same cap. Leaving the non-pytest path halting would make the fix a
        # property of the framework the run happens to use.
        print("    [GUARD] No tests ran -- rerouting to the scaffolder; "
              "the scaffold cap decides when to stop (#2767)")
        return {
            "red_phase_output": output,
            "file_counter": file_num,
            "test_run_result": dict(result),
            "error_message": "",
            "next_node": "N2_scaffold_tests",
        }

    print(f"    Red phase PASSED: {total_red} tests failed as expected ({framework.value})")

    log_workflow_execution(
        target_repo=repo_root,
        issue_number=state.get("issue_number", 0),
        workflow_type="testing",
        event="red_phase_complete",
        details={
            "failed": failed,
            "errors": errors,
            "exit_code": exit_code,
            "framework": framework.value,
        },
    )

    return {
        "red_phase_output": output,
        "file_counter": file_num,
        "test_run_result": dict(result),
        "next_node": "N4_implement_code",
        "error_message": "",
    }


def _with_the_stall(message: str, state: TestingWorkflowState) -> str:
    """The iteration cap's reason, with why N4's last pass changed nothing (#4515).

    #4694 R3: a NO-EDIT that named a file outside the plan is reported here
    too, file by file, whether or not the last pass changed anything; the
    stall text already carries it when it did not.
    """
    stall = state.get("nothing_changed", "")
    reason = f"{message}. {stall}" if stall else message
    outside = state.get("declines_outside_plan") or []
    if outside and not stall:
        reason = f"{reason}. {declines_outside_plan_text(outside)}"
    return reason


def _first_compiler_error(output: str) -> str:
    """The first line of a typecheck's output that reports an error (#4515)."""
    for line in output.splitlines():
        if "error" in line.lower():
            return line.strip()
    return output.strip()[:300] or "(no output)"


def _verify_green_non_pytest(
    state: TestingWorkflowState,
    framework_config: dict,
    framework: TestFramework,
) -> dict[str, Any]:
    """Green phase verification for non-pytest frameworks (Playwright/Jest/Vitest).

    Issue #381: Uses the runner registry to execute tests. Handles both
    line-based coverage (Jest/Vitest) and scenario-based coverage (Playwright).
    Preserves stagnation detection and circuit breaker logic.
    """
    test_files = state.get("test_files", [])
    coverage_target = _coverage_target(state, framework_config)  # #3089: its own
    repo_root_str = state.get("repo_root", "")
    repo_root = Path(repo_root_str) if repo_root_str else get_repo_root()
    iteration_count = state.get("iteration_count", 0)
    max_iterations = state.get("max_iterations", DEFAULT_MAX_ITERATIONS)
    total_scenarios = state.get("total_scenarios", 0)

    print(f"    Running {framework.value} with coverage target: {coverage_target}%")
    label = _framework_label(framework, framework_config)

    try:
        runner = get_runner(
            framework, str(repo_root),
            working_directory=framework_config.get("working_directory"),  # #3707
        )
        runner.require_dependencies()  # #4236: never start a suite that cannot run
    except (ValueError, EnvironmentError) as e:
        message = f"Runner unavailable for {framework.value}: {e}"
        print(f"    [N5] ERROR {message}")
        return {"error_message": message}

    # Compute coverage based on coverage_type
    coverage_type = framework_config.get("coverage_type")
    if isinstance(coverage_type, str):
        try:
            coverage_type = CoverageType(coverage_type)
        except ValueError as exc:
            # #3585 (ledger 0908 line 3599): it used to measure lines instead.
            raise _step_failed(
                "N5",
                f"{label}'s coverage_type "
                f"{coverage_type!r} is not one of "
                f"{', '.join(t.value for t in CoverageType)}, so the coverage "
                f"gate cannot tell what to measure",
            ) from exc

    # #4436: what the run changed comes first, as on the pytest path, and each
    # changed file is named to the report, so one no test loads reads as a
    # real zero. Scenario coverage names no line, so there is nothing to ask.
    changed: dict[str, set[int]] = {}
    include: dict[str, list[str]] = {}
    if coverage_type != CoverageType.SCENARIO:
        try:
            changed = _changed_source_lines(state, framework, framework_config)
        except CoverageReportError as e:
            return _halt_coverage_unreadable(label, e)
        directory = framework_config.get("working_directory") or "."
        if changed:
            include["coverage_include"] = [
                os.path.relpath(path, directory).replace("\\", "/") for path in sorted(changed)
            ]

    # #4246: Jest and Vitest measure line coverage on this run; it used to be
    # left off, so every run read 0%. A run whose tests all pass and whose
    # report cannot be read stops here, naming the report.
    try:
        result = runner.run_tests(
            test_paths=test_files,
            measure_coverage=coverage_type != CoverageType.SCENARIO,
            **include,
        )
    except CoverageReportError as e:
        return _halt_coverage_unreadable(label, e)
    except RunnerError as e:
        return _halt_runner_failed("N5", label, e)

    output = result["raw_output"]
    passed = result["passed"]
    failed = result["failed"]
    errors = result["errors"]
    exit_code = result["exit_code"]

    # #4436: the gate reads `coverage_achieved`. For a framework that measures
    # lines it is the coverage of the lines the run changed, once every test
    # has passed. A framework with none to judge keeps the whole-file figure
    # as a report (R2, R3); scenario coverage has no lines and is as it was.
    verdict: ChangedLineCoverage | None = None
    if coverage_type == CoverageType.SCENARIO:
        # Playwright: coverage = passed / owned scenarios (#4267, #4309: ValueError halts)
        try:
            owned_scenarios = _owned_scenarios_for_leg(
                state, framework, framework_config, str(repo_root),
            )
            scenario_denominator = (
                len(owned_scenarios) if owned_scenarios is not None else total_scenarios
            )
            coverage_achieved = (
                runner.compute_scenario_coverage(result, scenario_denominator) * 100.0
            )
        except ValueError as e:
            return _halt_coverage_unreadable(label, e)
        shown_coverage = f"{coverage_achieved:.1f}%"
    else:
        # Jest/Vitest: line coverage the run measured. None while tests fail
        # or none ran: coverage decides nothing on those routes, and the 0.0
        # recorded for them is said to be unmeasured (#4246).
        measured = result.get("coverage_percent")
        coverage_achieved = float(measured) if measured is not None else 0.0
        shown_coverage = (
            f"{coverage_achieved:.1f}%" if measured is not None
            else "not measured while tests fail or none ran"
        )
        # A non-zero exit with no failure is its own halt, below (#3585).
        if measured is not None and exit_code == 0:
            try:
                verdict = _judge_coverage(
                    state, repo_root, label, changed,
                    lambda: runner.read_line_coverage(),
                    coverage_achieved, coverage_target,
                )
            except CoverageReportError as e:
                return _halt_coverage_unreadable(label, e)
            if verdict.judged:
                coverage_achieved = verdict.percent
    coverage_judged = verdict is None or verdict.judged

    # #4523: the project's own lint, once every test has passed. The target's
    # CI runs it and this phase did not, so a real run passed every step and
    # its PR failed on a `prefer-const` in a test file. A failed lint counts as
    # one failure, as a failed typecheck does, and goes to N4 the same way.
    lint_failed = False
    if exit_code == 0 and passed > 0 and failed == 0 and errors == 0:
        lint = runner.run_lint()
        if lint is not None:
            lint_failed = True
            failed = 1
            result = {
                **result,
                "failed": 1,
                "failure_summary": (
                    f"Every test passed, and the project's lint (`{lint.command}`) "
                    f"failed with exit {lint.exit_code}. Fix what it reports:\n"
                    f"{lint.output.strip()}"
                ),
                "lint_failed": True,
            }
            output = f"{output}\n\n{lint.output}"

    # #4515: the runner counts a failed typecheck as one failure so the phases
    # read it as failing, and no test has run behind that count.
    no_test_ran = bool(result.get("typecheck_failed"))
    failure_summary = result.get("failure_summary", "")
    if no_test_ran:
        print(f"    [N5] Typecheck failed (exit {exit_code}, {framework.value}); no test ran")
    elif lint_failed:
        print(f"    [N5] {passed} passed, and the project's lint failed ({framework.value})")
    else:
        print(f"    [N5] Results: {passed} passed, {failed} failed | "
              f"Whole-file coverage: {shown_coverage} | Exit: {exit_code} ({framework.value})")

    # #3585 (ledger 0908 line 3592): the runner reports a timeout, a missing
    # command or an OS error as exit -1. That is a crash, never a collection
    # the implementer can repair, and nothing it measured is worth noting.
    if exit_code < 0:
        raise _step_failed(
            "N5",
            f"{framework.value} crashed (exit {exit_code}): "
            f"{output.strip()[-300:] or '(no output)'}",
        )

    # #2867: same as the pytest path -- the measurement rides the checkpoint.
    noted = _note_measurement(
        repo_root, int(passed or 0), int(passed or 0) + int(failed or 0),
        float(coverage_achieved or 0.0),
    )
    if noted is not None:
        return noted

    # Save output to audit trail (#3585: the pytest twin's rule, one helper)
    file_num = _save_phase_output(state, "N5", "green-phase.txt", output)

    # Stagnation detection
    previous_coverage = state.get("previous_coverage", -1.0)
    previous_passed = state.get("previous_passed", -1)

    # #3085: zero collected is a collection failure, never a coverage
    # shortfall -- the same guard, the same helper, as the pytest branch.
    if passed + failed + errors == 0:
        return _zero_collected_route(
            state, runner_name=framework.value, output=output, repo_root=repo_root,
            file_num=file_num, iteration_count=iteration_count,
            exit_code=exit_code, carried={"test_run_result": dict(result)},
        )

    # #3585 (ledger 0908 line 3592): an exit that says the run failed while
    # the parse found no failure is a run nothing can read as green. It
    # used to pass on the parse alone.
    if exit_code != 0 and failed == 0 and errors == 0:
        raise _step_failed(
            "N5",
            f"{framework.value} ended with exit {exit_code} but reported no "
            f"failure ({passed} passed), so the run cannot be read as green: "
            f"{output.strip()[-300:] or '(no output)'}",
        )

    if failed > 0 or errors > 0:
        if iteration_count + 1 >= max_iterations:
            if no_test_ran:
                still_failing = (
                    f"the typecheck still fails, so no test ran ({framework.value}): "
                    f"{_first_compiler_error(output)}"
                )
            elif lint_failed:
                still_failing = (
                    f"the project's lint still fails, though every test passes "
                    f"({framework.value})"
                )
            else:
                still_failing = f"{failed} tests still failing ({framework.value})"
            error_msg = _with_the_stall(
                f"Green phase failed after {max_iterations} iterations: {still_failing}",
                state,
            )
            print(f"    [ERROR] {error_msg}")
            return {
                "green_phase_output": output,
                "test_failure_summary": failure_summary,
                "coverage_achieved": coverage_achieved,
                "previous_coverage": coverage_achieved,
                "previous_passed": passed,
                "file_counter": file_num,
                "test_run_result": dict(result),
                "iteration_count": iteration_count + 1,
                "next_node": "end",
                "error_message": error_msg,
            }

        # Stagnation: passed count unchanged. #3086: the pytest branch's guard,
        # strikes and all (#2062); it fired on the first repeat here.
        count_strikes, count_stagnant = count_plateau_verdict(
            state, passed, previous_passed,
        )
        if count_stagnant:
            # #2723: advisory, the non-pytest sibling of the guard above.
            print("    [STAGNANT] " + advised(
                "impl.stagnation.test_count",
                _count_stagnant_message(passed, failed, count_strikes),
            ))

        # Circuit breaker
        should_trip, trip_reason = check_circuit_breaker(state)
        if should_trip:
            print(f"    {trip_reason}")
            return {
                "green_phase_output": output,
                "test_failure_summary": failure_summary,
                "coverage_achieved": coverage_achieved,
                "previous_coverage": coverage_achieved,
                "previous_passed": passed,
                "file_counter": file_num,
                "test_run_result": dict(result),
                "iteration_count": iteration_count + 1,
                "next_node": "end",
                "error_message": trip_reason,
                "count_plateau_strikes": count_strikes,
            }

        tests_line = (
            "Typecheck failed, no test ran" if no_test_ran
            else f"Tests: {passed}/{passed + failed} passed"
        )
        print(f"    [N5] Iteration {iteration_count + 1}/{max_iterations} | "
              f"{tests_line} | "
              f"Coverage: {coverage_achieved:.1f}% | Target: {coverage_target}%")

        return {
            "green_phase_output": output,
            "test_failure_summary": failure_summary,
            "coverage_achieved": coverage_achieved,
            "previous_coverage": coverage_achieved,
            "previous_passed": passed,
            "file_counter": file_num,
            "test_run_result": dict(result),
            "iteration_count": iteration_count + 1,
            "next_node": "N4_implement_code",
            "error_message": "",
            # #3086: the strikes ride the state, or every repeat is the first.
            "count_plateau_strikes": count_strikes,
        }

    # All tests pass — check coverage. #4436: of the lines the run changed, or
    # of the scenarios; a framework with no line to judge has no shortfall.
    if coverage_judged and coverage_achieved < coverage_target:
        # R4: the shortfall names its lines. Scenario coverage has none.
        named = _shortfall_summary(verdict, coverage_target) if verdict else ""
        if named:
            print(f"    [N5] {named}")
        line_keys = {
            "uncovered_changed_lines": verdict.uncovered if verdict else {},
            "test_failure_summary": named,
        }
        if iteration_count + 1 >= max_iterations:
            error_msg = (
                f"Green phase failed after {max_iterations} iterations: "
                f"coverage {coverage_achieved:.1f}% < target {coverage_target}%"
                + (f". {named}" if named else "")
            )
            return {
                **line_keys,
                "green_phase_output": output,
                "coverage_achieved": coverage_achieved,
                "previous_coverage": coverage_achieved,
                "previous_passed": passed,
                "file_counter": file_num,
                "test_run_result": dict(result),
                "iteration_count": iteration_count + 1,
                "next_node": "end",
                "error_message": error_msg,
            }

        # Stagnation on coverage. #3086: the one shared decision, counted as
        # strikes (#2029, #2030, #2711); this branch kept the old `<=` copy.
        # Every test passed to get here and these returns carry no failure
        # list, so test progress is the pass count alone. Zero passing makes
        # coverage vacuous, as on the pytest branch.
        coverage_strikes = int(state.get("coverage_plateau_strikes", 0) or 0)
        if passed > 0:
            coverage_strikes, coverage_halt = coverage_plateau_verdict(
                state, coverage_achieved, previous_coverage, passed,
                previous_passed, [], [],
            )
            if coverage_halt:
                # #2723: advisory, the non-pytest sibling of the coverage guard.
                print("    [STAGNANT] " + advised(
                    "impl.stagnation.coverage",
                    _coverage_stagnant_message(
                        previous_coverage, coverage_achieved, coverage_strikes
                    ),
                ))
        # All tests pass here; a count plateau is a failing-branch concept.
        strike_keys = {"count_plateau_strikes": 0, "coverage_plateau_strikes": coverage_strikes}

        # Circuit breaker
        should_trip, trip_reason = check_circuit_breaker(state)
        if should_trip:
            print(f"    {trip_reason}")
            return {
                **line_keys,
                **strike_keys,
                "green_phase_output": output,
                "coverage_achieved": coverage_achieved,
                "previous_coverage": coverage_achieved,
                "previous_passed": passed,
                "file_counter": file_num,
                "test_run_result": dict(result),
                "iteration_count": iteration_count + 1,
                "next_node": "end",
                "error_message": trip_reason,
            }

        # #4246, as #2327 did for pytest: every test passes and the shortfall
        # is in lines no test reaches, so this is a TEST gap. It used to go to
        # N4_implement_code, where the cheapest edit that raises coverage is
        # deleting the code no test reaches. N4c is told which framework's
        # gap it is, and it halts on one it cannot write tests for.
        print(
            f"    [N5] all {passed} {framework.value} test(s) pass; coverage "
            f"{coverage_achieved:.1f}% < {coverage_target}% target -- a test "
            f"gap, routing to test additions (never to implementation)"
        )
        return {
            **line_keys,
            **strike_keys,
            "green_phase_output": output,
            "coverage_achieved": coverage_achieved,
            "previous_coverage": coverage_achieved,
            "previous_passed": passed,
            "file_counter": file_num,
            "test_run_result": dict(result),
            "iteration_count": iteration_count + 1,
            "coverage_gap_framework": framework.value,
            "next_node": "N4c_augment_tests",
            "error_message": "",
        }

    # Success
    print(f"    [N5] Green phase PASSED: {passed} tests, "
          f"{coverage_achieved:.1f}% coverage ({framework.value})")
    judged_keys = {"coverage_judged": coverage_judged, "uncovered_changed_lines": {}}
    # #3086: a passing run ends both plateaus.
    cleared_strikes = {"count_plateau_strikes": 0, "coverage_plateau_strikes": 0}

    # #3087: #842's full-suite regression gate, which this path never ran.
    skipped_projects: list[str] = list(state.get("full_suite_skipped_projects") or [])
    if not state.get("full_suite_validated", False):
        gate = _full_suite_gate(
            state, repo_root, framework, framework_config, iteration_count, max_iterations,
            skipped_projects=skipped_projects,
        )
        if gate is not None:
            out_gate: dict[str, Any] = {
                **judged_keys,
                **cleared_strikes,
                "green_phase_output": output,
                "coverage_achieved": coverage_achieved,
                "previous_coverage": coverage_achieved,
                "previous_passed": passed,
                "file_counter": file_num,
                "test_run_result": dict(result),
                "iteration_count": iteration_count + 1,
                **gate,
            }
            if skipped_projects:
                out_gate["full_suite_skipped_projects"] = skipped_projects
            return out_gate

    log_workflow_execution(
        target_repo=repo_root,
        issue_number=state.get("issue_number", 0),
        workflow_type="testing",
        event="green_phase_complete",
        details={
            "passed": passed,
            "coverage": coverage_achieved,
            "iterations": iteration_count,
            "framework": framework.value,
        },
    )

    skipped_update = (
        {"full_suite_skipped_projects": skipped_projects}
        if skipped_projects
        else {}
    )
    if state.get("skip_e2e"):
        return {
            **judged_keys,
            **cleared_strikes,
            **skipped_update,
            "green_phase_output": output,
            "coverage_achieved": coverage_achieved,
            "previous_coverage": coverage_achieved,
            "previous_passed": passed,
            "file_counter": file_num,
            "test_run_result": dict(result),
            "full_suite_validated": True,
            "full_suite_regressions": [],
            "next_node": "N7_finalize",
            "error_message": "",
        }

    return {
        **judged_keys,
        **cleared_strikes,
        **skipped_update,
        "green_phase_output": output,
        "coverage_achieved": coverage_achieved,
        "previous_coverage": coverage_achieved,
        "previous_passed": passed,
        "file_counter": file_num,
        "test_run_result": dict(result),
        "full_suite_validated": True,
        "full_suite_regressions": [],
        "next_node": "N6_e2e_validation",
        "error_message": "",
    }


def _mock_verify_red_phase(state: TestingWorkflowState) -> dict[str, Any]:
    """Mock implementation for testing."""
    audit_dir_str = state.get("audit_dir", "")
    audit_dir = Path(audit_dir_str) if audit_dir_str else None

    mock_output = """============================= test session starts ==============================
collected 3 items

tests/test_issue_42.py::test_login_success FAILED
tests/test_issue_42.py::test_login_failure FAILED
tests/test_issue_42.py::test_input_validation FAILED

=========================== short test summary info ============================
FAILED tests/test_issue_42.py::test_login_success - AssertionError: TDD: Implementation pending
FAILED tests/test_issue_42.py::test_login_failure - AssertionError: TDD: Implementation pending
FAILED tests/test_issue_42.py::test_input_validation - AssertionError: TDD: Implementation pending
============================== 3 failed in 0.12s ===============================
"""

    if audit_dir and audit_dir.exists():
        file_num = next_file_number(audit_dir)
        save_audit_file(audit_dir, file_num, "red-phase.txt", mock_output)
    else:
        file_num = state.get("file_counter", 0)

    print("    [MOCK] Red phase: 3 tests failed as expected")

    return {
        "red_phase_output": mock_output,
        "file_counter": file_num,
        "next_node": "N4_implement_code",
        "error_message": "",
    }


def _mock_verify_green_phase(state: TestingWorkflowState) -> dict[str, Any]:
    """Mock implementation for testing.

    `coverage_target` was read here and then ignored, which ruff flagged as an
    unused local (#2671). Answering "was it meant to gate something" from the
    code around it: yes. The second branch hardcodes 92.0% and routes onward
    unconditionally, and the f-string it builds carries no placeholder --
    someone began interpolating the measured number against the target and
    stopped. Two of the three lint findings in this file are halves of that
    one unfinished edit.

    So it gates now, and the mock can rehearse a coverage shortfall. This
    changes nothing at the default: `augment_tests` reads
    `coverage_target` with a fallback of 90, 92.0 clears it, and every
    existing caller keeps the old routing. A rehearsal that asks for 95 --
    the boostgauge #331 configuration whose real 92.0%-vs-95% shortfall
    killed a stage for 22 minutes (#2644) -- can now exercise that path
    instead of reporting green.
    """
    audit_dir_str = state.get("audit_dir", "")
    audit_dir = Path(audit_dir_str) if audit_dir_str else None
    iteration_count = state.get("iteration_count", 0)
    coverage_target = float(state.get("coverage_target", 90) or 90)

    # First iteration: fail, second: pass
    if iteration_count <= 1:
        mock_output = """============================= test session starts ==============================
collected 3 items

tests/test_issue_42.py::test_login_success PASSED
tests/test_issue_42.py::test_login_failure FAILED
tests/test_issue_42.py::test_input_validation PASSED

=========================== short test summary info ============================
FAILED tests/test_issue_42.py::test_login_failure - AssertionError
============================== 1 failed, 2 passed in 0.15s =====================
"""
        coverage_achieved = 75.0
        next_node = "N4_implement_code"
    else:
        coverage_achieved = 92.0
        mock_output = f"""============================= test session starts ==============================
collected 3 items

tests/test_issue_42.py::test_login_success PASSED
tests/test_issue_42.py::test_login_failure PASSED
tests/test_issue_42.py::test_input_validation PASSED

---------- coverage: platform linux, python 3.11.0 ----------
Name                      Stmts   Miss  Cover
---------------------------------------------
assemblyzero/__init__.py          10      0   100%
assemblyzero/module.py            50      5    90%
---------------------------------------------
TOTAL                        60      5    {coverage_achieved:.0f}%

============================== 3 passed in 0.18s ===============================
"""
        # The f-string above now has a placeholder, which is what it was
        # reaching for: the printed report and the recorded number are one
        # fact, so a rehearsal cannot show 92% in the text while carrying
        # something else in state.
        if coverage_achieved < coverage_target:
            # #2327: a coverage shortfall goes to test augmentation, never to
            # implementation. Same destination the live path takes.
            next_node = "N4c_augment_tests"
        else:
            next_node = (
                "N7_finalize" if state.get("skip_e2e") else "N6_e2e_validation"
            )

    if audit_dir and audit_dir.exists():
        file_num = next_file_number(audit_dir)
        save_audit_file(audit_dir, file_num, "green-phase.txt", mock_output)
    else:
        file_num = state.get("file_counter", 0)

    print(
        f"    [MOCK] Green phase: coverage {coverage_achieved}% "
        f"vs {coverage_target}% target -> {next_node}"
    )

    # Every route that loops BACK for more work advances the counter, which is
    # what lets the cap end the loop. The live shortfall branch increments on
    # its way to N4c for exactly that reason; a mock that routed there without
    # incrementing would rehearse an infinite loop rather than a shortfall.
    loops_back = next_node in ("N4_implement_code", "N4c_augment_tests")

    return {
        "green_phase_output": mock_output,
        "coverage_achieved": coverage_achieved,
        "file_counter": file_num,
        "iteration_count": iteration_count + 1 if loops_back else iteration_count,
        "next_node": next_node,
        "error_message": "",
    }
