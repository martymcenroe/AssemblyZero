"""Smoke test node for LangGraph TDD workflow.

This module provides smoke testing functionality that runs after the GREEN phase
to catch integration breaks that unit tests with mocks might miss.

Ref: Issue #172, LLD: docs/LLDs/active/172-smoke-test-node.md
"""

import logging
import re
import subprocess
import sys
import time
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


def discover_entry_points(project_root: Path) -> list[Path]:
    """Find all tools/run_*.py entry points in the project.

    Excludes __pycache__ and hidden directories (.*) from discovery.
    Raises FileNotFoundError when the tools/ directory does not exist.
    """
    tools_dir = project_root / "tools"
    if not tools_dir.exists() or not tools_dir.is_dir():
        msg = f"tools/ directory missing under project_root: {tools_dir}"
        _emit_error(msg)
        raise FileNotFoundError(msg)

    entry_points = []
    for path in tools_dir.rglob("run_*.py"):
        # Exclude __pycache__ and hidden directories
        if "__pycache__" in path.parts:
            continue
        if any(part.startswith(".") for part in path.parts):
            continue
        entry_points.append(path)

    return sorted(entry_points)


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


def run_smoke_test(entry_point: Path, timeout_seconds: int = 30) -> SmokeTestResult:
    """Execute a single entry point with --help and capture results.
    
    Uses subprocess.run with shell=False to prevent shell injection.
    
    Args:
        entry_point: Path to the entry point script
        timeout_seconds: Maximum time to wait for the process
        
    Returns:
        SmokeTestResult with success/failure and error details
    """
    start_time = time.perf_counter()
    
    try:
        # Run with shell=False for security
        result = subprocess.run(
            ["python", str(entry_point), "--help"],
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
    """LangGraph node: Run smoke tests on all entry points after green phase."""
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
        msg = f"No smoke-test entry points (tools/run_*.py) discovered under {project_root}"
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