"""N8 decides a CLI tool on path components, not on the letters ``cli`` (#3023).

``is_cli_tool`` gates the 907/908 c/p document pair. It used to answer True
for any path holding the letters ``cli`` (every ``*client*.py``) or the
string ``tools/`` (which ``mytools/`` also holds). A file is now a CLI entry
point when ``tools`` is one of its directory components; a file named
anything else is not one because of how it is spelled.
"""
from __future__ import annotations

import importlib
from pathlib import Path

import pytest

# The nodes package re-exports the node FUNCTION under the module's name.
doc = importlib.import_module("assemblyzero.workflows.testing.nodes.document")

# #3585: the runbook is written from the LLD's own sections and raises on an
# LLD that has none, so the test LLD carries them.
RUNBOOK_SECTIONS = (
    "\n\n## Prerequisites\n\n- Python 3.11\n\n"
    "## Procedure\n\n1. Run the tool.\n\n"
    "## Verification\n\n- The tool exits 0.\n"
)

# ADR 0236: the CLI document is written from the commands the LLD shows, so
# this LLD shows one; with it, a file judged a CLI tool gets the c/p pair.
LLD_WITH_COMMAND = (
    "# Tool\n\nImplement a client change.\n\n```bash\n"
    "poetry run python -m assemblyzero.core.gemini_client --help\n```\n"
    + RUNBOOK_SECTIONS
)

CLIENT_PATHS = [
    "assemblyzero/core/gemini_client.py",
    "assemblyzero/utils/github_metrics_client.py",
    "assemblyzero/utils/llm_client.py",
]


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


@pytest.mark.parametrize("path", CLIENT_PATHS)
def test_a_client_module_is_not_a_cli_tool(path):
    """(a) The repo's own client modules hold the letters ``cli``."""
    assert doc.is_cli_tool({"implementation_files": [path]}) is False


def test_all_three_client_modules_together_are_not_a_cli_tool():
    assert doc.is_cli_tool({"implementation_files": list(CLIENT_PATHS)}) is False


@pytest.mark.parametrize(
    "path",
    [
        "tools/new_tool.py",
        "src/tools/x.py",
        "tools\\run.py",
    ],
)
def test_a_file_under_a_tools_directory_is_a_cli_tool(path):
    """(b) ``tools`` as a directory component, at any depth, in either
    spelling of the separator."""
    assert doc.is_cli_tool({"implementation_files": [path]}) is True


def test_a_tools_file_among_other_files_is_a_cli_tool():
    files = ["assemblyzero/core/gemini_client.py", "tools/new_tool.py"]
    assert doc.is_cli_tool({"implementation_files": files}) is True


@pytest.mark.parametrize(
    "path",
    [
        "mytools/x.py",
        "src/feature_cli.py",
        "tools",
        "src/tools.py",
    ],
)
def test_a_path_that_only_spells_tools_or_cli_is_not_a_cli_tool(path):
    """(c) ``mytools`` is not ``tools``, a ``_cli`` suffix is not a
    declaration, and a file (not a directory) named ``tools`` is not a
    directory of tools."""
    assert doc.is_cli_tool({"implementation_files": [path]}) is False


def test_no_implementation_files_is_not_a_cli_tool():
    """(d) An empty list, and a state with no such key."""
    assert doc.is_cli_tool({"implementation_files": []}) is False
    assert doc.is_cli_tool({}) is False


def test_document_writes_no_cp_pair_for_a_client_module(tmp_path):
    """(e) End to end: a build that touches a client module, with the c/p
    docs not skipped, writes no c/p pair and nothing under docs/skills/."""
    state = _doc_state(
        tmp_path,
        implementation_files=["assemblyzero/core/gemini_client.py"],
    )
    assert "skip_cp_docs" not in state

    result = doc.document(state)

    assert result["doc_cp_paths"] == []
    skills = tmp_path / "docs" / "skills"
    written = sorted(p.name for p in skills.rglob("*")) if skills.exists() else []
    assert written == []


def test_document_still_writes_the_cp_pair_for_a_tools_file(tmp_path):
    """(e) Guard: the same build for a file under tools/ keeps its pair."""
    result = doc.document(_doc_state(tmp_path))

    assert len(result["doc_cp_paths"]) == 2
    for written in result["doc_cp_paths"]:
        path = Path(written)
        assert path.is_file()
        assert path.parent == tmp_path / "docs" / "skills"
