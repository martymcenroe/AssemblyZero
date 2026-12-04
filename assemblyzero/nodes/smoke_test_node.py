"""Smoke test node for LangGraph TDD workflow.

This module provides smoke testing functionality that runs after the GREEN phase
to catch integration breaks that unit tests with mocks might miss.

Entry points come from two places (#4899):

- every ``tools/run_*.py`` script, run as ``python tools/run_<name>.py --help``;
- every script the project's ``pyproject.toml`` declares under
  ``[tool.poetry.scripts]`` or ``[project.scripts]``. A declared script is
  invoked by calling its ``module:attr`` callable directly, the way the
  console-script wrapper an install would generate does: ``python -c`` imports
  ``module`` with the project root (and ``src/``, when present) on
  ``PYTHONPATH``, sets ``sys.argv`` to ``[<name>, "--help"]`` and exits with
  the callable's return value. It is not run as ``poetry run <name> --help``,
  which needs Poetry and an installed copy of the project; the direct call
  needs neither, like the ``tools/run_*.py`` route.

A project with neither still halts loudly (#3289, #4615).

Ref: Issue #172, LLD: docs/LLDs/active/172-smoke-test-node.md
"""

import logging
import os
import re
import subprocess
import sys
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict

from assemblyzero.core import alert as _alert

logger = logging.getLogger(__name__)


def alert_operator(*args, **kwargs):
    return _alert.alert_operator(*args, **kwargs)


def _emit_error(message: str) -> None:
    logger.error("%s", message)
    print(f"ERROR: {message}", file=sys.stderr, flush=True)


class SmokeTestResult(TypedDict):
    """Result from running a single smoke test."""
    success: bool
    entry_point: str
    error_type: str | None
    error_message: str | None
    execution_time_ms: int


class SmokeTestState(TypedDict):
    """State for smoke test node in LangGraph."""
    smoke_test_enabled: bool
    smoke_test_results: list[SmokeTestResult]
    smoke_test_passed: bool
    project_root: Path


@dataclass(frozen=True)
class DeclaredScript:
    """A script ``pyproject.toml`` declares (#4899): ``name = "module:attr"``."""

    name: str
    target: str
    table: str
    project_root: Path

    def __str__(self) -> str:
        return f"{self.name} = {self.target!r} ({self.table} in {self.project_root / 'pyproject.toml'})"


# Runs a declared script's callable as its console-script wrapper would.
# The name, module and attribute arrive as arguments, never in the code.
_DECLARED_SCRIPT_RUNNER = (
    "import importlib, sys\n"
    "name, module, attr = sys.argv[1:4]\n"
    "sys.argv = [name, '--help']\n"
    "target = importlib.import_module(module)\n"
    "for part in attr.split('.'):\n"
    "    target = getattr(target, part)\n"
    "sys.exit(target())\n"
)


def _script_target(value: object) -> str:
    """The ``module:attr`` reference a script table entry names, or ``""``.

    Poetry allows a table form, ``{ callable = "module:attr" }``, beside the
    plain string; any other shape returns ``""`` and fails when run.
    """
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict) and isinstance(value.get("callable"), str):
        return value["callable"].strip()
    return ""


def discover_declared_scripts(project_root: Path) -> list[DeclaredScript]:
    """Scripts declared in ``[tool.poetry.scripts]`` and ``[project.scripts]`` (#4899).

    Returns an empty list when there is no ``pyproject.toml``. A file that does
    not parse is an error: it is reported, alerted and raised, never read as
    "no scripts".
    """
    pyproject = project_root / "pyproject.toml"
    if not pyproject.is_file():
        return []
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        msg = f"cannot read declared scripts from {pyproject}: {type(exc).__name__}: {exc}"
        _emit_error(msg)
        alert_operator(
            what="smoke test could not read pyproject.toml scripts",
            where="assemblyzero.nodes.smoke_test_node:discover_declared_scripts",
            cause=msg,
            consequence="raising to stop smoke test node",
            repo=str(project_root),
        )
        raise
    tables = (
        ("[project.scripts]", data.get("project", {}).get("scripts", {})),
        ("[tool.poetry.scripts]", data.get("tool", {}).get("poetry", {}).get("scripts", {})),
    )
    declared: dict[str, DeclaredScript] = {}
    for table_name, table in tables:
        for name, value in table.items():
            if name not in declared:
                declared[name] = DeclaredScript(
                    name=name,
                    target=_script_target(value),
                    table=table_name,
                    project_root=project_root,
                )
    return [declared[name] for name in sorted(declared)]


