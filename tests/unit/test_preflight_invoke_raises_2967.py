"""#2967 (guard): a provider whose ``invoke`` RAISES is alerted and refused.

The issue's premise -- a raise out of ``invoke`` escapes the preflight of a
check that "never refuses" -- was reversed by the fail-closed ruling (#2474)
and the #3585 work: ``check_contract_fidelity_at_preflight`` wraps
``review_fidelity`` and its ``except Exception`` alerts the operator and
refuses. No test drove an ``invoke`` that raises; these two do. The stub
provider and the ``repo`` fixture are the shapes
``test_contract_fidelity_loud_failure.py`` uses.
"""

from __future__ import annotations

import json

import pytest

from assemblyzero.workflows.requirements import contract_fidelity as cf
from tests.unit.test_contract_fidelity import BODY_331, CONTRACT, TITLE_331


@pytest.fixture
def repo(tmp_path):
    design = tmp_path / "docs" / "design"
    design.mkdir(parents=True)
    (design / "0002-aesthetic.md").write_text(CONTRACT, encoding="utf-8")
    (design / "visual-gate.json").write_text(
        json.dumps({
            "issues": [331, 332],
            "renderer_cmd": ["true"],
            "contract": "docs/design/0002-aesthetic.md",
            "separation_floor": 85,
        }),
        encoding="utf-8",
    )
    return tmp_path


def _raising_provider(monkeypatch):
    class _P:
        def invoke(self, **_kwargs):
            raise RuntimeError("503 upstream")

    import assemblyzero.core.llm_provider as llm

    monkeypatch.setattr(llm, "get_provider", lambda *_a, **_k: _P())


def _fetch(_repo_root, _issue):
    return (TITLE_331, BODY_331)


def test_an_invoke_that_raises_is_alerted_and_refused(repo, monkeypatch, operator_alerts):
    _raising_provider(monkeypatch)

    text, refuse = cf.check_contract_fidelity_at_preflight(
        repo, [331], _fetch, drafter_spec="fake:model"
    )

    assert refuse is True
    assert "RuntimeError: 503 upstream" in text
    assert "REFUSED" in text
    assert len(operator_alerts) == 1
    assert operator_alerts[0]["issue"] == 331
    assert operator_alerts[0]["cause"] == "RuntimeError: 503 upstream"


def test_review_fidelity_itself_propagates_the_raise(repo, monkeypatch):
    """Nothing inside review_fidelity swallows it: the preflight handler answers."""
    _raising_provider(monkeypatch)
    brief = cf.build_brief(repo, 331, TITLE_331, BODY_331)

    with pytest.raises(RuntimeError, match="503 upstream"):
        cf.review_fidelity(brief, drafter_spec="fake:model")
