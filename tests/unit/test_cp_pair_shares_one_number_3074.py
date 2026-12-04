"""A c/p document pair takes one number, and each half links to the other (#3074).

``generate_cli_doc`` and ``generate_prompt_doc`` each read ``docs/skills/``
for the next number. N8 called them back to back, so by the second call the
c file was on disk and the p document took the next number: ``907c-`` and
``908p-``. The c document then linked to ``907p-`` and the p document to
``908c-``, both absent. N8 now takes the pair's number once, before either
file exists, and passes it to both generators as the required keyword
``doc_num``; neither generator reads the directory for a number.

Real files in pytest's ``tmp_path``; ``document`` runs with no stand-in.
"""
from __future__ import annotations

import importlib
from pathlib import Path

import pytest

from assemblyzero.workflows.testing.templates.cp_docs import (
    generate_cli_doc,
    generate_prompt_doc,
)

# The nodes package re-exports the node FUNCTION under the module's name.
doc = importlib.import_module("assemblyzero.workflows.testing.nodes.document")

# Copied from test_n8_cli_detection_3023.py: the runbook needs its three
# sections (#3585) and the CLI document needs a command (ADR 0236).
RUNBOOK_SECTIONS = (
    "\n\n## Prerequisites\n\n- Python 3.11\n\n"
    "## Procedure\n\n1. Run the tool.\n\n"
    "## Verification\n\n- The tool exits 0.\n"
)

LLD_WITH_COMMAND = (
    "# Tool\n\nImplement a client change.\n\n```bash\n"
    "poetry run python -m assemblyzero.core.gemini_client --help\n```\n"
    + RUNBOOK_SECTIONS
)


def _doc_state(tmp_path: Path, **overrides) -> dict:
    audit_dir = tmp_path / "docs" / "lineage" / "active" / "42-testing"
    audit_dir.mkdir(parents=True, exist_ok=True)
    state = {
        "issue_number": 42,
        "repo_root": str(tmp_path),
        "lld_content": LLD_WITH_COMMAND,
        "audit_dir": str(audit_dir),
        "implementation_files": ["tools/new_tool.py"],
        "test_files": [],
        "iteration_count": 1,
        "coverage_achieved": 95.0,
        "coverage_target": 90,
        "doc_scope": "minimal",
    }
    state.update(overrides)
    return state


def _pair(tmp_path: Path) -> tuple[Path, Path]:
    """Run N8 and return the c and p paths it reports, in that order."""
    result = doc.document(_doc_state(tmp_path))
    assert len(result["doc_cp_paths"]) == 2
    cli_path, prompt_path = (Path(p) for p in result["doc_cp_paths"])
    assert "c-" in cli_path.name and cli_path.name.endswith("-cli.md")
    assert "p-" in prompt_path.name and prompt_path.name.endswith("-prompt.md")
    return cli_path, prompt_path


def test_3074_the_pair_shares_one_number(tmp_path):
    """(a) Requirement 1."""
    cli_path, prompt_path = _pair(tmp_path)

    assert cli_path.name.startswith("907c-")
    assert prompt_path.name.startswith("907p-")


def test_3074_each_half_links_to_the_file_written(tmp_path):
    """(b) Requirement 3: the c document's See Also names the p file, and the
    p document's two CLI links name the c file."""
    cli_path, prompt_path = _pair(tmp_path)
    skills = tmp_path / "docs" / "skills"

    assert cli_path.parent == skills and cli_path.is_file()
    assert prompt_path.parent == skills and prompt_path.is_file()
    assert cli_path.read_text(encoding="utf-8").count(f"({prompt_path.name})") == 1
    assert prompt_path.read_text(encoding="utf-8").count(f"({cli_path.name})") == 2


def test_3074_a_pair_after_an_existing_pair_takes_the_next_number_once(tmp_path):
    """(c) The sequence advances by one per pair."""
    skills = tmp_path / "docs" / "skills"
    skills.mkdir(parents=True)
    (skills / "907c-old-cli.md").write_text("# old\n", encoding="utf-8")
    (skills / "907p-old-prompt.md").write_text("# old\n", encoding="utf-8")

    cli_path, prompt_path = _pair(tmp_path)

    assert cli_path.name.startswith("908c-")
    assert prompt_path.name.startswith("908p-")


LLD = (
    "# CLI Tool\n\n```bash\n"
    "poetry run python tools/run_tool.py --help\n"
    "```\n"
)


def test_3074_the_generators_use_the_number_they_are_given(tmp_path):
    """(d) Requirement 2: neither generator reads the directory for a number."""
    skills = tmp_path / "docs" / "skills"
    skills.mkdir(parents=True)
    (skills / "950c-x-cli.md").write_text("# x\n", encoding="utf-8")

    cli_path = generate_cli_doc(
        tool_name="Test Tool", lld_content=LLD, issue_number=42,
        repo_root=tmp_path, doc_num=912,
    )
    prompt_path = generate_prompt_doc(
        tool_name="Test Tool", lld_content=LLD, issue_number=42,
        repo_root=tmp_path, doc_num=912,
    )

    assert cli_path == skills / "912c-test-tool-cli.md"
    assert prompt_path == skills / "912p-test-tool-prompt.md"
    assert cli_path.is_file() and prompt_path.is_file()


@pytest.mark.parametrize("generator", [generate_cli_doc, generate_prompt_doc])
def test_3074_doc_num_is_required(tmp_path, generator):
    """(e) Requirement 2: a caller cannot leave the number to the generator."""
    with pytest.raises(TypeError, match="doc_num"):
        generator(
            tool_name="Test Tool", lld_content=LLD, issue_number=42,
            repo_root=tmp_path,
        )

    assert not (tmp_path / "docs" / "skills").exists()
