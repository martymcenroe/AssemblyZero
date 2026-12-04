"""`ensure_base` never rebinds its `--fresh` authorization (#3249).

`fresh` is the flag that authorizes the destructive reset; the two `not fresh`
refusals in `ensure_base` are what stop that reset when the operator did not
ask for it. The base-replace path used to assign `establish_new_attempt`'s
return value -- a branch name, which is truthy -- to `fresh` and return it.
The return came two statements later, so nothing misread it yet; any edit
landing between the assignment and the return would have skipped both
refusals. The rule this pins: no function in `speedrun_roll.py` that takes a
`fresh` parameter ever binds that name again.

The check reads the real source with `ast`, so a rebinding in any form -- a
plain, annotated or augmented assignment, a walrus, a loop or `with` target --
is caught wherever it sits in the function.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROLL = Path(__file__).resolve().parents[2] / "tools" / "speedrun_roll.py"


def _bound_names(node: ast.AST) -> list[tuple[str, int]]:
    """Every (name, line) that ``node``'s body binds, excluding nested defs."""
    bound: list[tuple[str, int]] = []

    def targets_of(target: ast.AST) -> None:
        for sub in ast.walk(target):
            if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Store):
                bound.append((sub.id, sub.lineno))

    stack = list(ast.iter_child_nodes(node))
    while stack:
        child = stack.pop()
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            continue
        if isinstance(child, ast.Assign):
            for t in child.targets:
                targets_of(t)
        elif isinstance(
            child, (ast.AnnAssign, ast.AugAssign, ast.NamedExpr, ast.For, ast.AsyncFor)
        ):
            targets_of(child.target)
        elif isinstance(child, ast.withitem) and child.optional_vars is not None:
            targets_of(child.optional_vars)
        stack.extend(ast.iter_child_nodes(child))
    return bound


def _functions_taking_fresh(tree: ast.Module) -> list[ast.FunctionDef]:
    found = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            params = node.args.posonlyargs + node.args.args + node.args.kwonlyargs
            if any(p.arg == "fresh" for p in params):
                found.append(node)
    return found


def test_ensure_base_takes_fresh_and_never_rebinds_it():
    tree = ast.parse(ROLL.read_text(encoding="utf-8"))
    ensure_base = [f for f in _functions_taking_fresh(tree) if f.name == "ensure_base"]

    assert len(ensure_base) == 1, "ensure_base no longer takes a `fresh` parameter"
    rebinds = [line for name, line in _bound_names(ensure_base[0]) if name == "fresh"]
    assert rebinds == [], f"ensure_base rebinds `fresh` at line(s) {rebinds}"


def test_no_function_in_speedrun_roll_rebinds_its_fresh_parameter():
    tree = ast.parse(ROLL.read_text(encoding="utf-8"))
    functions = _functions_taking_fresh(tree)

    assert functions, "no function in speedrun_roll.py takes `fresh`; the guard reads nothing"
    offenders = {
        f.name: [line for name, line in _bound_names(f) if name == "fresh"]
        for f in functions
    }
    offenders = {name: lines for name, lines in offenders.items() if lines}
    assert offenders == {}, f"`fresh` parameter rebound: {offenders}"


def test_the_checker_sees_the_rebinding_it_guards_against():
    """The detector is not vacuous: the shape #3249 removed is caught."""
    source = (
        "def ensure_base(repo_root, issue, log, fresh=False):\n"
        "    if committed:\n"
        "        fresh = establish_new_attempt(repo_root, log)\n"
        "        return fresh\n"
        "    if not fresh:\n"
        "        return None\n"
    )
    (func,) = _functions_taking_fresh(ast.parse(source))
    assert [line for name, line in _bound_names(func) if name == "fresh"] == [3]
