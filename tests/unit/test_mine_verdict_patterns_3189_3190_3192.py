"""The verdict-pattern miner's label, dry run and recommendation sections.

#3189: the ``uncategorized`` bucket's description was one member's text cut at
80 characters, the last member's winning; it is now a fixed label and each
member's text stays in the examples.

#3190: ``--dry-run`` was declared and documented but never read, so
``--dry-run --output r.md`` still wrote ``r.md``; it now stops the write, and
the docstring and ``--help`` say the same thing.

#3192: a pattern whose rule starts ``Not auto-fixable`` printed under both
"Candidates for new Ponder rules" and "Requires human judgment"; each pattern
with a rule now sits under exactly one heading.

The blocking-issue texts are neutral words no classifier matches. The CLI tests
run the tool as a real child process over verdict files in tmp_path.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import tools.mine_verdict_patterns as mvp

SCRIPT = Path(__file__).resolve().parents[2] / "tools" / "mine_verdict_patterns.py"

NEUTRAL_A = "- [ ] Zebra quokka marmot placeholder text"
NEUTRAL_B = "- [ ] Walrus okapi tapir sample wording"

ALREADY = "Already handled by Ponder"
CANDIDATES = "Candidates for new Ponder rules"
HUMAN = "Requires human judgment (not auto-fixable)"


def _verdict(pct: int, issue: str, verdict: str = "BLOCK") -> str:
    """A verdict with one blocking issue and a coverage figure."""
    return (
        "# LLD Review\n\n"
        "## Requirement Coverage Analysis (MANDATORY)\n\n"
        f"**Coverage Calculation:** some requirements covered = **{pct}%**\n\n"
        f"**Verdict:** **{verdict}**\n\n"
        "## Tier 1: BLOCKING Issues\n"
        f"{issue}\n"
    )


def _lineage(tmp_path: Path, figures: dict[str, tuple[int, str]]) -> Path:
    root = tmp_path / "lineage"
    for issue_id, (pct, issue) in figures.items():
        d = root / issue_id
        d.mkdir(parents=True)
        (d / "003-verdict.md").write_text(_verdict(pct, issue), encoding="utf-8")
    return root


def _run(*args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True, text=True, timeout=120, check=False, env=env,
    )


def _recommendations(report: str) -> dict[str, str]:
    """Each subsection under ``## Recommendations``, keyed by its heading."""
    tail = report.split("## Recommendations", 1)[1]
    sections: dict[str, str] = {}
    for chunk in tail.split("\n### ")[1:]:
        heading, _, body = chunk.partition("\n")
        sections[heading] = body
    return sections


# --- #3189 ---------------------------------------------------------------


def test_classify_issue_labels_unmatched_text_with_the_constant():
    """(a) Two different unmatched texts get the same fixed description,
    which holds neither text."""
    for text in (NEUTRAL_A, NEUTRAL_B):
        assert mvp.classify_issue(text) == [("uncategorized", mvp.UNCATEGORIZED_DESCRIPTION)]
    assert mvp.UNCATEGORIZED_DESCRIPTION == "Blocking issues no classifier matched"
    for text in (NEUTRAL_A, NEUTRAL_B):
        assert text.removeprefix("- [ ] ") not in mvp.UNCATEGORIZED_DESCRIPTION


def test_uncategorized_bucket_keeps_the_label_and_each_text_in_the_examples():
    """(b) Two BLOCK verdicts with different unmatched issues: one bucket of 2,
    described by the label, each text in the examples and none on the
    report's Description line."""
    verdicts = [
        mvp.VerdictInfo(
            path=Path(f"/x/{issue_id}/003-verdict.md"), issue_id=issue_id,
            verdict="BLOCK", blocking_issues=[text],
        )
        for issue_id, text in (("201-lld", NEUTRAL_A), ("202-lld", NEUTRAL_B))
    ]

    patterns = mvp.mine_patterns(verdicts)
    bucket = {p.category: p for p in patterns}["uncategorized"]

    assert bucket.occurrences == 2
    assert bucket.description == "Blocking issues no classifier matched"
    assert bucket.description == mvp.UNCATEGORIZED_DESCRIPTION
    assert bucket.example_verdicts == [f"201-lld: {NEUTRAL_A}", f"202-lld: {NEUTRAL_B}"]

    report = mvp.format_report(verdicts, patterns)
    description_lines = [line for line in report.split("\n") if line.startswith("**Description:**")]
    assert description_lines == ["**Description:** Blocking issues no classifier matched"]
    for text in (NEUTRAL_A, NEUTRAL_B):
        assert text.removeprefix("- [ ] ") not in description_lines[0]


