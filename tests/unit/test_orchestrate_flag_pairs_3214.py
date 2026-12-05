"""orchestrate.py refuses each contradictory flag pair (#3214).

`tools/orchestrate.py` declares three pairs of opposing flags: `--skip-lld`
with `--no-skip-lld`, `--skip-spec` with `--no-skip-spec`, and `--gate-pr`
with `--no-gate-pr`. Each pair is a mutually exclusive group, so passing both
members is refused by argparse (exit 2) before the alert-channel check or any
stage, and `--gate-pr --no-gate-pr` can no longer resolve silently to no
human gate.

Each test runs the orchestrator as its own process with nothing patched, in a
home with no alert channel, so no run gets past the alert-channel check: a
contradictory pair fails at parse, and a single flag stops at the check.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _run(tmp_path: Path, *flags: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in ("AZ_OPERATOR_EMAIL_FROM",)}
    env["HOME"] = str(tmp_path)
    env["USERPROFILE"] = str(tmp_path)
    return subprocess.run(
        [sys.executable, str(ROOT / "tools" / "orchestrate.py"),
         "--issue", "2", "--repo", str(tmp_path), "--mock", *flags],
        cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=120, check=False,
    )


@pytest.mark.parametrize(
    "flags",
    [
        ("--skip-lld", "--no-skip-lld"),
        ("--skip-spec", "--no-skip-spec"),
        ("--gate-pr", "--no-gate-pr"),
    ],
    ids=["lld", "spec", "gate-pr"],
)
def test_both_flags_of_a_pair_are_refused_at_parse(tmp_path, flags):
    proc = _run(tmp_path, *flags)

    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "not allowed with argument" in proc.stderr
    assert "ERROR [preflight]" not in proc.stderr
    assert not (tmp_path / ".assemblyzero" / "alerts.jsonl").exists()


def test_gate_pair_in_the_other_order_is_refused(tmp_path):
    proc = _run(tmp_path, "--no-gate-pr", "--gate-pr")

    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "not allowed with argument" in proc.stderr


@pytest.mark.parametrize(
    "flag",
    ["--skip-lld", "--no-skip-spec", "--no-gate-pr"],
    ids=["skip-lld", "no-skip-spec", "no-gate-pr"],
)
def test_one_flag_alone_still_parses_and_reaches_the_alert_check(tmp_path, flag):
    proc = _run(tmp_path, flag)

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "ERROR [preflight] tools/orchestrate.py" in proc.stderr
