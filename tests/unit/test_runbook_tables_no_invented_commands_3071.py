"""N8's runbook tables invent no command, check or result (#3071).

The Prerequisites table gave `` `verify` `` as every prerequisite's check, and
the Verification table gave `` `verify` `` as every check's command and
``Pass`` as its expected result: a placeholder written as data, in a document
headed "Operational Procedure". The Verification table also cut every check
at 30 characters and added ``...`` whether or not anything was cut.

The cells the LLD cannot fill are now empty, under one italic line per table
saying so, and a check is cut at 60 characters with ``...`` only when it was
cut. The Procedure section's titles are unchanged. Requirements 4 and 5 of
the issue (no placeholder fallbacks; no runbook from an LLD without steps or
checks) were met by #3585 and are pinned in test_runbook_template_loud_failure.py.

Real files in pytest's ``tmp_path``; no mock, no model.
"""
from __future__ import annotations

from pathlib import Path

from assemblyzero.workflows.testing.templates.runbook import generate_runbook

PREREQUISITES_NOTE = (
    "*The LLD gives no check for these prerequisites; fill in each Check cell.*"
)
VERIFICATION_NOTE = (
    "*The LLD gives no command or expected result for these checks; "
    "fill in each Command and Expected cell.*"
)

STEP_51 = "Load the configuration and read back every value it"
SHORT_CHECK = "check gauges"
SIXTY = "The status file says success and the log names the run today"
SIXTY_ONE = "The status file says success and the log names the run, today"

# Sections as in test_runbook_template_loud_failure.py, with checks of the
# three lengths that matter.
PREREQUISITES = "## Prerequisites\n\n- Python 3.11+\n- Poetry installed\n\n"
PROCEDURE = f"## Procedure\n\n1. {STEP_51}\n2. Execute workflow\n\n"
VERIFICATION = f"## Verification\n\n- {SHORT_CHECK}\n- {SIXTY}\n- {SIXTY_ONE}\n\n"
LLD = "# Workflow Feature\n\n" + PREREQUISITES + PROCEDURE + VERIFICATION


def _content(tmp_path: Path) -> str:
    path = generate_runbook(
        feature_name="Workflow Feature", lld_content=LLD, issue_number=42,
        repo_root=tmp_path, implementation_files=["tools/run_workflow.py"],
    )
    return path.read_text(encoding="utf-8")


def _line_before_table(lines: list[str], header: str) -> tuple[str, str]:
    """The two lines above a table's header: the note, then a blank line."""
    index = lines.index(header)
    return lines[index - 2], lines[index - 1]


def test_3071_no_invented_command_or_result_is_written(tmp_path):
    """(a) Requirements 1 and 2."""
    content = _content(tmp_path)

    assert "`verify`" not in content
    assert "| Pass |" not in content


def test_3071_a_prerequisite_row_leaves_its_check_empty_under_a_note(tmp_path):
    """(b) Requirement 2."""
    lines = _content(tmp_path).splitlines()

    assert "| Python 3.11+ |  |" in lines
    assert "| Poetry installed |  |" in lines
    assert _line_before_table(lines, "| Requirement | Check |") == (PREREQUISITES_NOTE, "")


def test_3071_a_short_check_is_written_whole_with_no_marker(tmp_path):
    """(c) Requirement 3: a twelve-character check was not cut."""
    content = _content(tmp_path)

    assert f"| {SHORT_CHECK} |  |  |" in content.splitlines()
    assert f"{SHORT_CHECK}..." not in content


def test_3071_a_check_is_cut_at_sixty_only_when_longer(tmp_path):
    """(d) Requirement 3: 61 characters are cut to 60 plus the marker; 60 are
    written whole."""
    assert len(SIXTY) == 60
    assert len(SIXTY_ONE) == 61
    lines = _content(tmp_path).splitlines()

    assert f"| {SIXTY_ONE[:60]}... |  |  |" in lines
    assert f"| {SIXTY} |  |  |" in lines
    assert f"{SIXTY}..." not in "\n".join(lines)


def test_3071_the_verification_table_has_one_note_above_it(tmp_path):
    """(e) Requirement 1."""
    content = _content(tmp_path)
    lines = content.splitlines()

    assert content.count(VERIFICATION_NOTE) == 1
    assert _line_before_table(lines, "| Check | Command | Expected |") == (VERIFICATION_NOTE, "")


def test_3071_the_procedure_titles_are_unchanged(tmp_path):
    """(f) The Procedure section's conditional cut at 50 is the model, kept."""
    assert len(STEP_51) == 51
    content = _content(tmp_path)

    assert f"### Step 1: {STEP_51[:50]}...\n" in content
    assert "### Step 2: Execute workflow\n" in content
