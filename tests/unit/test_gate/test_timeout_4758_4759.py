"""Tests for #4758 (--timeout <seconds>, 0 disables) and #4759 (preserve pytest output tail on timeout)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from tools.test_gate.parser import (
    DEFAULT_PYTEST_TIMEOUT,
    TIMEOUT_TAIL_LINES,
    extract_last_started_test,
    tail_lines,
)

REPO = Path(__file__).resolve().parents[3]
GATE = REPO / "tools" / "test-gate.py"


def _write_sleeping_test(tmp_path: Path, sleep_seconds: int = 3) -> Path:
    # Anchor rootdir to tmp_path so pytest does not walk upward to the home directory (#4834).
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    test_file = tmp_path / "test_sleeper.py"
    test_file.write_text(
        "import time\n\n"
        "def test_fast_pass():\n"
        "    assert True\n\n"
        "def test_slow_sleeper():\n"
        f"    time.sleep({sleep_seconds})\n"
        "    assert True\n",
        encoding="utf-8",
    )
    return test_file


def test_4758_t1_timeout_1_kills_and_timeout_0_passes(tmp_path: Path) -> None:
    """#4758 T1 (R1): --timeout 1 kills a 3s sleeping test with non-zero exit; --timeout 0 passes."""
    test_file = _write_sleeping_test(tmp_path, sleep_seconds=3)

    timed_out = subprocess.run(
        [sys.executable, str(GATE), str(test_file), "--timeout", "1"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert timed_out.returncode != 0
    assert "pytest timed out after 1 seconds" in timed_out.stderr

    no_limit = subprocess.run(
        [sys.executable, str(GATE), str(test_file), "--timeout", "0"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert no_limit.returncode == 0, no_limit.stdout + no_limit.stderr
    assert "2 passed" in no_limit.stdout


def test_4759_t1_timeout_preserves_collection_line_and_names_sleeping_test(tmp_path: Path) -> None:
    """#4759 T1 (R1) + #4834: timed-out run prints pytest output before kill even under load."""
    test_file = _write_sleeping_test(tmp_path, sleep_seconds=10)

    proc = subprocess.run(
        [sys.executable, str(GATE), str(test_file), "--timeout", "3"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode != 0
    combined = proc.stdout + "\n" + proc.stderr
    assert "collected 2 items" in proc.stdout, combined
    assert "test_sleeper.py::test_slow_sleeper" in proc.stdout, combined
    assert "Last test started:" in proc.stderr, combined
    assert "test_sleeper.py::test_slow_sleeper" in proc.stderr, combined
    assert "pytest timed out after 3 seconds" in proc.stderr


def test_4759_tail_keeps_at_least_50_lines() -> None:
    """#4759 R1: tail_lines keeps at least 50 lines (TIMEOUT_TAIL_LINES >= 50)."""
    assert TIMEOUT_TAIL_LINES >= 50
    assert DEFAULT_PYTEST_TIMEOUT == 1800
    many = "\n".join(f"line-{i}" for i in range(1, 121)) + "\n"
    kept = tail_lines(many).splitlines()
    assert len(kept) == TIMEOUT_TAIL_LINES
    assert kept[0] == f"line-{120 - TIMEOUT_TAIL_LINES + 1}"
    assert kept[-1] == "line-120"
    assert (
        extract_last_started_test("tests/unit/test_x.py::test_a PASSED\ntests/unit/test_x.py::test_b ")
        == "tests/unit/test_x.py::test_b"
    )
