"""The batch prompt names each file's own fence and content kind (#3046).

`build_batch_file_prompt` looked up each file's language tag and descriptor,
assigned them, never read them, and showed one ``python`` fence in its output
example for every file in the batch. Batching takes the small files, which is
where a plan's ``.toml``, ``.json``, ``.md`` and ``.yml`` files live.

The parser (`parse_batch_response` -> `extract_code_block`) prefers a block
whose tag matches the file and falls back to the first non-empty block, so a
wrong tag was extracted anyway; the defect was the instruction the model read.
The round-trip tests here drive the real parser on hand-built responses.
"""

from __future__ import annotations

from assemblyzero.workflows.testing.nodes.implementation.parsers import (
    parse_batch_response,
)
from assemblyzero.workflows.testing.nodes.implementation.prompts import (
    build_batch_file_prompt,
)

FENCE = "```"


def _spec(path: str) -> dict:
    return {"path": path, "change_type": "Add", "description": f"the {path} file"}


def _sections(prompt: str, paths: list[str]) -> dict[str, str]:
    """Each file's block: from its marker to the next marker or the
    trailing ``## Output Format``. Asserts the markers appear in order."""
    starts = [prompt.index(f"=== FILE: {p} ===") for p in paths]
    assert starts == sorted(starts)
    ends = starts[1:] + [prompt.index("## Output Format")]
    return {p: prompt[s:e] for p, s, e in zip(paths, starts, ends)}


def _fence_tags(text: str) -> list[str]:
    """The language tag after each triple backtick in ``text`` (``""`` for
    a bare fence)."""
    tags = []
    pos = text.find(FENCE)
    while pos != -1:
        rest = text[pos + len(FENCE):]
        tag = ""
        for ch in rest:
            if not (ch.isalnum() or ch == "_"):
                break
            tag += ch
        tags.append(tag)
        pos = text.find(FENCE, pos + len(FENCE))
    return tags


class TestEachFileNamesItsOwnFence:
    def test_toml_json_python_each_under_its_own_marker(self):
        paths = ["pyproject.toml", "data.json", "x.py"]
        prompt = build_batch_file_prompt([_spec(p) for p in paths])
        sections = _sections(prompt, paths)

        expected = {
            "pyproject.toml": ("toml", "TOML configuration"),
            "data.json": ("json", "JSON data"),
            "x.py": ("python", "Python code"),
        }
        for path, (tag, descriptor) in expected.items():
            assert _fence_tags(sections[path]) == [tag], path
            assert descriptor in sections[path], path
            others = [d for p, (_, d) in expected.items() if p != path]
            for other in others:
                assert other not in sections[path], (path, other)

    def test_markdown_and_yaml(self):
        paths = ["README.md", "ci/build.yml"]
        prompt = build_batch_file_prompt([_spec(p) for p in paths])
        sections = _sections(prompt, paths)

        assert _fence_tags(sections["README.md"]) == ["markdown"]
        assert "Markdown content" in sections["README.md"]
        assert _fence_tags(sections["ci/build.yml"]) == ["yaml"]
        assert "YAML configuration" in sections["ci/build.yml"]

    def test_text_and_unknown_extension_get_a_bare_fence(self):
        paths = ["notes.txt", "Makefile"]
        prompt = build_batch_file_prompt([_spec(p) for p in paths])
        sections = _sections(prompt, paths)

        assert _fence_tags(sections["notes.txt"]) == [""]
        assert "text content" in sections["notes.txt"]
        assert _fence_tags(sections["Makefile"]) == [""]
        assert "file content" in sections["Makefile"]
        assert "python" not in prompt.lower()


class TestTheExampleShowsNoPythonFence:
    def test_no_python_fence_when_the_batch_holds_no_py_file(self):
        prompt = build_batch_file_prompt(
            [_spec("pyproject.toml"), _spec("data.json"), _spec("README.md")]
        )
        assert FENCE + "python" not in prompt
        example = prompt[prompt.index("## Output Format"):]
        assert _fence_tags(example) == ["", ""]

    def test_the_marker_format_line_is_kept(self):
        prompt = build_batch_file_prompt([_spec("data.json")])
        assert "Use the EXACT marker format: === FILE: <path> ===" in prompt


class TestRoundTripThroughTheRealParser:
    """Responses built by hand in the shape the prompt asks for, parsed by
    the real `parse_batch_response`; no mock."""

    JSON_BODY = '{\n  "name": "demo",\n  "items": [1, 2, 3]\n}'
    PY_BODY = 'def main() -> int:\n    return 0'
    TXT_BODY = "first line\nsecond line"

    def test_the_tag_the_prompt_names_round_trips(self):
        paths = ["data.json", "x.py", "notes.txt"]
        prompt = build_batch_file_prompt([_spec(p) for p in paths])
        sections = _sections(prompt, paths)
        bodies = {"data.json": self.JSON_BODY, "x.py": self.PY_BODY,
                  "notes.txt": self.TXT_BODY}

        response = ""
        for path in paths:
            (tag,) = _fence_tags(sections[path])
            response += f"=== FILE: {path} ===\n{FENCE}{tag}\n{bodies[path]}\n{FENCE}\n\n"

        assert parse_batch_response(response, paths) == bodies

    def test_a_wrong_tag_is_still_extracted_by_the_fallback(self):
        response = (
            f"=== FILE: data.json ===\n{FENCE}python\n{self.JSON_BODY}\n{FENCE}\n"
        )
        assert parse_batch_response(response, ["data.json"]) == {
            "data.json": self.JSON_BODY
        }
