"""N0: Load Implementation Spec node for TDD Testing Workflow.

Issue #384: The TDD workflow now requires an Implementation Spec (produced
by the #304 spec workflow), not a raw LLD. If no spec exists, the workflow
exits with a specific command to generate one.

Issue #608: Enforce Section 10 extraction for test plan/test mapping.
Reject legacy Section 9 with WorkflowParsingError.

Reads the spec from docs/lineage/active/{N}-implspec/ (preferred) or
docs/lld/drafts/spec-{N}.md (fallback) and extracts:
- Full spec content (used as LLD content downstream)
- Test plan from Section 10 (LLD format) or Section 10 (impl spec format)
- Test scenarios with metadata (from tables, headings, bold, or code blocks)
- Requirements for coverage tracking
"""

import json
import os
import re
import subprocess
import sys
from collections.abc import Collection
from pathlib import Path
from typing import Any

from assemblyzero.core.errors import FRAMEWORK_UNRESOLVED
from assemblyzero.utils.shell import run_command
from assemblyzero.workflows.target_env import TargetEnvironmentError, require_pytest
from assemblyzero.workflows.testing.audit import (
    create_testing_audit_dir,
    gate_log,
    get_repo_root,
    log_workflow_execution,
    next_file_number,
    save_audit_file,
)
from assemblyzero.workflows.testing.changed_lines import is_code_under_test
from assemblyzero.workflows.testing.framework_detector import (
    TestFramework,
    detect_framework_dirs,
    framework_source,
    place_frameworks,
    resolve_framework_dirs,
)
from assemblyzero.workflows.testing.framework_ownership import (
    RunFramework,
    judges_source,
)
from assemblyzero.workflows.testing.knowledge.patterns import detect_test_types
from assemblyzero.workflows.testing.nodes.validate_tests_mechanical import DETERMINISTIC_FAILURE
from assemblyzero.workflows.testing.runner_registry import checkpoint_safe, get_framework_config
from assemblyzero.workflows.testing.state import TestingWorkflowState, TestScenario


def _configs_with_directories(
    frameworks: dict[TestFramework, str | None] | list[TestFramework], repo_root: str,
) -> list[dict]:
    """Each framework's registry config with `working_directory` set to where
    `place_frameworks` places its project beneath the repository root; None
    for the root (#3707).

    A framework the LLD names that the project has nowhere raises
    FrameworkResolutionError (#4237). It used to run at the root, where
    nothing was installed.
    """
    configs: list[dict] = []
    for framework, directory in place_frameworks(frameworks, repo_root).items():
        config = dict(get_framework_config(framework))
        config["working_directory"] = None if directory == "." else directory
        configs.append(config)
    return configs


def _framework_configs(
    lld_content: str, repo_root: str, declared_target: int | None = None,
) -> list[dict]:
    """Every framework the run tests with, each with its working directory,
    in the order the run uses them (#4236). The first is `framework_config`.

    #3089: each carries `coverage_target_percent`, the target the green
    phase judges that framework by: `declared_target` for every framework
    when the LLD (or the operator) declares one, else the framework's own
    default from the registry.

    Raises ValueError -- FrameworkResolutionError, or an unreadable
    package.json or .unleashed.json -- when the frameworks cannot be resolved.
    """
    configs = _configs_with_directories(resolve_framework_dirs(lld_content, repo_root), repo_root)
    return _with_declared_target(configs, declared_target)


def _with_declared_target(configs: list[dict], declared_target: int | None) -> list[dict]:
    if declared_target is not None:
        for config in configs:
            config["coverage_target_percent"] = int(declared_target)
    return configs


def _gate_only_configs(
    run_configs: list[dict], repo_root: str, declared_target: int | None = None,
) -> list[dict]:
    """The frameworks the project has beyond the run's own (#4437).

    The test files an LLD names decide what scaffold, red and green use. They
    say nothing about what the change can break, so N5's full-suite gate runs
    these as well: a Vitest-only LLD on a target with pytest at its root used
    to land without pytest ever running.

    Raises ValueError, as `_framework_configs` does.
    """
    project = _configs_with_directories(detect_framework_dirs(repo_root), repo_root)
    used = {
        (_framework_name(config), config.get("working_directory")) for config in run_configs
    }
    extra = [
        config for config in project
        if (_framework_name(config), config.get("working_directory")) not in used
    ]
    return _with_declared_target(extra, declared_target)


def _framework_name(config: dict) -> str:
    return str(getattr(config["framework"], "value", config["framework"]))


def _log_frameworks(
    lld_content: str, repo_root: str, run_configs: list[dict], gate_only: list[dict],
) -> None:
    """Which frameworks each phase uses, and why, out loud and in the run log (#4437)."""
    gate_log(
        f"    Frameworks for scaffold, red and green: "
        f"{_frameworks_with_directories(run_configs)} "
        f"({framework_source(lld_content, repo_root)})"
    )
    gate_log(
        f"    Frameworks for the full-suite gate: "
        f"{_frameworks_with_directories(run_configs + gate_only)} "
        f"(every framework the project has, whichever the LLD names)"
    )


def resolve_coverage_target(
    state: TestingWorkflowState, lld_content: str, document: str,
) -> tuple[int, int | None, str]:
    """The coverage target the run uses, and where it came from (#4266).

    The operator's `--coverage-target`, which the launcher puts in the state
    before N0 runs, wins on every load path. Else the document's declared
    target. Else ADR 0207's 95. The answer is said out loud, and it is what
    every framework's target and the run's `coverage_target` are written from
    (#3089): the two used to be read separately on each path, and on the spec
    path the document overwrote the flag without a word.

    Returns (the target, the target that governs every framework or None when
    each keeps its own default, the source in words). `document` names the
    file the target would be declared in.
    """
    flagged = state.get("coverage_target")
    if flagged is not None:
        target, governing, source = flagged, flagged, "--coverage-target, the operator's flag"
    else:
        declared = declared_coverage_target(lld_content)
        if declared is not None:
            target, governing, source = declared, declared, f"declared in {document}"
        else:
            target, governing, source = extract_coverage_target(lld_content), None, "ADR 0207's default"
    print(f"    Coverage target: {target}% ({source})")
    return target, governing, source


def _framework_resolution_failed(issue_number: int, error: ValueError) -> dict[str, Any]:
    """N0's halt when the run cannot say which frameworks test it, or where
    (#4236, #4237). Routed to HALT, which alerts the operator; deterministic,
    because the same tree resolves the same way on a retry. The marker gives
    the halt its class, `framework_unresolved` (#4555)."""
    message = (
        f"{DETERMINISTIC_FAILURE}: [N0] {FRAMEWORK_UNRESOLVED} the test frameworks for issue "
        f"#{issue_number} could not be resolved: {error}. Nothing is tested "
        f"until the target or the LLD says which runner tests each file."
    )
    print(f"    [N0] ERROR {message}", file=sys.stderr)
    return {"error_message": message}


def _plans_python_coverage(
    files_to_modify: list[dict[str, Any]],
    pytest_run: RunFramework,
    all_runs: list[RunFramework],
) -> bool:
    """Whether the run's planned files include Python source N5 will measure
    coverage on (#4496).

    Uses N5's own rule (`is_code_under_test` and `judges_source`), so N0 and
    N5 agree on which runs ask `run_pytest` for `--cov`.
    """
    for entry in files_to_modify:
        change_type = str(entry.get("change_type") or "").strip().lower()
        if change_type.startswith("delete"):
            continue
        raw = str(entry.get("path") or "").strip().replace("\\", "/")
        while raw.startswith("./"):
            raw = raw[2:]
        if not raw or not raw.endswith(".py"):
            continue
        if is_code_under_test(raw) and judges_source(raw, pytest_run, all_runs):
            return True
    return False


def _require_target_python_environments(
    repo_root: Path,
    fw_configs: list[dict[str, Any]],
    gate_only: list[dict[str, Any]],
    files_to_modify: list[dict[str, Any]],
) -> None:
    """Check every Python environment the run uses before the first model call (#4496).

    Asks `require_pytest` for pytest on every pytest leg the run or its
    full-suite gate will run, and asks for pytest-cov only when the run plans
    Python source that N5 will measure coverage on. A run that plans only
    non-Python files (for example `web/` TypeScript) is never refused for
    lacking pytest-cov.
    """
    all_configs = [*fw_configs, *gate_only]
    all_runs = [
        RunFramework(
            config,
            config["framework"],
            os.path.normpath(config.get("working_directory") or "."),
        )
        for config in all_configs
    ]
    checked: dict[Path, bool] = {}
    for run in all_runs:
        if run.framework != TestFramework.PYTEST:
            continue
        pytest_root = repo_root if run.directory == "." else repo_root / run.directory
        needs_cov = _plans_python_coverage(files_to_modify, run, all_runs)
        checked[pytest_root] = checked.get(pytest_root, False) or needs_cov
    for pytest_root, needs_cov in checked.items():
        require_pytest(pytest_root, coverage=needs_cov)


