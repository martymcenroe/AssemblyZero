"""The retry prompt keeps every line of its base prompt (#3048).

`build_retry_prompt` split the base prompt on `## Output Format` with no
maxsplit and joined only the first two pieces. A completed file shown in full
that carries the heading is an earlier occurrence, and the prompt's own Output
Format section, the trailing one, was dropped from the retry.

The base prompts here come from the real `build_single_file_prompt`.
"""

from __future__ import annotations

from pathlib import Path

from assemblyzero.workflows.testing.nodes.implementation.prompts import (
    build_retry_prompt,
    build_single_file_prompt,
)

ERROR = "Python syntax error: invalid syntax (line 3)"
HEADING = "## Previous Attempt Failed"
GUIDE = ("docs/guide.md", "# Guide\n\n## Output Format\n\nThe tool prints JSON.\n")


def _base(tmp_path: Path, completed: list[tuple[str, str]]) -> str:
    return build_single_file_prompt(
        filepath="src/pkg/mod.py",
        file_spec={"change_type": "Add", "description": "the module"},
        lld_content="",
        completed_files=completed,
        repo_root=tmp_path,
    )


def test_completed_file_with_the_heading_keeps_the_format_instructions(tmp_path: Path) -> None:
    base = _base(tmp_path, [GUIDE])
    assert base.count("## Output Format") == 2

    retry = build_retry_prompt(base, ERROR, 2)

    own_section = base[base.rindex("## Output Format"):]
    assert "single fenced code block" in own_section
    assert retry.endswith(own_section)
    assert retry.count("## Output Format") == 2


def test_error_section_sits_before_the_prompts_own_output_format(tmp_path: Path) -> None:
    base = _base(tmp_path, [GUIDE])

    retry = build_retry_prompt(base, ERROR, 2)

    error_at = retry.index(HEADING)
    assert retry.index("The tool prints JSON.") < error_at
    assert error_at < retry.rindex("## Output Format")
    assert ERROR in retry


def test_no_base_text_is_lost(tmp_path: Path) -> None:
    base = _base(tmp_path, [GUIDE])

    retry = build_retry_prompt(base, ERROR, 2)

    cut = base.rindex("## Output Format")
    assert retry.startswith(base[:cut])
    assert retry.endswith(base[cut:])


def test_single_heading_prompt_keeps_its_shape(tmp_path: Path) -> None:
    base = _base(tmp_path, [("src/pkg/other.py", "X = 1\n")])
    assert base.count("## Output Format") == 1

    retry = build_retry_prompt(base, ERROR, 1)

    cut = base.index("## Output Format")
    assert retry.startswith(base[:cut])
    assert retry.endswith(base[cut:])
    assert retry.index(HEADING) < retry.index("## Output Format")


def test_prompt_without_the_heading_gets_the_error_appended() -> None:
    base = "Write the file.\n"

    retry = build_retry_prompt(base, ERROR, 1)

    assert retry.startswith(base)
    assert retry.index(HEADING) >= len(base)
    assert ERROR in retry
