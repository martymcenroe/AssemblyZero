"""#2966: binding_ledger credits a sub-binding to the rows whose OWN text names it.

The sections come from ``parse_contract`` and the rows are plain row lists, the
shape ``_rows`` in ``test_contract_fidelity.py`` hands ``binding_ledger``.
"""

from __future__ import annotations

import ast
import dataclasses
import inspect
import textwrap

from assemblyzero.workflows.requirements import contract_fidelity as cf

CONTRACT = """\
# 0009 - a small contract

### Rim

The rim is drawn last.

- **Highlights**: a thin bright arc on the upper left.
- **Width**: 0.06 of the radius.
- **Material rendering**: brushed.
"""

#: S3, S4 and S9 all reference §Rim; only S9's own text names Highlights.
ROWS = [
    ["S1", "Face", "flat black", "sample three points"],
    ["S3", "Rim ticks", "white, length 0.10", "stroke predicate"],
    ["S4", "Rim screws", "four, at the corners", "count blobs"],
    ["S9", "Rim seat", "the highlights arc sits on the rim", "sample the arc"],
]


def _rim():
    sections = [s for s in cf.parse_contract(CONTRACT) if s.name == "Rim"]
    assert sections, "the fixture contract must parse a Rim section"
    assert {b.name for b in sections[0].sub_bindings} >= {"Highlights", "Width"}
    return sections


def _ledger_for(binding_name: str) -> list[str]:
    ledger = cf.binding_ledger(_rim(), ROWS)
    return next(named for _s, b, named in ledger if b == binding_name)


def test_a_only_the_row_that_names_the_binding_is_credited():
    assert cf.rows_referencing(_rim()[0], ROWS) == ["S3", "S4", "S9"]
    assert _ledger_for("Highlights") == ["S9"]


def test_b_a_binding_no_referencing_row_names_is_credited_to_none():
    assert _ledger_for("Material rendering") == []


def test_c_an_empty_normalised_name_is_credited_to_none_and_does_not_raise():
    section = _rim()[0]
    blank = dataclasses.replace(section.sub_bindings[0], name="--")
    assert cf._norm(blank.name) == ""
    patched = dataclasses.replace(section, sub_bindings=(blank,))
    ledger = cf.binding_ledger([patched], ROWS)
    assert ledger == [("Rim", "--", [])]


def test_d_the_section_wide_scoped_join_is_gone():
    """No local named ``scoped`` is assigned in ``binding_ledger`` (read by ast)."""
    tree = ast.parse(textwrap.dedent(inspect.getsource(cf.binding_ledger)))
    assigned = {
        target.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    assert "scoped" not in assigned


def test_e_the_rendered_brief_names_only_the_row_that_names_it():
    brief = cf.FidelityBrief(
        contract_path="docs/design/0009.md",
        sections=_rim(),
        ledger=cf.binding_ledger(_rim(), ROWS),
    )
    prompt = brief.as_prompt()
    assert "- §Rim / Highlights: S9\n" in prompt + "\n"
    assert "S3, S4, S9" not in prompt