def _target_environment_failed(
    issue_number: int, error: TargetEnvironmentError,
) -> dict[str, Any]:
    """N0's halt when a Python environment the run needs cannot run pytest or
    measure coverage (#4496). Routed to HALT, which alerts the operator;
    deterministic, because the same target environment answers the same way on
    a retry. Halts before the first model call of the implementation stage."""
    message = (
        f"{DETERMINISTIC_FAILURE}: [N0] the target Python environment for "
        f"issue #{issue_number} cannot run this test suite: {error}"
    )
    print(f"ERROR [N0] {message}", file=sys.stderr)
    return {"error_message": message}


def _halt_spec_unusable(message: str) -> dict[str, Any]:
    """N0's halt for a spec or LLD the run cannot be built from (#3585).

    Not approved, no test plan, no requirements, no files to implement: the
    document the upstream stage handed over is the defect, and every later
    node would spend against it. Said at ERROR on stderr; the error_message
    routes to HALT, which alerts.
    """
    message = f"GUARD: {message}"
    print(f"ERROR [N0] {message}", file=sys.stderr)
    return {"error_message": message}


def _halt_input_unreadable(message: str) -> dict[str, Any]:
    """N0's halt for an input it found and could not read (#3585).

    Said at ERROR on stderr; the error_message routes to HALT, which alerts.
    """
    print(f"ERROR [N0] {message}", file=sys.stderr)
    return {"error_message": message}


def _frameworks_with_directories(configs: list[dict]) -> list[str]:
    """Each framework with its directory, for the run record (#3707).

    #4687: one entry per project, spelled as `framework_label` spells them
    (`pytest`, `vitest (web)`). A `{framework: directory}` dict kept one
    directory per framework, so a second Vitest project hid the first.
    """
    labels: list[str] = []
    for c in configs:
        name = str(getattr(c["framework"], "value", c["framework"]))
        directory = c.get("working_directory") or "."
        labels.append(name if directory == "." else f"{name} ({directory})")
    return labels


class WorkflowParsingError(ValueError):
    """Raised when an Implementation Spec fails mechanical structure validation."""
    pass


# LLD directory relative to repo root (kept for backward-compatible helpers)
LLD_ACTIVE_DIR = Path("docs/lld/active")

#: Marks a failure caused by an input an UPSTREAM stage should have produced
#: (#2298). Deterministic by construction: the file is absent, and running the
#: same stage again cannot conjure it. The orchestrator's transience classifier
#: keys off this token, so retry behaviour follows from the failure's kind
#: rather than from prose that a later reword could silently change.
#:
#: Earned 2026-08-13 (boostgauge #7): the impl stage retried a missing spec
#: three times, 0.1s apart, each printing a full banner about an upstream
#: failure it had already reported.
MISSING_REQUIRED_INPUT = "MISSING REQUIRED INPUT"

# Implementation Spec directories (Issue #384, #525)
SPEC_DRAFTS_DIR = Path("docs/lld/drafts")
LINEAGE_ACTIVE_DIR = Path("docs/lineage/active")

# Legacy Section 9 test headings (Issue #608: rejected with clear error)
_LEGACY_SECTION_9_PATTERN = re.compile(
    r"^##\s*9\s*\.\s*(?:Test Mapping|Verification\s*(?:&|and)?\s*Testing|Test\s*Plan|Testing)",
    re.MULTILINE | re.IGNORECASE,
)


def validate_spec_structure(content: str) -> None:
    """Validate the Implementation Spec structural requirements.

    Issue #608: Require Section 10 for test plan / test mapping heading.
    Tolerate whitespace around the number and period (e.g., '## 10 . Test Mapping').
    Explicitly reject Section 9 with a clear error message directing migration
    to Section 10.

    Args:
        content: Full spec or LLD markdown content.

    Raises:
        WorkflowParsingError: If Section 10 heading is not found, or if
            legacy Section 9 test mapping is detected.
    """
    error = spec_structure_error(content)
    if error:
        raise WorkflowParsingError(error)


def spec_structure_error(content: str) -> str:
    """Why `content` fails the Section 10 rule, or "" when it passes (#3585).

    `validate_spec_structure` raises this reason. A caller that tries more
    than one source asks here instead, so it can record each source's reason
    without catching an exception per source.
    """
    # Issue #608: Explicitly reject legacy Section 9 test mapping headings.
    # This gives a clear migration message rather than the generic "Expected
    # Section 10" error, so authors know *what* to change.
    if _LEGACY_SECTION_9_PATTERN.search(content):
        return (
            "Legacy Section 9 test mapping detected. "
            "Migrate to Section 10 per standard 0701 v1.1. "
            "Expected: ## 10. Test Mapping"
        )

    # Require Section 10, tolerate whitespace around the number and period
    pattern = r"^##\s*10\s*\.\s*(?:Test Mapping|Verification\s*(?:&|and)?\s*Testing|Test\s*Plan|Testing)"
    if not re.search(pattern, content, re.MULTILINE | re.IGNORECASE):
        return "Expected: ## 10. Test Mapping"
    return ""


def extract_test_plan_section(lld_content: str) -> str:
    """Extract test plan section strictly from Section 10.

    Issue #608: Hard-cutover to Section 10 only. Section 9 is rejected
    via WorkflowParsingError. Whitespace variations around the period
    are tolerated (e.g., '## 10 . Test Mapping').

    Args:
        lld_content: Full LLD or Implementation Spec markdown content.

    Returns:
        Test plan section content.

    Raises:
        WorkflowParsingError: If content does not contain a Section 10 heading,
            or if legacy Section 9 test mapping is detected.
    """
    # Validate structure first — this rejects Section 9 and missing Section 10
    validate_spec_structure(lld_content)

    # Pre-compute code fence regions to skip false-positive matches
    # inside ```...``` blocks (e.g., headings embedded in string literals).
    fence_regions = [
        (m.start(), m.end())
        for m in re.finditer(r"```.*?```", lld_content, re.DOTALL)
    ]

    # Extract content under Section 10 until the next H2 or EOF
    pattern = r"^##\s*10\s*\.\s*(?:Test Mapping|Verification\s*(?:&|and)?\s*Testing|Test\s*Plan|Testing)[^\n]*\n(.*?)(?=^##\s|\Z)"

    for match in re.finditer(pattern, lld_content, re.MULTILINE | re.DOTALL | re.IGNORECASE):
        if not any(s <= match.start() < e for s, e in fence_regions):
            return match.group(1).strip()

    # If validation passed but regex extraction didn't match (shouldn't happen),
    # raise the error
    raise WorkflowParsingError("Expected: ## 10. Test Mapping")


def extract_spec_test_functions(spec_content: str) -> dict[str, Any]:
    """Extract EXECUTABLE test functions from the spec's Section 10 code block.

    #2316: the implementation spec routinely ships complete, runnable pytest
    functions under a Section 10 subsection (`### 10.1 Per-criterion test
    functions`). Nothing read them. Scenarios were parsed from the LLD's
    Section 10 TABLES instead, and the scaffolder emitted one
    `assert False, 'TDD RED: ...'` stub per table row -- so the suite could
    not pass no matter what the implementation did, and the TDD loop was
    grading against a constant.

    Measured on boostgauge #7 (`run-issue7-153937`): the LLD's two tables
    yielded 36 scenarios (12 summary rows + 23 detail rows + 1 header row
    that leaked, see #2318), while the spec carried 23 complete functions
    with 28 real assertions. Those 23, run verbatim against the
    implementation the pipeline discarded, pass in full.

    Returns a dict with:
        imports:   the shared import block preceding the first function
        functions: [{"name": str, "source": str}] in file order

    Returns empty lists when the spec carries no executable functions, which
    is the signal for the caller to fall back to table-derived scenarios.
    That absence is a legitimate answer and stays quiet.

    #3585 (ledger 0908, load_lld.py:202): a Section 10 that cannot be parsed
    (none, or a legacy Section 9) is not that answer. It used to return the
    same empty suite, so no caller could tell "no functions" from "no test
    plan". It now also carries `error`, the reason Section 10 fails, so a
    caller that needs the section can say why it is missing. Raising was not
    taken: the spec workflow's completeness checks call this on drafts, where
    a missing Section 10 is a revisable defect their own check reports.
    """
    empty: dict[str, Any] = {"imports": "", "functions": []}
    if not spec_content:
        return empty

    # Only look inside Section 10. A spec's other sections legitimately show
    # example test code (Pattern References, Implementation Notes), and those
    # are illustrations rather than the suite.
    error = spec_structure_error(spec_content)
    if error:
        return {**empty, "error": error}
    section = extract_test_plan_section(spec_content)

    # The suite lives in a python fence. Take the first fence that actually
    # defines test functions -- a fence showing a config snippet is not it.
    for fence in re.finditer(r"```(?:python|py)?\s*\n(.*?)```", section, re.DOTALL):
        code = fence.group(1)
        starts = [
            m.start() for m in re.finditer(r"^def\s+test_\w+\s*\(", code, re.MULTILINE)
        ]
        if not starts:
            continue

        imports = code[: starts[0]].strip()
        functions: list[dict[str, str]] = []
        for i, start in enumerate(starts):
            end = starts[i + 1] if i + 1 < len(starts) else len(code)
            source = code[start:end].rstrip()
            name_match = re.match(r"def\s+(test_\w+)\s*\(", source)
            if not name_match:
                continue
            functions.append({"name": name_match.group(1), "source": source})

        if functions:
            return {
                "imports": imports,
                "functions": functions,
                # #4148: where each name the bodies use is defined, so the
                # red-phase import names the right module for each.
                "plan_code": extract_plan_code(spec_content),
            }

    return empty


