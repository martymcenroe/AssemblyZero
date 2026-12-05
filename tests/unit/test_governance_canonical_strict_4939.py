"""#4939: the governance audit's CANONICAL["strict"] is the shared constant.

`tools/test_governance_system.py` held its own `"strict": False` in CANONICAL
while the branch-protection writers took theirs from
`tools/_branch_protection.py` (#3222). It now reads the same object the
writers send. The audit is operator-run and these tests never run it: they
load the module and read its table.
"""
from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[2] / "tools"
AUDIT = TOOLS / "test_governance_system.py"

if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))


def _load_audit(module_name: str, monkeypatch) -> types.ModuleType:
    """Execute tools/test_governance_system.py afresh under `module_name`.

    The module is registered in sys.modules for the test's length, as an
    import would, because its dataclasses look themselves up there.
    """
    spec = importlib.util.spec_from_file_location(module_name, AUDIT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, module_name, module)
    spec.loader.exec_module(module)
    return module


def test_requirement_1_canonical_strict_follows_the_shared_module(monkeypatch):
    """A different shared value shows up in CANONICAL: the audit holds no literal of its own."""
    marker = object()
    stand_in = types.ModuleType("_branch_protection")
    stand_in.REQUIRED_STATUS_CHECKS_STRICT = marker
    stand_in.REQUIRED_CHECK_CONTEXT_FRAGMENT = "issue-reference"
    monkeypatch.setitem(sys.modules, "_branch_protection", stand_in)

    audit = _load_audit("governance_audit_with_stand_in_constant_4939", monkeypatch)

    assert audit.CANONICAL["strict"] is marker


def test_requirement_2_a07_still_expects_false(monkeypatch):
    import _branch_protection

    audit = _load_audit("governance_audit_as_shipped_4939", monkeypatch)

    assert audit.CANONICAL["strict"] is _branch_protection.REQUIRED_STATUS_CHECKS_STRICT
    assert audit.CANONICAL["strict"] is False
