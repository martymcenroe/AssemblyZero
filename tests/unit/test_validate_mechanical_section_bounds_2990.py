"""Issue #2990: an LLD section ends at the next real heading of its depth or shallower.

Every section reader in validate_mechanical.py, and the Ponder rule that
rewrites Section 2.1, found the section's end with an unanchored lookahead:
a ``###`` anywhere (a table cell, prose, a comment in a code block) cut the
section short, and a ``##`` did not end a ``###`` section, so it ran on into
later sections. Section 12 and 11 ended at their own first subsection.
"""
from __future__ import annotations

from assemblyzero.workflows.requirements.nodes.ponder_rules import (
    fix_directory_ordering,
)
from assemblyzero.workflows.requirements.nodes.validate_mechanical import (
    extract_files_from_section,
    extract_function_names,
    extract_mitigations_from_risks,
    parse_files_changed_table,
)

LLD_CTX = {"workflow_type": "lld"}


def _paths(lld: str) -> list[str]:
    files, errors = parse_files_changed_table(lld)
    assert errors == []
    return [f["path"] for f in files]


def test_files_changed_stops_at_the_next_h2_section():
    lld = (
        "## 2. Proposed Changes\n\n"
        "### 2.1 Files Changed\n\n"
        "| File | Change Type | Description |\n"
        "|------|-------------|-------------|\n"
        "| `src/app/main.py` | Modify | the change |\n\n"
        "## 3. Risks\n\n"
        "| Item | Action | Note |\n"
        "|------|--------|------|\n"
        "| docs/not-a-change.md | Update | a later table, not Section 2.1 |\n"
    )
    assert _paths(lld) == ["src/app/main.py"]


def test_a_hash_run_inside_a_table_cell_does_not_cut_files_changed():
    lld = (
        "### 2.1 Files Changed\n\n"
        "| File | Change Type | Description |\n"
        "|------|-------------|-------------|\n"
        "| `docs/guide.md` | Add | explains ### subheadings |\n"
        "| `src/app/main.py` | Modify | the change |\n\n"
        "### 2.2 Dependencies\n"
    )
    assert _paths(lld) == ["docs/guide.md", "src/app/main.py"]


def test_function_names_stay_inside_section_2_4():
    lld = (
        "### 2.4 Function Signatures\n\n"
        "```python\n"
        "# helpers; see ### below in the prose\n"
        "def first_helper(x): ...\n"
        "def second_helper(y): ...\n"
        "```\n\n"
        "## 3. Later Section\n\n"
        "```python\n"
        "def stray_function(z): ...\n"
        "```\n"
    )
    assert extract_function_names(lld) == ["first_helper", "second_helper"]


def test_a_fenced_heading_line_does_not_end_section_2_4():
    lld = (
        "### 2.4 Function Signatures\n\n"
        "```markdown\n"
        "## Example heading inside a fence\n"
        "```\n\n"
        "```python\n"
        "def after_the_fence(x): ...\n"
        "```\n\n"
        "### 2.5 Logic Flow\n"
    )
    assert extract_function_names(lld) == ["after_the_fence"]


def test_definition_of_done_keeps_files_listed_under_its_subsections():
    lld = (
        "## 12. Definition of Done\n\n"
        "### Code\n\n"
        "- `src/app/main.py` updated\n\n"
        "### Tests\n\n"
        "- `tests/unit/test_main.py` passes\n\n"
        "## 13. Appendix\n\n"
        "- `docs/appendix/notes.md` is not part of Done\n"
    )
    assert extract_files_from_section(lld, "## 12") == {
        "src/app/main.py",
        "tests/unit/test_main.py",
    }


def test_risk_mitigations_survive_a_subsection():
    lld = (
        "## 11. Risks & Mitigations\n\n"
        "### Delivery risks\n\n"
        "| Risk | Impact | Likelihood | Mitigation |\n"
        "|------|--------|------------|------------|\n"
        "| Slow build | Medium | Low | cache the wheel in `build_cache()` |\n\n"
        "## 12. Definition of Done\n"
    )
    assert extract_mitigations_from_risks(lld) == ["cache the wheel in `build_cache()`"]


def test_directory_ordering_reads_the_whole_section_2_1_table():
    draft = (
        "### 2.1 Files Changed\n\n"
        "| File | Change Type | Description |\n"
        "|------|-------------|-------------|\n"
        "| `src/pkg/a.py` | Add | uses ### markers |\n"
        "| `src/pkg/` | Add (Directory) | new package |\n\n"
        "### 2.2 Dependencies\n"
    )
    fixed, fixes = fix_directory_ordering(draft, LLD_CTX)
    assert len(fixes) == 1
    assert fixed.index("`src/pkg/` |") < fixed.index("`src/pkg/a.py` |")


def test_directory_ordering_never_rewrites_a_table_outside_section_2_1():
    draft = (
        "### 2.1 Files Changed\n\n"
        "No files change in this design.\n\n"
        "## 3. Rollout\n\n"
        "| Item | Kind | Note |\n"
        "|------|------|------|\n"
        "| step-one.md | File | first |\n"
        "| stage/ | Directory | second |\n"
    )
    fixed, fixes = fix_directory_ordering(draft, LLD_CTX)
    assert fixes == []
    assert fixed == draft