def discover_entry_points(project_root: Path) -> list[Path | DeclaredScript]:
    """Find all tools/run_*.py entry points and declared scripts in the project.

    ``tools/run_*.py`` paths come first, sorted, then the scripts
    ``pyproject.toml`` declares (``discover_declared_scripts``, #4899).
    Excludes __pycache__ and hidden directories (.*) from discovery.
    Raises FileNotFoundError when the tools/ directory does not exist and
    ``pyproject.toml`` declares no script.
    """
    declared = discover_declared_scripts(project_root)
    tools_dir = project_root / "tools"
    if not tools_dir.exists() or not tools_dir.is_dir():
        if declared:
            return list(declared)
        msg = (
            f"tools/ directory missing under project_root: {tools_dir}, "
            "and pyproject.toml declares no [tool.poetry.scripts] or [project.scripts]"
        )
        _emit_error(msg)
        raise FileNotFoundError(msg)

    entry_points: list[Path] = []
    for path in tools_dir.rglob("run_*.py"):
        # Exclude __pycache__ and hidden directories
        if "__pycache__" in path.parts:
            continue
        if any(part.startswith(".") for part in path.parts):
            continue
        entry_points.append(path)

    return [*sorted(entry_points), *declared]


def parse_import_error(stderr: str) -> tuple[str | None, str | None]:
    """Extract error type and module from import error output.
    
    Args:
        stderr: Standard error output from the subprocess
        
    Returns:
        Tuple of (error_type, module_name) or (None, None) if not an import error
    """
    # Match ModuleNotFoundError: No module named 'foo'
    module_not_found = re.search(r"ModuleNotFoundError: No module named ['\"]([^'\"]+)['\"]", stderr)
    if module_not_found:
        return ("ModuleNotFoundError", module_not_found.group(1))
    
    # Match ImportError: cannot import name 'foo' from 'bar'
    import_error = re.search(r"ImportError: (.+)", stderr)
    if import_error:
        return ("ImportError", import_error.group(1))
    
    return (None, None)


def _declared_script_env(script: DeclaredScript) -> dict[str, str]:
    """The environment a declared script runs in: its project on ``PYTHONPATH``."""
    roots = [str(script.project_root)]
    if (script.project_root / "src").is_dir():
        roots.append(str(script.project_root / "src"))
    env = os.environ.copy()
    if env.get("PYTHONPATH"):
        roots.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(roots)
    return env


def run_smoke_test(entry_point: Path | DeclaredScript, timeout_seconds: int = 30) -> SmokeTestResult:
    """Execute a single entry point with --help and capture results.

    Uses subprocess.run with shell=False to prevent shell injection.
    A ``tools/run_*.py`` path runs as ``python <path> --help``; a declared
    script's callable is called directly with ``sys.argv = [<name>, "--help"]``
    (module docstring, #4899).

    Args:
        entry_point: Path to the entry point script, or a declared script
        timeout_seconds: Maximum time to wait for the process

    Returns:
        SmokeTestResult with success/failure and error details
    """
    start_time = time.perf_counter()

    command = ["python", str(entry_point), "--help"]
    cwd = None
    env = None
    if isinstance(entry_point, DeclaredScript):
        module, _, attr = entry_point.target.partition(":")
        module, attr = module.strip(), attr.strip()
        if not module or not attr:
            return SmokeTestResult(
                success=False,
                entry_point=str(entry_point),
                error_type="ConfigurationError",
                error_message=(
                    f"declared script {entry_point.name!r} does not name a "
                    f"'module:attr' callable: {entry_point.target!r}"
                ),
                execution_time_ms=0,
            )
        command = ["python", "-c", _DECLARED_SCRIPT_RUNNER, entry_point.name, module, attr]
        cwd = str(entry_point.project_root)
        env = _declared_script_env(entry_point)

    try:
        # Run with shell=False for security
        result = subprocess.run(
            command,
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",   # #837: Windows CP1252 default crashes on UTF-8 output
            errors="replace",
            timeout=timeout_seconds,
            shell=False,
            check=False,
        )

        execution_time_ms = int((time.perf_counter() - start_time) * 1000)

        if result.returncode == 0:
            return SmokeTestResult(
                success=True,
                entry_point=str(entry_point),
                error_type=None,
                error_message=None,
                execution_time_ms=execution_time_ms,
            )
        error_type, _error_detail = parse_import_error(result.stderr)
        return SmokeTestResult(
            success=False,
            entry_point=str(entry_point),
            error_type=error_type or "UnknownError",
            error_message=result.stderr.strip() or result.stdout.strip(),
            execution_time_ms=execution_time_ms,
        )

    except subprocess.TimeoutExpired:
        execution_time_ms = int((time.perf_counter() - start_time) * 1000)
        return SmokeTestResult(
            success=False,
            entry_point=str(entry_point),
            error_type="TimeoutError",
            error_message=f"Process timed out after {timeout_seconds} seconds",
            execution_time_ms=execution_time_ms,
        )

    except Exception as e:
        msg = f"Smoke test infrastructure failure launching {entry_point}: {type(e).__name__}: {e}"
        _emit_error(msg)
        alert_operator(
            what="smoke test subprocess failed to launch",
            where="assemblyzero.nodes.smoke_test_node:run_smoke_test",
            cause=f"{type(e).__name__}: {e}",
            consequence="raising infrastructure error to stop smoke test node",
        )
        raise