def extract_plan_code(spec_content: str) -> dict[str, str]:
    """Each planned Python file's code from the spec's Section 6 (#4148).

    Section 6 is `### 6.N `path` (Change)` subsections, each with the file's
    code in a python fence. Returns ``{path: code}`` for the first python (or
    untagged) fence under each `.py` heading. Fences are tracked line by line,
    so a `## ` comment inside code never reads as a heading.
    """
    out: dict[str, str] = {}
    in_fence = in_section = False
    current: str | None = None
    buf: list[str] | None = None
    for line in spec_content.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            if not in_fence:
                in_fence = True
                tag = stripped[3:].strip().lower()
                take = in_section and current and current not in out and tag in ("python", "py", "")
                buf = [] if take else None
            else:
                in_fence = False
                if buf is not None and current:
                    out[current] = "\n".join(buf)
                buf = None
            continue
        if in_fence:
            if buf is not None:
                buf.append(line)
            continue
        if line.startswith("## "):
            in_section = line[3:].lstrip().startswith("6.")
            current = None
        elif in_section and line.startswith("### "):
            heading = re.match(r"###\s+6\.\d+\s+`([^`]+)`", line)
            path = heading.group(1).strip() if heading else ""
            current = path if path.endswith(".py") else None
    return out


def scenarios_from_spec_functions(
    functions: list[dict[str, str]],
) -> list[TestScenario]:
    """Build scenario records from executable spec test functions (#2316).

    The function IS the scenario -- name and body both come from the spec, so
    nothing has to be inferred and nothing can drift between the two. The
    description is the function's first comment or docstring line, which is
    what the spec writes there.
    """
    scenarios: list[TestScenario] = []
    for fn in functions:
        source = fn["source"]
        description = ""
        doc = re.search(r'"""(.+?)"""', source, re.DOTALL)
        if doc:
            description = doc.group(1).strip().split("\n")[0].strip()
        else:
            comment = re.search(r"^\s*#\s*(.+)$", source, re.MULTILINE)
            if comment:
                description = comment.group(1).strip()

        scenarios.append({
            "name": fn["name"],
            "description": description[:200],
            "requirement_ref": _extract_requirement_ref(source),
            "test_type": _infer_test_type(fn["name"], description),
            "mock_needed": False,
            "assertions": [],
            "framework": "pytest",
        })
    return scenarios


def scenarios_from_spec_typescript_tests(
    spec_content: str, requirement_ids: Collection[str] = (),
) -> list[TestScenario]:
    """One scenario per TypeScript test call in the spec's Section 10 (#4680).

    A target with a Vitest suite beside its Python one carries both in Section
    10, and the contract is both. Only the Python functions were read, so N1's
    ratio gate counted half the suite and refused it. The calls are read by the
    #4551 reader, never a second parser; `it.todo` and `.skip` are not tests.

    The title is the name and the description. The REQ tag is read from the
    call's source, the `describe` titles that hold it included: the first tag
    in `requirement_ids`, else the first tag. A spec can title a test by its
    criteria row (`REQ-070`) and cite the requirement (`REQ-6`) in its body,
    and N1's coverage join needs the requirement.
    """
    # Imported here, as validate_completeness imports this module: the
    # implementation_spec package's init pulls in its whole graph.
    from assemblyzero.workflows.implementation_spec.typescript_bodies import (
        section_ten_typescript_tests,
    )

    known = {r.upper() for r in requirement_ids}
    scenarios: list[TestScenario] = []
    for test in section_ten_typescript_tests(spec_content):
        tags = _requirement_refs(test.source)
        ref = next((t for t in tags if t.upper() in known), tags[0] if tags else "")
        entry: dict[str, Any] = {
            "name": test.title,
            "description": test.title[:200],
            "requirement_ref": ref,
            "test_type": _infer_test_type(test.title, test.title),
            "mock_needed": False,
            "assertions": [],
        }
        if test.path:
            entry["test_file"] = test.path
        scenarios.append(entry)
    return scenarios


class LLDRebuildFailed(RuntimeError):
    """Rebuilding the LLD from refs raised; N0 cannot say whether it exists."""


def find_lld_path(issue_number: int, repo_root: Path) -> Path | None:
    """Find the LLD file for an issue number, rebuilding from refs on a miss.

    #2571: the working copy is a cache, not a source of record. Issue
    #331's LLD was deleted from the working tree three times in one day
    (see #2551) and survived only on refs; this loader used to conclude
    absence from the cache alone, which is the path the #2552 near-miss
    would have taken. On a miss it now asks the restore machinery to
    materialize the canonical copy from the `{issue}-lld` branch, its
    graveyard grafts, or the janitor's leavings refs — loudly — before
    concluding the LLD genuinely does not exist anywhere.

    None means the LLD is on no ref either (or the repo is not a git repo):
    a legitimate answer, and quiet. #3585 (ledger 0908, load_lld.py:324): a
    rebuild that RAISES is not that answer. It used to print a WARN and
    return the same None, so the run went on against the spec as if no LLD
    existed. It now says the failure at ERROR on stderr and raises
    LLDRebuildFailed; `load_lld` turns it into a halt, which alerts.

    Args:
        issue_number: GitHub issue number.
        repo_root: Repository root path.

    Returns:
        Path to LLD file if found or rebuilt, None otherwise.

    Raises:
        LLDRebuildFailed: the rebuild from refs raised.
    """
    lld_dir = repo_root / LLD_ACTIVE_DIR

    # Search patterns in priority order
    patterns = [
        f"LLD-{issue_number:03d}.md",  # LLD-086.md
        f"LLD-{issue_number:03d}-*.md",  # LLD-086-desc.md
        f"LLD-{issue_number}.md",  # LLD-86.md (unpadded)
        f"LLD-{issue_number}-*.md",  # LLD-86-desc.md
    ]

    def _glob_once() -> Path | None:
        if not lld_dir.exists():
            return None
        for pattern in patterns:
            matches = list(lld_dir.glob(pattern))
            if matches:
                # Return most recently modified if multiple
                if len(matches) > 1:
                    matches.sort(
                        key=lambda p: p.stat().st_mtime, reverse=True
                    )
                return matches[0]
        return None

    found = _glob_once()
    if found is not None:
        return found

    # The cache missed. Rebuild the canonical copy from the refs before
    # concluding absence, only in a git repo.
    if (repo_root / ".git").exists():
        from assemblyzero.speedrun.restore import restore_artifact

        canonical = lld_dir / f"LLD-{issue_number:03d}.md"
        try:
            restored = restore_artifact(
                repo_root, issue_number, str(canonical),
                log=lambda m: print(f"    {m}"),
            )
        except Exception as exc:  # said and raised below
            message = (
                f"the LLD for issue #{issue_number} could not be rebuilt from "
                f"the refs of {repo_root}: {type(exc).__name__}: {exc}"
            )
            print(f"ERROR [N0] {message}", file=sys.stderr)
            raise LLDRebuildFailed(message) from exc
        if restored:
            return _glob_once()

    return None


def find_spec_path(issue_number: int, repo_root: Path) -> Path | None:  # pragma: no cover
    """Find the Implementation Spec file for an issue number.

    Issue #384: TDD workflow requires an implementation spec, not a raw LLD.
    Issue #525: Search lineage directory first, fall back to drafts.

    Args:
        issue_number: GitHub issue number.
        repo_root: Repository root path.

    Returns:
        Path to spec file if found, None otherwise.
    """
    # Search lineage directory first (Issue #525)
    lineage_dir = repo_root / LINEAGE_ACTIVE_DIR / f"{issue_number}-implspec"
    if lineage_dir.exists():
        lineage_patterns = [
            "*-final-spec.md",   # 003-final-spec.md
            "*-spec.md",         # any numbered spec
        ]
        for pattern in lineage_patterns:
            matches = list(lineage_dir.glob(pattern))
            if matches:
                if len(matches) > 1:
                    matches.sort(key=lambda p: p.stat().st_mtime, reverse=True)
                return matches[0]

    # Fall back to drafts directory
    spec_dir = repo_root / SPEC_DRAFTS_DIR
    if not spec_dir.exists():
        return None

    # Search patterns in priority order
    patterns = [
        f"spec-{issue_number:04d}.md",   # spec-0305.md (4-digit padded)
        f"spec-{issue_number:04d}-*.md",  # spec-0305-desc.md
        f"spec-{issue_number:03d}.md",    # spec-305.md (3-digit padded)
        f"spec-{issue_number:03d}-*.md",  # spec-305-desc.md
        f"spec-{issue_number}.md",        # spec-305.md (unpadded)
        f"spec-{issue_number}-*.md",      # spec-305-desc.md
    ]

    for pattern in patterns:
        matches = list(spec_dir.glob(pattern))
        if matches:
            if len(matches) > 1:
                matches.sort(key=lambda p: p.stat().st_mtime, reverse=True)
            return matches[0]

    return None


