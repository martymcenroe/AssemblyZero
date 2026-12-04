"""low_coverage is counted from each verdict's parsed coverage figure (#3193).

The tool parsed every verdict's coverage percentage and printed how many were
below 95%, yet decided `low_coverage` only from the prose of blocking issues,
so 25 verdicts below 95% gave the category zero occurrences. The CLI tests run
the tool as a real child process over verdict files in tmp_path.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from tools.mine_verdict_patterns import VerdictInfo, mine_patterns

SCRIPT = Path(__file__).resolve().parents[2] / "tools" / "mine_verdict_patterns.py"


def _verdict(pct: int, verdict: str = "BLOCK") -> str:
    """A verdict whose blocking issue says nothing about coverage."""
    return (
        "# LLD Review\n\n"
        "## Requirement Coverage Analysis (MANDATORY)\n\n"
        f"**Coverage Calculation:** some requirements covered = **{pct}%**\n\n"
        f"**Verdict:** **{verdict}**\n\n"
        "## Tier 1: BLOCKING Issues\n"
        "- [ ] Section 3 lists requirements as bullets, not a numbered list\n"
    )


def _lineage(tmp_path: Path, figures: dict[str, int]) -> Path:
    root = tmp_path / "lineage"
    for issue_id, pct in figures.items():
        d = root / issue_id
        d.mkdir(parents=True)
        (d / "003-verdict.md").write_text(_verdict(pct), encoding="utf-8")
    return root


def _mine(tmp_path: Path, lineage: Path, *extra: str) -> str:
    out = tmp_path / "report.md"
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--lineage-dir", str(lineage), "--output", str(out), *extra],
        capture_output=True, text=True, timeout=120, check=False,
    )
    assert proc.returncode == 0, f"exit {proc.returncode}\n{proc.stdout}\n{proc.stderr}"
    return out.read_text(encoding="utf-8")


def test_verdicts_below_the_threshold_form_the_low_coverage_pattern(tmp_path):
    """Requirement 1: a verdict whose coverage figure is below the threshold
    counts as low_coverage, whatever its blocking issues say."""
    lineage = _lineage(tmp_path, {"101-lld": 18, "102-lld": 80, "103-lld": 100})

    report = _mine(tmp_path, lineage)

    assert "- Below 95%: 2" in report
    assert "### low_coverage (2 occurrences)" in report
    assert "101-lld: coverage 18.0% below 95%" in report


def test_the_threshold_is_an_argument_both_counts_share(tmp_path):
    """Requirement 2: one threshold, given once, used by the pattern and by
    the distribution block alike."""
    lineage = _lineage(tmp_path, {"101-lld": 18, "102-lld": 80, "103-lld": 100})

    report = _mine(tmp_path, lineage, "--coverage-threshold", "50")

    assert "- Below 50%: 1" in report
    assert "low_coverage" not in report  # one verdict is below the default min of 2


def test_a_verdict_counts_once_when_prose_and_figure_agree():
    verdicts = [
        VerdictInfo(
            path=Path(f"/x/{i}/003-verdict.md"), issue_id=str(i), verdict="BLOCK",
            blocking_issues=["- [ ] Coverage below 95% threshold (60%)"],
            coverage_pct=60.0,
        )
        for i in (1, 2)
    ]

    patterns = {p.category: p for p in mine_patterns(verdicts)}

    assert patterns["low_coverage"].occurrences == 2