def integration_smoke_test(state: SmokeTestState) -> dict:
    """LangGraph node: Run smoke tests on all entry points after green phase.

    Runs each ``tools/run_*.py`` as ``python <path> --help`` and each script
    ``pyproject.toml`` declares under ``[tool.poetry.scripts]`` or
    ``[project.scripts]`` by calling its ``module:attr`` callable with
    ``sys.argv = [<name>, "--help"]`` (``python -c``, project root and ``src/``
    on ``PYTHONPATH``; not ``poetry run``), as the module docstring says (#4899).
    Halts when neither kind of entry point exists.
    """
    project_root = state.get("project_root")
    if not project_root:
        msg = "project_root not set in state for integration_smoke_test"
        _emit_error(msg)
        alert_operator(
            what="smoke test node missing project_root",
            where="assemblyzero.nodes.smoke_test_node:integration_smoke_test",
            cause=msg,
            consequence="returning error_message to HALT workflow",
        )
        return {
            "smoke_test_passed": False,
            "error_message": msg,
            "smoke_test_results": [
                SmokeTestResult(
                    success=False,
                    entry_point="N/A",
                    error_type="ConfigurationError",
                    error_message="project_root not set in state",
                    execution_time_ms=0,
                )
            ],
        }

    try:
        entry_points = discover_entry_points(project_root)
    except FileNotFoundError as exc:
        msg = str(exc)
        alert_operator(
            what="smoke test tools/ directory missing",
            where="assemblyzero.nodes.smoke_test_node:integration_smoke_test",
            cause=msg,
            consequence="returning error_message to HALT workflow",
            repo=str(project_root),
        )
        return {
            "smoke_test_passed": False,
            "error_message": msg,
            "smoke_test_results": [],
        }

    if not entry_points:
        msg = (
            "No smoke-test entry points (tools/run_*.py or pyproject.toml "
            f"[tool.poetry.scripts] / [project.scripts]) discovered under {project_root}"
        )
        _emit_error(msg)
        alert_operator(
            what="no smoke-test entry points discovered",
            where="assemblyzero.nodes.smoke_test_node:integration_smoke_test",
            cause=msg,
            consequence="failing smoke test node and routing to HALT",
            repo=str(project_root),
        )
        return {
            "smoke_test_passed": False,
            "error_message": msg,
            "smoke_test_results": [],
        }

    results = [run_smoke_test(entry_point) for entry_point in entry_points]

    failing = [r for r in results if not r["success"]]
    if failing:
        names = ", ".join(r["entry_point"] for r in failing)
        msg = f"Smoke test failed for entry point(s): {names}"
        _emit_error(msg)
        alert_operator(
            what="integration smoke test failed",
            where="assemblyzero.nodes.smoke_test_node:integration_smoke_test",
            cause=msg,
            consequence="returning error_message to HALT workflow",
            repo=str(project_root),
        )
        return {
            "smoke_test_passed": False,
            "error_message": msg,
            "smoke_test_results": results,
        }

    return {
        "smoke_test_passed": True,
        "smoke_test_results": results,
    }


def should_run_smoke_test(state: SmokeTestState) -> bool:
    """Conditional edge: Determine if smoke test should run based on smoke_test_enabled flag.
    
    Args:
        state: Current workflow state
        
    Returns:
        True if smoke test should run, False to bypass
    """
    return state.get("smoke_test_enabled", True)