def build_spec_command(issue_number: int, repo_root: Path) -> str:  # pragma: no cover
    """Build the exact command to generate a missing implementation spec.

    Args:
        issue_number: GitHub issue number.
        repo_root: Repository root path.

    Returns:
        Full command string the user can copy-paste.
    """
    return (
        f"poetry run python tools/run_implementation_spec_workflow.py "
        f"--issue {issue_number} --repo {repo_root}"
    )


def _extract_test_scenarios_from_code_blocks(content: str) -> str:  # pragma: no cover
    """Extract test scenario information from Python test code blocks.

    Implementation specs include complete test file contents in code blocks
    under headings like `### 6.9 tests/unit/test_orchestrator_config.py`.
    This function extracts test class and method names to build a synthetic
    test plan section that parse_test_scenarios() can process.

    Args:
        content: Full spec content with code blocks.

    Returns:
        Synthetic test plan text with table rows, or empty string.
    """
    # Find test file code blocks: ### N.N `tests/...test_*.py`
    # followed by ```python ... ```
    test_block_pattern = re.compile(
        r"###\s*\d+\.\d+\s*`(tests/[^`]*test_[^`]*\.py)`.*?\n"
        r".*?```python\s*\n(.*?)```",
        re.DOTALL,
    )

    rows = []
    for match in test_block_pattern.finditer(content):
        file_path = match.group(1)
        code = match.group(2)

        # Extract test method names: def test_xxx(self, ...) or def test_xxx(...)
        method_pattern = re.compile(r"^\s*def\s+(test_\w+)\s*\(", re.MULTILINE)
        for method_match in method_pattern.finditer(code):
            method_name = method_match.group(1)

            # Try to extract docstring or inline comment for description
            desc = ""
            after_def = code[method_match.end():]
            doc_match = re.search(r'"""(.+?)"""', after_def[:200], re.DOTALL)
            if doc_match:
                desc = doc_match.group(1).strip().split("\n")[0]
            else:
                # Use method name as description
                desc = method_name.replace("_", " ").replace("test ", "")

            # Infer test type from file path
            if "integration" in file_path:
                test_type = "integration"
            elif "e2e" in file_path:
                test_type = "e2e"
            else:
                test_type = "unit"

            rows.append(f"| {method_name} | {desc} | {test_type} | {file_path} |")

    if not rows:
        return ""

    header = "| Test ID | Scenario | Type | Source |\n|---------|----------|------|--------|\n"
    return header + "\n".join(rows)


def extract_requirements(lld_content: str) -> list[str]:  # pragma: no cover
    """Extract requirements from LLD content.

    Looks for patterns like:
    - ### REQ-1.1: Description
    - 1. Requirement text
    - - [ ] Requirement checkbox

    Args:
        lld_content: Full LLD markdown content.

    Returns:
        List of requirement strings.
    """
    requirements = []

    # Pattern 1: ### REQ-X.Y: Description
    req_pattern = re.compile(r"###\s*(REQ-[\d.]+):\s*(.+)")
    for match in req_pattern.finditer(lld_content):
        req_id = match.group(1)
        req_desc = match.group(2).strip()
        requirements.append(f"{req_id}: {req_desc}")

    # Pattern 2: Numbered requirements in acceptance criteria
    #
    # #2628: the section boundary is LEVEL-AWARE and the machine-owned block
    # is removed first, through the SAME `section_utils` helpers the test-plan
    # validator uses. This extractor had the identical defect -- its old
    # lookahead `(?=\n##|\Z)` fired on `### 3.1`, because `###` starts with
    # `##` -- and measured 0 requirements on the same halted draft that broke
    # the other one. Two readers of "where does Section 3 end" is the #1698
    # class, so there is now one.
    from assemblyzero.core.section_utils import drafter_authored, section_body

    _req_title = re.compile(
        r"\d*\.?\s*(?:Requirements|Acceptance Criteria)\b", re.IGNORECASE
    )
    section = section_body(drafter_authored(lld_content), _req_title)
    if section is not None:
        # Extract numbered items
        numbered_pattern = re.compile(r"^\s*(\d+)\.\s+(.+)$", re.MULTILINE)
        for item_match in numbered_pattern.finditer(section):
            num = item_match.group(1)
            text = item_match.group(2).strip()
            if text and f"REQ-{num}" not in [r.split(":")[0] for r in requirements]:
                requirements.append(f"REQ-{num}: {text}")

    # Pattern 3: Checkbox items - ONLY from Section 3 (Requirements)
    # Don't extract checkboxes from the entire document (Quality Gate, Compliance, etc.)
    # The numbered requirements in Section 3 are already captured by Pattern 2

    # Pattern 4: Spec format — extract Test IDs from Section 10 Test Mapping
    # | T010 | `run_pytest()` | `test_parser.py` | ... |
    if not requirements:
        # #2628: the same level-aware boundary. This one reads a SPEC's Test
        # Mapping section, where #2618 injects `## 9.5 Binding Decision Table`
        # -- a sibling, not a subsection, so it never truncated here. Converted
        # anyway: leaving one hand-rolled boundary beside two shared ones is
        # how the next injected heading finds an edge nobody swept.
        _mapping_title = re.compile(r"10\s*\.\s*Test Mapping\b", re.IGNORECASE)
        section = section_body(drafter_authored(lld_content), _mapping_title)
        if section is not None:
            row_pattern = re.compile(
                r"\|\s*(T\d+)\s*\|\s*`?([^`|]+)`?\s*\|"
            )
            for row_match in row_pattern.finditer(section):
                test_id = row_match.group(1)
                func_name = row_match.group(2).strip()
                requirements.append(f"REQ-{test_id}: {func_name}")

    return requirements


#: #2552: the patterns extract_requirements actually searches, named so a
#: zero-requirements event can say what was looked for without the reader
#: opening this file. Update alongside the extractor.
_REQUIREMENTS_SEARCHED = (
    "'### REQ-x.y:' headers, a '## Requirements'/'## Acceptance Criteria' "
    "numbered list, and a '## 10. Test Mapping' table"
)


def describe_zero_requirements(
    issue_number: int,
    repo_root: Path,
    spec_path: str,
    original_lld_path: Path | None,
    original_lld_readable: bool,
) -> str:
    """The empty requirement set as a named fact (#2552).

    A zero needs a denominator here as much as it did for collected tests
    (#2546): "no requirements declared" and "requirements unreadable" are
    different events, the second names the path it searched, and neither is
    a WARN that scrolls past. The 2026-08-27 near-miss: the leavings sweep
    had cleared the LLD working copy, and a resumed impl stage would have
    fallen back to the spec — whose Section 3 is "Current State", so every
    extraction pattern returns empty — and certified against nothing.
    """
    if original_lld_path is None:
        lld_dir = repo_root / LLD_ACTIVE_DIR
        return (
            f"requirements unreadable: no LLD found for issue "
            f"#{issue_number} under {lld_dir} (searched "
            f"LLD-{issue_number:03d}.md and its dash/unpadded variants), "
            f"and the spec at {spec_path} declares none "
            f"(searched: {_REQUIREMENTS_SEARCHED})"
        )
    if not original_lld_readable:
        return (
            f"requirements unreadable: the LLD at {original_lld_path} "
            f"exists but could not be read, and the spec at {spec_path} "
            f"declares none (searched: {_REQUIREMENTS_SEARCHED})"
        )
    return (
        f"no requirements declared: neither the LLD at "
        f"{original_lld_path} nor the spec at {spec_path} yields any "
        f"(searched: {_REQUIREMENTS_SEARCHED})"
    )


