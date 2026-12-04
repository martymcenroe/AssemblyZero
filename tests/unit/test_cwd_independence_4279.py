"""Regression tests for working-directory independence of unit tests (#4279).

Every unit test that reads a file in the repository must locate it relative to
its own file or the checkout root, never the process working directory, and the
unit tier must produce the same result started from an empty external directory
as from the checkout root.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

#: The 13 files named in #4279 plus the additional cwd-sensitive unit test
#: files surfaced by T2 (running the full unit tier from an empty outside dir).
CWD_INDEPENDENT_FILES: tuple[str, ...] = (
    "tests/unit/test_audit_tracked_log_writers.py",
    "tests/unit/test_implement_code_routing.py",
    "tests/unit/test_inventory_node.py",
    "tests/unit/test_issue_248.py",
    "tests/unit/test_load_lld.py",
    "tests/unit/test_orchestrator_artifacts.py",
    "tests/unit/test_orchestrator_repo_targeting.py",
    "tests/unit/test_path_constants_absolute.py",
    "tests/unit/test_requirements_audit.py",
    "tests/unit/test_review_structured_output.py",
    "tests/unit/test_spelunking/test_extractors.py",
    "tests/unit/test_spelunking/test_verifiers.py",
    "tests/unit/test_wave1_token_savings.py",
    "tests/unit/test_review_spec_structured_output.py",
    "tests/unit/test_lld_parsing_chain.py",
    "tests/unit/test_cascade_hook_integration.py",
    "tests/unit/test_generate_spec_loud_failure.py",
    "tests/unit/test_speedrun_archive.py",
)


def test_t1_unit_files_pass_without_cwd_skips_from_empty_external_dir(
    tmp_path: Path,
) -> None:
    """Running all 13 named #4279 files + T2-fixed files from an empty outside
    directory exits 0 with zero skips."""
    empty_dir = tmp_path / "empty_outside_cwd"
    empty_dir.mkdir()

    env = {
        **os.environ,
        "ASSEMBLYZERO_TELEMETRY": "0",
        "PYTHONUNBUFFERED": "1",
    }
    env.pop("PYTEST_CURRENT_TEST", None)

    targets = [str(REPO_ROOT / rel) for rel in CWD_INDEPENDENT_FILES]
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-rs", *targets],
        cwd=str(empty_dir),
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert proc.returncode == 0, (
        f"Unit tests failed from empty external cwd ({empty_dir}):\n"
        f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    assert "SKIPPED" not in proc.stdout, (
        f"Unexpected cwd-dependent skip(s) from empty external cwd:\n{proc.stdout}"
    )