# --- #3190 ---------------------------------------------------------------


def test_dry_run_with_output_prints_and_writes_no_file(tmp_path):
    """(c) ``--dry-run --output r.md`` exits 0, prints the report and a line
    saying it was not written, and leaves no ``r.md``."""
    lineage = _lineage(tmp_path, {"401-lld": (100, NEUTRAL_A)})
    out = tmp_path / "r.md"

    proc = _run("--lineage-dir", str(lineage), "--dry-run", "--output", str(out))

    assert proc.returncode == 0, f"exit {proc.returncode}\n{proc.stdout}\n{proc.stderr}"
    assert not out.exists()
    assert "# Verdict Pattern Mining Report" in proc.stdout
    assert f"Dry run: report not written to {out}" in proc.stdout


def test_output_without_dry_run_writes_the_report(tmp_path):
    """(d) Guard: without ``--dry-run``, ``--output r.md`` writes the report."""
    lineage = _lineage(tmp_path, {"401-lld": (100, NEUTRAL_A)})
    out = tmp_path / "r.md"

    proc = _run("--lineage-dir", str(lineage), "--output", str(out))

    assert proc.returncode == 0, f"exit {proc.returncode}\n{proc.stdout}\n{proc.stderr}"
    assert "# Verdict Pattern Mining Report" in out.read_text(encoding="utf-8")


def test_docstring_and_help_both_say_dry_run_writes_no_file():
    """(e) The module docstring's ``--dry-run`` line and the ``--help`` line
    agree that the flag writes no file."""
    doc_lines = [line for line in mvp.__doc__.split("\n") if line.strip().startswith("--dry-run")]
    assert len(doc_lines) == 1, doc_lines
    assert "write no file" in doc_lines[0]

    proc = _run("--help", env={**os.environ, "COLUMNS": "200"})

    assert proc.returncode == 0, f"exit {proc.returncode}\n{proc.stdout}\n{proc.stderr}"
    help_lines = [line for line in proc.stdout.split("\n") if line.strip().startswith("--dry-run")]
    assert len(help_lines) == 1, proc.stdout
    assert "write no file" in help_lines[0]


# --- #3192 ---------------------------------------------------------------


def test_each_pattern_with_a_rule_sits_under_exactly_one_heading():
    """(f) Already / candidate / not auto-fixable each land under their own
    heading only, and a pattern with no rule under none."""
    expected = {
        "section_heading_format": ALREADY,
        "invalid_paths": CANDIDATES,
        "vague_assertions": HUMAN,
        "uncategorized": None,
    }
    rules = {
        "section_heading_format": mvp._suggest_ponder_rule("section_heading_format"),
        "invalid_paths": mvp._suggest_ponder_rule("invalid_paths"),
        "vague_assertions": mvp._suggest_ponder_rule("vague_assertions"),
        "uncategorized": None,
    }
    patterns = [
        mvp.Pattern(category=c, description=f"{c} label", occurrences=3, suggested_rule=rule)
        for c, rule in rules.items()
    ]

    sections = _recommendations(mvp.format_report([], patterns))

    for category, heading in expected.items():
        holding = [h for h, body in sections.items() if f"- **{category}**" in body]
        assert holding == ([heading] if heading else []), f"{category} is under {holding}"


def test_low_coverage_prints_only_under_requires_human_judgment(tmp_path):
    """(g) End to end: two BLOCK verdicts at 60% and 80% make low_coverage,
    whose rule is not auto-fixable; it prints under that heading only."""
    lineage = _lineage(tmp_path, {"301-lld": (60, NEUTRAL_A), "302-lld": (80, NEUTRAL_B)})
    out = tmp_path / "report.md"

    proc = _run("--lineage-dir", str(lineage), "--output", str(out))

    assert proc.returncode == 0, f"exit {proc.returncode}\n{proc.stdout}\n{proc.stderr}"
    report = out.read_text(encoding="utf-8")
    line = "- **low_coverage** (2x):"
    sections = _recommendations(report)
    assert line in sections[HUMAN]
    assert line not in sections.get(CANDIDATES, "")
    assert report.split("## Recommendations", 1)[1].count(line) == 1