def parse_test_scenarios(test_plan: str) -> list[TestScenario]:  # pragma: no cover
    """Parse test scenarios from test plan section.

    Looks for patterns like:
    - ### Test: test_name
    - | Test Name | Description | Type |
    - **test_name**: description

    Args:
        test_plan: Test plan section content.

    Returns:
        List of TestScenario dicts.
    """
    scenarios: list[TestScenario] = []

    # Pattern 1: ### Test: test_name or ### test_name
    heading_pattern = re.compile(
        r"###\s*(?:Test:\s*)?(\w+)\s*\n(.*?)(?=\n###|\Z)",
        re.DOTALL,
    )
    for match in heading_pattern.finditer(test_plan):
        name = match.group(1)
        content = match.group(2).strip()

        # Extract metadata from content
        scenario: TestScenario = {
            "name": name,
            "description": content[:200] if content else "",
            "requirement_ref": _extract_requirement_ref(content),
            "test_type": _infer_test_type(name, content),
            "mock_needed": _needs_mock(content),
            "assertions": _extract_assertions(content),
        }
        scenarios.append(scenario)

    # Pattern 2: Table format - flexible to handle multiple formats:
    # Format A: | Test Name | Description | Type | Requirement |
    # Format B: | ID | Scenario | Type | Input | Expected Output | Pass Criteria |
    # We extract all rows and parse based on column count
    table_row_pattern = re.compile(r"^\|(.+)\|$", re.MULTILINE)
    rows = table_row_pattern.findall(test_plan)

    header_row = None
    for row in rows:
        cols = [c.strip() for c in row.split("|")]

        # Detect header row (contains common header words)
        header_words = {"id", "test", "name", "scenario", "type", "description", "input", "output", "criteria"}
        # #2318: the exact-match test below misses multi-word headings. The
        # boostgauge #7 LLD leads with `| Test ID | ...`, and "test id" is in
        # neither this set nor the tuple further down, so the heading row was
        # parsed as a scenario and shipped as a test named `test_id` whose
        # docstring was the remaining column names.
        if _is_header_cell(cols[0]) or any(c.lower() in header_words for c in cols[:3]):
            # Skip separator rows (----)
            if all("-" in c or not c for c in cols):
                continue
            header_row = cols
            continue

        # Skip separator rows
        if all("-" in c or not c for c in cols):
            continue

        # Parse data row based on header or position
        if len(cols) >= 3:
            # First non-empty column is typically ID/Name
            name_col = cols[0] if cols[0] else cols[1] if len(cols) > 1 else "unknown"
            # Second column is typically Description/Scenario
            desc_col = cols[1] if len(cols) > 1 else ""
            # Third column is typically Type
            type_col = cols[2] if len(cols) > 2 else ""

            # Skip if name looks like a header (#2318: token-aware, so
            # multi-word headings like "Test ID" are caught too)
            if _is_header_cell(name_col) or name_col.lower() in (
                "id", "test", "name", "scenario", "test name"
            ):
                continue

            # Clean up the name to be a valid test function name
            test_name = re.sub(r"[^\w]+", "_", name_col).strip("_").lower()
            if not test_name:
                continue

            # Detect test type from type column or infer
            test_type_val = type_col.lower() if type_col else "unit"
            if test_type_val not in ("unit", "integration", "e2e"):
                test_type_val = _infer_test_type(test_name, desc_col)

            # Build full description from all remaining columns
            full_desc = " | ".join(c for c in cols[1:] if c and "-" not in c[:3])

            scenario: TestScenario = {
                "name": f"test_{test_name}" if not test_name.startswith("test_") else test_name,
                "description": full_desc[:200],
                "requirement_ref": "",
                "test_type": test_type_val,
                "mock_needed": _needs_mock(full_desc),
                "assertions": [],
            }
            scenarios.append(scenario)

    # Pattern 3: Bold name with description
    bold_pattern = re.compile(r"\*\*(\w+)\*\*:\s*(.+?)(?=\n\*\*|\n\n|\Z)", re.DOTALL)
    for match in bold_pattern.finditer(test_plan):
        name = match.group(1)
        desc = match.group(2).strip()

        # Skip if already captured
        if any(s["name"] == name for s in scenarios):
            continue

        scenario: TestScenario = {
            "name": name,
            "description": desc,
            "requirement_ref": _extract_requirement_ref(desc),
            "test_type": _infer_test_type(name, desc),
            "mock_needed": _needs_mock(desc),
            "assertions": _extract_assertions(desc),
        }
        scenarios.append(scenario)

    return scenarios


#: Words that appear in test-table COLUMN HEADINGS and never in a scenario id.
#: Used token-wise so multi-word headings are recognised without enumerating
#: every phrasing (#2318).
_HEADER_TOKENS = frozenset({
    "id", "ids", "test", "tests", "name", "scenario", "scenarios", "type",
    "description", "input", "inputs", "output", "outputs", "expected",
    "criteria", "criterion", "behavior", "behaviour", "status", "req",
    "requirement", "requirements", "pass", "notes", "no", "num", "number",
})


def _is_header_cell(cell: str) -> bool:
    """True when a table cell is a column HEADING rather than a scenario id.

    #2318: a heading row leaked through as a test. The checks it evaded both
    compared the whole cell against a fixed list, so `Test ID` -- two header
    words with a space between them -- matched nothing and became a test
    function named `test_id`, carrying the remaining column names as its
    docstring. It was one of the 36 scenarios the boostgauge #7 run planned,
    scaffolded, reviewed and graded against, and it never existed.

    Deciding token-wise rather than by phrase means `Test ID`, `Test Name`,
    `Req ID`, `Expected Output` and any other combination are all recognised
    without a list of phrasings that the next LLD format can slip past.

    A cell qualifies only when it is non-empty and EVERY alphanumeric token
    in it is a heading word, so `T010` and `First run no config` stay data.
    """
    tokens = re.findall(r"[A-Za-z0-9]+", cell.lower())
    if not tokens:
        return False
    return all(token in _HEADER_TOKENS for token in tokens)


def _extract_requirement_ref(content: str) -> str:  # pragma: no cover
    """Extract requirement reference from content."""
    match = re.search(r"REQ-[\d.]+", content)
    return match.group(0) if match else ""


def _requirement_refs(content: str) -> list[str]:
    """Every requirement reference in content, in order (#4680)."""
    return re.findall(r"REQ-[\d.]+", content)


def _infer_test_type(name: str, content: str) -> str:  # pragma: no cover
    """Infer test type from name and content."""
    name_lower = name.lower()
    content_lower = content.lower()

    if "e2e" in name_lower or "end-to-end" in content_lower:
        return "e2e"
    if "integration" in name_lower or "integration" in content_lower:
        return "integration"
    if "browser" in content_lower or "ui" in name_lower:
        return "browser"
    if "api" in name_lower and "integration" in content_lower:
        return "integration"

    return "unit"


def _needs_mock(content: str) -> bool:  # pragma: no cover
    """Determine if mocking is needed based on content."""
    mock_indicators = [
        "mock",
        "stub",
        "fake",
        "api",
        "database",
        "external",
        "network",
        "filesystem",
    ]
    content_lower = content.lower()
    return any(indicator in content_lower for indicator in mock_indicators)


def _extract_assertions(content: str) -> list[str]:  # pragma: no cover
    """Extract assertion descriptions from content."""
    assertions = []

    # Look for "verify" or "assert" statements
    patterns = [
        r"verify\s+(.+?)(?:\.|$)",
        r"assert\s+(.+?)(?:\.|$)",
        r"should\s+(.+?)(?:\.|$)",
        r"must\s+(.+?)(?:\.|$)",
    ]

    for pattern in patterns:
        for match in re.finditer(pattern, content, re.IGNORECASE):
            assertion = match.group(1).strip()
            if assertion and len(assertion) > 5:
                assertions.append(assertion)

    return assertions[:5]  # Limit to 5 assertions


def extract_coverage_target(lld_content: str) -> int:
    """Extract coverage target from LLD.

    Looks for patterns like:
    - Coverage: 90%
    - Target coverage: 85%
    - Code coverage >= 80%
    - Coverage Target: ≥89%   (#1943: comparators before the number)

    #1943: every live LLD writes its target as '≥N%', which the old
    digit-first patterns could not parse — extraction silently fell to
    the default, nullifying the #1940 repo-gate pin at the consumer end
    (a declared 89 ran as 95).

    Args:
        lld_content: Full LLD content.

    Returns:
        Coverage target percentage (default 95, per ADR 0207).
    """
    declared = declared_coverage_target(lld_content)
    if declared is not None:
        return declared
    return 95  # Default (see ADR 0207: LLM Team Coverage Targets)


def declared_coverage_target(lld_content: str) -> int | None:
    """The coverage target the LLD declares, or None when it declares none
    (#3089). `extract_coverage_target` is this with ADR 0207's 95 in place of
    None; N0 needs the difference, because an undeclared target leaves each
    framework its own (95 for line coverage, 100 for Playwright's
    scenarios), while a declared one governs every framework of the run.
    Declaring none is a legitimate answer, so None is quiet."""
    comparator = r"(?:[≥≤>=<≧≦]|>=|<=)?\s*"
    patterns = [
        rf"coverage(?: target)?[:\*\s]+{comparator}(\d+)%",
        rf"target coverage[:\*\s]+{comparator}(\d+)%",
        rf"code coverage[:\*\s]*{comparator}(\d+)%",
        r"(\d+)%\s*coverage",
    ]

    for pattern in patterns:
        match = re.search(pattern, lld_content, re.IGNORECASE)
        if match:
            return int(match.group(1))
    return None


