"""Tests for #4758 (--timeout <seconds>, 0 disables) and #4759 (preserve pytest output tail on timeout)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

from tools.test_gate.parser import (
    DEFAULT_PYTEST_TIMEOUT,
    TIMEOUT_TAIL_LINES,
    extract_last_started_test,
    tail_lines,
)

REPO = Path(__file__).resolve().parents[3]
GATE = REPO / "tools" / "test-gate.py"


def _load_gate_main():
    spec = importlib.util.spec_from_file_location("test_gate_timeout_main", GATE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.main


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


def test_4758_t1_timeout_1_kills_and_timeout_0_passes(tmp_path: Path, capsys, operator_alerts) -> None:
    """#4758 T1 (R1): --timeout 1 kills a 3s sleeping test with non-zero exit; --timeout 0 passes."""
    test_file = _write_sleeping_test(tmp_path, sleep_seconds=3)
    gate_main = _load_gate_main()

    rc_timed_out = gate_main([str(test_file), "--timeout", "1"])
    captured = capsys.readouterr()
    assert rc_timed_out != 0
    assert "pytest timed out after 1 seconds" in captured.err
    assert operator_alerts

    rc_no_limit = gate_main([str(test_file), "--timeout", "0"])
    captured_ok = capsys.readouterr()
    assert rc_no_limit == 0, captured_ok.out + captured_ok.err
    assert "2 passed" in captured_ok.out


def test_4759_t1_timeout_preserves_collection_line_and_names_sleeping_test(
    tmp_path: Path, capsys, operator_alerts
) -> None:
    """#4759 T1 (R1) + #4834: timed-out run prints pytest output before kill even under load."""
    test_file = _write_sleeping_test(tmp_path, sleep_seconds=10)
    gate_main = _load_gate_main()

    rc = gate_main([str(test_file), "--timeout", "3"])
    captured = capsys.readouterr()
    assert rc != 0
    combined = captured.out + "\n" + captured.err
    assert "collected 2 items" in captured.out, combined
    assert "test_sleeper.py::test_slow_sleeper" in captured.out, combined
    assert "Last test started:" in captured.err, combined
    assert "test_sleeper.py::test_slow_sleeper" in captured.err, combined
    assert "pytest timed out after 3 seconds" in captured.err
    assert operator_alerts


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
