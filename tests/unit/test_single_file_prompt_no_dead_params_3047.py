"""The per-file prompt takes no stable-content parameter (#3047).

#643 moved the LLD, repository tree, path enforcement, tests and context into
`build_stable_system_prompt`, sent once and cached. `build_single_file_prompt`
kept all five parameters: four were accepted and thrown away, and the fifth,
`context_content`, wrote the same ``## Additional Context`` section into every
per-file message as well, at full price. The orchestrator passed it to both.

The five are gone from the signature, so a caller that still passes one gets
Python's own ``TypeError`` at the call. The per-file content the prompt still
carries (path, change type, completed files, previous error, output format)
is pinned by `TestSingleFilePromptExcludesStableContent` in
`test_stable_system_prompt.py` and is not repeated here.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

import pytest

from assemblyzero.workflows.testing.nodes.implementation.prompts import (
    build_single_file_prompt,
    build_stable_system_prompt,
)

REMOVED = (
    "lld_content",
    "test_content",
    "path_enforcement_section",
    "context_content",
    "repo_structure",
)

ORCHESTRATOR = (
    Path(__file__).resolve().parents[2]
    / "assemblyzero" / "workflows" / "testing" / "nodes" / "implementation"
    / "orchestrator.py"
)


def _per_file(tmp_path: Path, **extra) -> str:
    return build_single_file_prompt(
        filepath="src/x.py",
        file_spec={"path": "src/x.py", "change_type": "Add", "description": "x"},
        completed_files=[],
        repo_root=tmp_path,
        **extra,
    )


def test_the_context_reaches_the_model_once(tmp_path):
    system = build_stable_system_prompt(lld_content="lld", context_content="CTX-MARKER")
    user = _per_file(tmp_path)

    assert system.count("## Additional Context") == 1
    assert system.count("CTX-MARKER") == 1
    assert "## Additional Context" not in user
    assert (system + user).count("CTX-MARKER") == 1


def test_no_orchestrator_call_passes_a_removed_keyword():
    tree = ast.parse(ORCHESTRATOR.read_text(encoding="utf-8"))
    calls = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "build_single_file_prompt"
    ]
    assert len(calls) == 2  # the full prompt and the pruned one
    for call in calls:
        assert not call.args, f"line {call.lineno} passes positionally"
        passed = {kw.arg for kw in call.keywords}
        assert passed.isdisjoint(REMOVED), (call.lineno, passed & set(REMOVED))
        assert {"filepath", "file_spec", "completed_files", "repo_root",
                "previous_error"} <= passed, call.lineno


@pytest.mark.parametrize("name", REMOVED)
def test_a_removed_keyword_is_refused_by_name(tmp_path, name):
    with pytest.raises(TypeError) as exc:
        _per_file(tmp_path, **{name: "anything"})
    assert f"unexpected keyword argument '{name}'" in str(exc.value)


def test_the_signature_holds_none_of_the_five():
    params = inspect.signature(build_single_file_prompt).parameters
    assert set(params).isdisjoint(REMOVED), set(params) & set(REMOVED)
    assert list(params) == [
        "filepath", "file_spec", "completed_files", "repo_root", "previous_error",
    ]


def test_the_system_prompt_keeps_its_context_section():
    ctx = "# Context: audit.py\n\ndef existing_function(): pass"
    system = build_stable_system_prompt(
        lld_content="lld",
        repo_structure="src/\n  x.py",
        path_enforcement_section="## Allowed Paths\n- src/x.py",
        test_content="def test_x(): pass",
        context_content=ctx,
    )
    section = f"## Additional Context\n\n{ctx}\n\n"
    assert system.count(section) == 1
    at = system.index(section)
    assert system.index("## Repository Structure") < at
    assert at < system.index("## Tests That Must Pass")