def extract_files_to_modify(lld_content: str) -> list[dict]:  # pragma: no cover
    """Extract files to modify from LLD or Implementation Spec.

    Supports two table formats:
    - LLD: ### 2.1 Files Changed — | File | Change Type | Description |
    - Spec: ## 2. Files to Implement — | Order | File | Change Type | Description |

    Args:
        lld_content: Full LLD or spec markdown content.

    Returns:
        List of dicts with 'path', 'change_type', and 'description'.

    Raises:
        WorkflowParsingError: #3585 (ledger 0908, load_lld.py:896) when there
            is no such table, or it names no file. Both used to return [],
            with no message, and the run went on with no red-phase import
            until N4 found nothing to implement.
    """
    files = []

    # Pattern 1: LLD format — ### 2.1 Files Changed
    lld_pattern = re.compile(
        r"###?\s*2\.1[^\n]*Files Changed[^\n]*\n"
        r"\n*"
        r"\|[^\n]+\n"
        r"\|[-|\s]+\n"
        r"((?:\|[^\n]+\n)+)",
        re.IGNORECASE,
    )

    # Pattern 2: Spec format — ## 2. Files to Implement
    spec_pattern = re.compile(
        r"##\s*2\.\s*Files to Implement[^\n]*\n"
        r"\n*"
        r"\|[^\n]+\n"
        r"\|[-|\s]+\n"
        r"((?:\|[^\n]+\n)+)",
        re.IGNORECASE,
    )

    # Pre-compute code fence regions to skip false-positive matches
    # inside ```...``` blocks (Issue #471)
    fence_regions = [
        (m.start(), m.end())
        for m in re.finditer(r"```.*?```", lld_content, re.DOTALL)
    ]

    # Try spec pattern first (more specific header), fall back to LLD pattern
    # Skip matches inside code fences (Issue #471)
    match = None
    table_format = "spec"
    for m in spec_pattern.finditer(lld_content):
        if not any(s <= m.start() < e for s, e in fence_regions):
            match = m
            break

    if not match:
        table_format = "lld"
        for m in lld_pattern.finditer(lld_content):
            if not any(s <= m.start() < e for s, e in fence_regions):
                match = m
                break

    if not match:
        raise WorkflowParsingError(
            "no Files to Implement table: expected '## 2. Files to Implement' "
            "(spec) or '### 2.1 Files Changed' (LLD) followed by a table"
        )

    table_rows = match.group(1)

    # Detect column count from first data row to handle both formats
    # LLD: | File | Change Type | Description |  (3 data columns)
    # Spec: | Order | File | Change Type | Description |  (4 data columns)
    for line in table_rows.strip().split("\n"):
        cols = [c.strip() for c in line.strip().strip("|").split("|")]

        if len(cols) >= 4 and table_format == "spec":
            # Spec format: Order | File | Change Type | Description
            path_raw = cols[1].strip().strip("`")
            change_type = cols[2].strip()
            description = cols[3].strip()
        elif len(cols) >= 3:
            # LLD format: File | Change Type | Description
            path_raw = cols[0].strip().strip("`")
            change_type = cols[1].strip()
            description = cols[2].strip()
        else:
            continue

        # Skip header-like rows
        if path_raw.lower() in ("file", "path", "filename", "order"):
            continue
        # Skip rows where path looks like a number (order column leaked)
        if path_raw.isdigit():
            continue
        # Issue #472: skip directory entries — these should be mkdir'd, not written
        if change_type.lower().startswith("add") and "directory" in change_type.lower():
            continue
        if path_raw.endswith("/"):
            continue

        files.append({
            "path": path_raw,
            "change_type": change_type,
            "description": description,
        })

    if not files:
        raise WorkflowParsingError(
            "the Files to Implement table names no file (only headers, "
            "directories or order numbers)"
        )
    return files


def _load_from_issue(  # pragma: no cover
    state: TestingWorkflowState,
    issue_number: int,
    repo_root: Path,
) -> dict[str, Any]:
    """Load issue body via gh CLI and construct synthetic LLD content.

    Issue #287: --issue-only mode for lightweight workflows.

    Args:
        state: Current workflow state.
        issue_number: GitHub issue number.
        repo_root: Target repository root path.

    Returns:
        State updates with synthetic LLD content from issue body.
    """
    gate_log(f"[N0] Issue-only mode: fetching issue #{issue_number} body...")

    try:
        result = run_command(
            ["gh", "issue", "view", str(issue_number), "--json", "title,body"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            cwd=str(repo_root),
        )
    except (subprocess.TimeoutExpired, FileNotFoundError) as e:
        return {"error_message": f"Failed to fetch issue #{issue_number}: {e}"}

    if result.returncode != 0:
        return {"error_message": f"Issue #{issue_number} not found: {result.stderr.strip()}"}

    try:
        issue_data = json.loads(result.stdout)
    except json.JSONDecodeError:
        return {"error_message": f"Invalid JSON from gh issue view: {result.stdout[:200]}"}

    title = issue_data.get("title", f"Issue #{issue_number}")
    body = issue_data.get("body", "")

    if not body:
        return {"error_message": f"Issue #{issue_number} has no body content"}

    # Construct synthetic LLD content from issue title + body
    lld_content = (
        f"# {issue_number} - {title}\n\n"
        f"**Status:** APPROVED (issue-only mode)\n\n"
        f"## Description\n\n{body}\n"
    )

    gate_log(f"    Issue title: {title}")
    gate_log(f"    Body length: {len(body)} chars")

    # Extract what we can from the issue body.
    # #3585 (ledger 0908, load_lld.py:1001): Issue #608 enforces Section 10,
    # and issue-only mode used to swallow its absence into an empty plan and
    # report success. The issue body is the plan here, so it must carry one.
    try:
        test_plan_section = extract_test_plan_section(lld_content)
    except WorkflowParsingError as e:
        return _halt_spec_unusable(
            f"issue-only mode: the body of issue #{issue_number} has no "
            f"Section 10 test plan ({e}); add a '## 10. Test Plan' section to "
            f"the issue"
        )
    test_scenarios = parse_test_scenarios(test_plan_section) if test_plan_section else []
    detected_types = detect_test_types(lld_content)
    requirements = extract_requirements(lld_content)
    coverage_target, governing_target, target_source = resolve_coverage_target(
        state, lld_content, f"the body of issue #{issue_number}",
    )
    try:
        files_to_modify = extract_files_to_modify(lld_content)
    except WorkflowParsingError as e:
        # #3585 (ledger 0908, load_lld.py:896)
        return _halt_spec_unusable(
            f"issue-only mode: the body of issue #{issue_number} names no "
            f"files to implement ({e}); add a '## 2. Files to Implement' table"
        )

    gate_log(f"    Found {len(test_scenarios)} test scenarios")
    gate_log(f"    Detected test types: {detected_types}")

    # Create audit directory
    audit_dir = create_testing_audit_dir(issue_number, repo_root)

    # Save synthetic LLD to audit trail
    file_num = next_file_number(audit_dir)
    save_audit_file(audit_dir, file_num, "issue-only-spec.md", lld_content)

    # Issue #381: Detect test framework(s). #4236: every one is kept.
    # #3089: the target the run uses (the operator's, else the issue's
    # declared one) governs every framework; with neither, each keeps its own.
    try:
        fw_configs = _framework_configs(lld_content, str(repo_root), governing_target)  # #3707
        gate_only = _gate_only_configs(fw_configs, str(repo_root), governing_target)  # #4437
    except ValueError as e:
        return _framework_resolution_failed(issue_number, e)
    frameworks = [config["framework"] for config in fw_configs]
    _log_frameworks(lld_content, str(repo_root), fw_configs, gate_only)

    try:
        _require_target_python_environments(repo_root, fw_configs, gate_only, files_to_modify)
    except TargetEnvironmentError as e:
        return _target_environment_failed(issue_number, e)

    # Log workflow start
    log_workflow_execution(
        target_repo=repo_root,
        issue_number=issue_number,
        workflow_type="testing",
        event="start",
        details={
            "mode": "issue-only",
            "title": title,
            "body_length": len(body),
            "scenario_count": len(test_scenarios),
            "frameworks": [f.value for f in frameworks],
            "coverage_target": coverage_target,
            "coverage_target_source": target_source,
        },
    )

    return {
        "lld_content": lld_content,
        "lld_path": f"issue-only:#{issue_number}",
        "test_plan_section": test_plan_section or "",
        "test_scenarios": test_scenarios,
        "detected_test_types": detected_types or ["unit"],
        "coverage_target": coverage_target,
        "coverage_target_source": target_source,
        "requirements": requirements,
        "files_to_modify": files_to_modify,
        "audit_dir": str(audit_dir),
        "file_counter": next_file_number(audit_dir),
        "framework_config": checkpoint_safe(fw_configs[0]),  # #3708: strings, not enums
        "framework_configs": [checkpoint_safe(c) for c in fw_configs],  # #4236
        "gate_only_framework_configs": [checkpoint_safe(c) for c in gate_only],  # #4437
        "total_scenarios": len(test_scenarios),
    }


def load_lld(state: TestingWorkflowState) -> dict[str, Any]:  # pragma: no cover
    """N0: Load LLD and extract test plan.

    Args:
        state: Current workflow state.

    Returns:
        State updates with LLD content and test plan data.
    """
    issue_number = state.get("issue_number", 0)

    if not issue_number:
        return {"error_message": "No issue number provided"}

    gate_log(f"[N0] Loading implementation spec for issue #{issue_number}...")

    # Check for mock mode
    if state.get("mock_mode"):
        return _mock_load_lld(state)

    # Get repo root
    repo_root_str = state.get("repo_root", "")
    repo_root = Path(repo_root_str) if repo_root_str else get_repo_root()

    # Issue #287: --issue-only mode — fetch issue body, skip spec/LLD search
    if state.get("issue_only"):
        return _load_from_issue(state, issue_number, repo_root)

    # Issue #384: Find Implementation Spec (NOT raw LLD)
    lld_path = state.get("lld_path", "")
    if lld_path:
        lld_path_obj = Path(lld_path)
    else:
        lld_path_obj = find_spec_path(issue_number, repo_root)

    # Issue #380: If not found in worktree, try original (main) repo
    if (not lld_path_obj or not lld_path_obj.exists()) and state.get("original_repo_root"):
        original_root = Path(state["original_repo_root"])
        if original_root != repo_root:
            print(f"    Spec not found in worktree, checking main repo: {original_root}")
            lld_path_obj = find_spec_path(issue_number, original_root)

    # Issue #384: No spec found — exit with specific command to generate one
    if not lld_path_obj or not lld_path_obj.exists():
        # #2298: point at the DURABLE repo, not the worktree. The worktree is
        # torn down by RESTORE seconds after this prints, so a command naming
        # it is already stale by the time the operator reads the log.
        durable_root = Path(state.get("original_repo_root") or repo_root)
        cmd = build_spec_command(issue_number, durable_root)
        error_msg = (
            f"\n"
            f"    +==============================================================+\n"
            f"    |  No Implementation Spec found for issue #{issue_number:<20}|\n"
            f"    |                                                              |\n"
            f"    |  This is a MISSING REQUIRED INPUT, not a transient fault.    |\n"
            f"    |  The spec stage should have produced it and did not, so      |\n"
            f"    |  retrying this stage cannot change the outcome.              |\n"
            f"    |                                                              |\n"
            f"    |  Fix the SPEC stage first, then relaunch.                    |\n"
            f"    +==============================================================+\n"
            f"\n"
            f"    {cmd}\n"
        )
        print(error_msg)
        return {
            # The marker is what the orchestrator's transience classifier keys
            # off (#2298). Kept as a constant rather than matched by prose so
            # a reworded banner cannot silently make this retryable again.
            "error_message": (
                f"{MISSING_REQUIRED_INPUT}: no implementation spec found for "
                f"issue #{issue_number}. The spec stage should have produced "
                f"it. Run: {cmd}"
            )
        }

    print(f"    Spec path: {lld_path_obj}")

    # Read spec content
    try:
        lld_content = lld_path_obj.read_text(encoding="utf-8")
    except OSError as e:
        return {"error_message": f"Failed to read LLD: {e}"}

    # --------------------------------------------------------------------------
    # GUARD: Validate LLD content
    # --------------------------------------------------------------------------
    if not lld_content or len(lld_content) < 100:
        print(f"    [GUARD] BLOCKED: LLD content too short ({len(lld_content)} chars)")
        return {"error_message": "GUARD: LLD content too short"}

    # #3585 (ledger 0908, load_lld.py:1146): an unapproved spec halts. It
    # used to print a WARNING and go on to build from it.
    if "APPROVED" not in lld_content.upper():
        return _halt_spec_unusable(
            f"the implementation spec at {lld_path_obj} carries no APPROVED "
            f"marker, so it may not have passed review; N0 will not build "
            f"from it"
        )
    # --------------------------------------------------------------------------

    # Issue #656: Also load the original LLD if we loaded an impl spec.
    # The impl spec's Section 3 is "Current State", not "Requirements",
    # and its Section 10 may use a different format. The original LLD
    # has the canonical Section 3 (Requirements) and Section 10.1 (Test Scenarios).
    # No separate LLD at all is a legitimate state: the spec serves for both.
    original_lld_content = lld_content  # default: use spec content
    original_lld_readable = False  # #2552: tracked for the zero-req event
    try:
        original_lld_path = find_lld_path(issue_number, repo_root)
        if not original_lld_path and state.get("original_repo_root"):
            original_lld_path = find_lld_path(
                issue_number, Path(state["original_repo_root"])
            )
    except LLDRebuildFailed as e:
        # #3585 (ledger 0908, load_lld.py:324): already said at ERROR.
        return {"error_message": str(e)}
    if original_lld_path and original_lld_path.exists():
        try:
            original_lld_content = original_lld_path.read_text(encoding="utf-8")
            original_lld_readable = True
            print(f"    Original LLD: {original_lld_path}")
        except OSError as e:
            # #3585 (ledger 0908, load_lld.py:1164): it used to print a WARN
            # and go on with the spec standing in for the LLD it had found.
            return _halt_input_unreadable(
                f"the original LLD for issue #{issue_number} at "
                f"{original_lld_path} could not be read: "
                f"{type(e).__name__}: {e}"
            )
    else:
        print("    [INFO] No separate LLD found, using spec content for parsing")

    # Extract test plan section — try original LLD first, fall back to spec
    # Issue #608: Now enforces Section 10 and raises WorkflowParsingError on failure
    # #3585 (ledger 0908, load_lld.py:1180, :1182): each source's error is
    # recorded. A spec whose Section 10 serves after the LLD's failed is the
    # order #656 set, and the LLD's error is printed; neither serving halts.
    test_plan_section = ""
    section_errors: list[str] = []
    for content_source, label, where in [
        (original_lld_content, "original LLD", original_lld_path or lld_path_obj),
        (lld_content, "spec", lld_path_obj),
    ]:
        error = spec_structure_error(content_source)
        if error:
            section_errors.append(f"the {label} at {where}: {error}")
            continue
        test_plan_section = extract_test_plan_section(content_source)
        if test_plan_section:
            break
        section_errors.append(f"the {label} at {where}: Section 10 is empty")
    if not test_plan_section:
        return _halt_spec_unusable(
            f"no Section 10 test plan for issue #{issue_number}: "
            + "; ".join(section_errors)
        )
    for error in section_errors:
        print(f"    [N0] no usable test plan in {error}; using the next source")

    # Parse test scenarios.
    #
    # #2316: prefer the spec's EXECUTABLE Section 10 test functions over
    # scenarios inferred from the LLD's tables. When the spec ships runnable
    # functions they are the contract -- names, bodies and assertions all
    # decided by the spec author -- and the scaffolder emits them verbatim
    # instead of one `assert False` stub per table row.
    #
    # The table path remains for specs that carry no executable functions,
    # which is why this is a preference and not a replacement.
    #
    # #4680: the TypeScript test calls in Section 10 are the rest of that
    # contract. They join the scenarios N1 counts and reviews; the pytest
    # scaffold still emits only the Python functions, from `spec_test_suite`.
    spec_test_suite = extract_spec_test_functions(lld_content)
    python_scenarios: list[TestScenario] = []
    typescript_scenarios: list[TestScenario] = []
    if spec_test_suite["functions"]:
        python_scenarios = scenarios_from_spec_functions(spec_test_suite["functions"])
        typescript_scenarios = scenarios_from_spec_typescript_tests(lld_content)
        test_scenarios = python_scenarios + typescript_scenarios
        print(
            f"    Found {len(python_scenarios)} executable test functions and "
            f"{len(typescript_scenarios)} TypeScript test calls in the spec's "
            f"Section 10 — using them as the contract"
        )
        table_scenarios = parse_test_scenarios(test_plan_section)
        if len(table_scenarios) != len(test_scenarios):
            # Not an error: the tables summarise as well as enumerate, so a
            # count above the function count is the normal shape. Printed so
            # a reader can see WHY the scaffolded count differs from the
            # table row count they can see in the LLD.
            print(
                f"    (the test-plan tables would have yielded "
                f"{len(table_scenarios)} scenarios; the executable functions win)"
            )
    else:
        spec_test_suite = {"imports": "", "functions": []}
        test_scenarios = parse_test_scenarios(test_plan_section)
        print(f"    Found {len(test_scenarios)} test scenarios")

    # Detect test types
    detected_types = detect_test_types(lld_content)
    print(f"    Detected test types: {detected_types}")

    # Extract requirements — use original LLD (has Section 3: Requirements)
    requirements = extract_requirements(original_lld_content)
    if not requirements:
        # Diagnostic: try spec content as fallback
        requirements = extract_requirements(lld_content)
        if requirements:
            print(f"    Found {len(requirements)} requirements (from spec)")
        else:
            # #2552: a named event, never a WARN that scrolls past;
            # declared-none and unreadable are different repairs, and the
            # second names the path it searched. #3585 (ledger 0908,
            # load_lld.py:1224): the event is a halt at N0. It used to travel
            # in state as `requirements_empty_reason` while the run went on
            # until N1's guard or the N4b gate refused the zero.
            return _halt_spec_unusable(describe_zero_requirements(
                issue_number, repo_root, str(lld_path_obj),
                original_lld_path, original_lld_readable,
            ))
    else:
        print(f"    Found {len(requirements)} requirements (from LLD)")

    # #4680: now the requirements are known, each TypeScript test joins on the
    # tag it cites that names one of them, not on its criteria row's tag.
    if typescript_scenarios:
        from assemblyzero.workflows.testing.nodes.review_test_plan import (
            extract_requirement_ids,
        )

        typescript_scenarios = scenarios_from_spec_typescript_tests(
            lld_content, extract_requirement_ids(requirements),
        )
        test_scenarios = python_scenarios + typescript_scenarios

    # #4266: the operator's flag, else the spec's declared target, else ADR 0207.
    coverage_target, governing_target, target_source = resolve_coverage_target(
        state, lld_content, f"the spec at {lld_path_obj}",
    )

    # Extract files to modify from Section 2.1
    try:
        files_to_modify = extract_files_to_modify(lld_content)
    except WorkflowParsingError as e:
        # #3585 (ledger 0908, load_lld.py:896)
        return _halt_spec_unusable(
            f"the implementation spec at {lld_path_obj} names no files to "
            f"implement for issue #{issue_number}: {e}"
        )
    print(f"    Found {len(files_to_modify)} files to modify")

    # Create audit directory
    audit_dir = create_testing_audit_dir(issue_number, repo_root)
    print(f"    Audit dir: {audit_dir}")

    # Save LLD to audit trail
    file_num = next_file_number(audit_dir)
    save_audit_file(audit_dir, file_num, "lld.md", lld_content)

    # Save extracted test plan
    file_num = next_file_number(audit_dir)
    test_plan_content = "# Extracted Test Plan\n\n## Scenarios\n\n"
    for scenario in test_scenarios:
        test_plan_content += f"### {scenario['name']}\n"
        test_plan_content += f"- Type: {scenario['test_type']}\n"
        test_plan_content += f"- Requirement: {scenario['requirement_ref']}\n"
        test_plan_content += f"- Mock needed: {scenario['mock_needed']}\n"
        test_plan_content += f"- Description: {scenario['description']}\n\n"
    save_audit_file(audit_dir, file_num, "test-plan.md", test_plan_content)

    # Issue #381: Detect test framework(s). #4236: every one is kept.
    # #3089, #4266: the target the run uses (the operator's, else the spec's
    # declared one) governs every framework; with neither, each keeps its own.
    try:
        fw_configs = _framework_configs(  # #3707
            lld_content, str(repo_root), governing_target,
        )
        gate_only = _gate_only_configs(fw_configs, str(repo_root), governing_target)  # #4437
    except ValueError as e:
        return _framework_resolution_failed(issue_number, e)
    frameworks = [config["framework"] for config in fw_configs]
    _log_frameworks(lld_content, str(repo_root), fw_configs, gate_only)

    try:
        _require_target_python_environments(repo_root, fw_configs, gate_only, files_to_modify)
    except TargetEnvironmentError as e:
        return _target_environment_failed(issue_number, e)

    # Log workflow start
    log_workflow_execution(
        target_repo=repo_root,
        issue_number=issue_number,
        workflow_type="testing",
        event="start",
        details={
            "lld_path": str(lld_path_obj),
            "scenario_count": len(test_scenarios),
            "test_types": detected_types,
            "frameworks": [f.value for f in frameworks],
            "coverage_target": coverage_target,
            "coverage_target_source": target_source,
        },
    )

    return {
        "lld_path": str(lld_path_obj),
        # #2024: the canonical LLD, which is NOT lld_path -- that key holds the
        # SPEC here (legacy name; see find_spec_path above). The completeness
        # gate needs Section 3 "Requirements", and only the LLD has it: the
        # spec's Section 3 is "Current State". #656 already resolves this path
        # for its own use; it was simply never put in state for anyone else.
        "original_lld_path": str(original_lld_path) if original_lld_path else "",
        "lld_content": lld_content,
        "test_plan_section": test_plan_section,
        "test_scenarios": test_scenarios,
        # #2316: the spec's executable test bodies, for the scaffolder to emit
        # verbatim. Empty when the spec carries none, which is the scaffolder's
        # signal to fall back to generating from scenario metadata.
        "spec_test_suite": spec_test_suite,
        "detected_test_types": detected_types,
        "coverage_target": coverage_target,
        "coverage_target_source": target_source,
        "requirements": requirements,
        "files_to_modify": files_to_modify,
        "audit_dir": str(audit_dir),
        "file_counter": file_num,
        "iteration_count": 0,
        "error_message": "",
        "framework_config": checkpoint_safe(fw_configs[0]),  # #3708: strings, not enums
        "framework_configs": [checkpoint_safe(c) for c in fw_configs],  # #4236
        "gate_only_framework_configs": [checkpoint_safe(c) for c in gate_only],  # #4437
        "total_scenarios": len(test_scenarios),
    }


def _mock_load_lld(state: TestingWorkflowState) -> dict[str, Any]:  # pragma: no cover
    """Mock implementation for testing."""
    issue_number = state.get("issue_number", 42)

    # Get repo root for audit dir
    repo_root_str = state.get("repo_root", "")
    repo_root = Path(repo_root_str) if repo_root_str else get_repo_root()

    audit_dir = create_testing_audit_dir(issue_number, repo_root)

    mock_lld = f"""# LLD-{issue_number:03d}: Mock Feature

## 1. Context & Goal

* **Issue:** #{issue_number}
* **Status:** Approved (Gemini Review, 2026-01-30)

## 3. Requirements

1. REQ-1: The system must handle user login
2. REQ-2: The system must validate input
3. REQ-3: The system must log errors

## 10. Test Plan

### test_login_success
Verify that valid credentials result in successful login.
Requirement: REQ-1

### test_login_failure
Verify that invalid credentials return error.
Requirement: REQ-1
Mock: authentication service

### test_input_validation
Verify that invalid input is rejected.
Requirement: REQ-2

**Final Status:** APPROVED
"""

    mock_scenarios: list[TestScenario] = [
        {
            "name": "test_login_success",
            "description": "Verify successful login with valid credentials",
            "requirement_ref": "REQ-1",
            "test_type": "unit",
            "mock_needed": False,
            "assertions": ["login returns success", "session is created"],
        },
        {
            "name": "test_login_failure",
            "description": "Verify error on invalid credentials",
            "requirement_ref": "REQ-1",
            "test_type": "unit",
            "mock_needed": True,
            "assertions": ["returns error", "no session created"],
        },
        {
            "name": "test_input_validation",
            "description": "Verify input validation",
            "requirement_ref": "REQ-2",
            "test_type": "unit",
            "mock_needed": False,
            "assertions": ["rejects invalid input"],
        },
    ]

    file_num = next_file_number(audit_dir)
    mock_lld_path = save_audit_file(audit_dir, file_num, "lld.md", mock_lld)

    # #4266: the operator's flag wins here too. Without it the mock run's
    # target is 90, on every framework (#3089).
    flagged = state.get("coverage_target")
    mock_target = flagged if flagged is not None else 90
    target_source = (
        "--coverage-target, the operator's flag" if flagged is not None
        else "the mock run's fixed target"
    )
    print(f"    Coverage target: {mock_target}% ({target_source})")

    # Issue #381: Detect test framework (even in mock mode). #4236: every one.
    try:
        fw_configs = _framework_configs(mock_lld, str(repo_root), mock_target)  # #3707
        gate_only = _gate_only_configs(fw_configs, str(repo_root), mock_target)  # #4437
    except ValueError as e:
        return _framework_resolution_failed(issue_number, e)

    print(f"    [MOCK] Loaded mock LLD for issue #{issue_number}")
    _log_frameworks(mock_lld, str(repo_root), fw_configs, gate_only)

    return {
        # #3811: the mock LLD is the file just written, so a reader of this path
        # (the completeness gate) finds it. The repository path it used to name
        # was never written in mock mode.
        "lld_path": str(mock_lld_path),
        "lld_content": mock_lld,
        "test_plan_section": "### test_login_success\n...",
        "test_scenarios": mock_scenarios,
        "detected_test_types": ["unit"],
        "coverage_target": mock_target,
        "coverage_target_source": target_source,
        "requirements": ["REQ-1: User login", "REQ-2: Input validation", "REQ-3: Error logging"],
        "audit_dir": str(audit_dir),
        "file_counter": file_num,
        "iteration_count": 0,
        "error_message": "",
        "framework_config": checkpoint_safe(fw_configs[0]),  # #3708: strings, not enums
        "framework_configs": [checkpoint_safe(c) for c in fw_configs],  # #4236
        "gate_only_framework_configs": [checkpoint_safe(c) for c in gate_only],  # #4437
        "total_scenarios": len(mock_scenarios),
    }
