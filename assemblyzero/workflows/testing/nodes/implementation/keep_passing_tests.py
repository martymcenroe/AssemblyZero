"""A passing test is the contract; a revision keeps it as written (#2905).

boostgauge #4, `run-issue4-042724` (2026-09-06 04:27): N4c had taken coverage
from 91 % to 99 % and left two of its thirteen tests failing. Fixing those
two, N4's edit script patched `tests/unit/test_collector.py` in iterations 2
and 4 (`Applied 2 edit(s); 97% preserved`, `Applied 3 edit(s); 98% preserved`)
and the patches rewrote assertions of tests that were passing: `test_req_13`
went from `pytest.raises(NotImplementedError)` to `pytest.raises(OSError)`,
req_9 and req_10 gained a `WindowsCollector(ntdll=mock)` the constructor never
had. Each per-file call sees only its file and the failure corpus (#2851), so
the test file's call could not know the implementation's call had added
`nt_query=` instead. The loop measured 49 -> 47 -> 48 of 51 and ran out at
the cap, three tests below where it started.

#2064's freeze holds the tests for the one iteration after a repeated failing
set; #2866 stops a *failed* patch from regenerating a test file. Neither speaks
to a patch that succeeds and changes a passing test. This does: in a revision,
every test that passed at the measurement the worktree reflects is kept byte
for byte -- decorators included -- and one the patch deleted comes back. The
failing tests, and any new ones, are the patch's to change. The implementation
conforms to the passing tests, never the reverse.
"""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Iterator
from pathlib import PurePosixPath
from typing import NamedTuple

#: A `-v` outcome line: `tests/unit/test_x.py::TestA::test_b[case] PASSED [ 12%]`.
_VERBOSE_PASSED = re.compile(r"^(?P<nodeid>\S+::\S+)\s+PASSED\b", re.MULTILINE)


def passing_test_ids(pytest_output: str) -> set[str]:
    """Node ids of the tests a `-v` run reported PASSED, parametrization dropped.

    `tests/unit/test_x.py::TestA::test_b[case] PASSED` -> the id
    `tests/unit/test_x.py::TestA::test_b` (#3041). A bare name lost the file
    and the class, so a failing `test_init` was frozen whenever any other
    `test_init` passed. Dropping `[case]` is kept on purpose: a function that
    passes for one case is frozen whole. The split is on the first `[`, so a
    parameter id holding `::` is dropped with it.
    """
    ids: set[str] = set()
    for match in _VERBOSE_PASSED.finditer(pytest_output):
        ids.add(match.group("nodeid").split("[", 1)[0])
    return ids


def _id_path(path: str) -> str:
    """`path` as pytest spells a node id's file: `/` separators, no `./`."""
    return PurePosixPath(path.replace("\\", "/")).as_posix()


def _no_path(what: str) -> ValueError:
    """The ERROR line and the error for a call that cannot name its file."""
    message = (
        f"the passing set names each test by its file (#3041) and no path was "
        f"given for the {what}, so which of its tests are the contract cannot "
        f"be decided; the stage stops"
    )
    print(f"ERROR [test contract] {message}", file=sys.stderr, flush=True)
    return ValueError(message)


class Kept(NamedTuple):
    source: str
    #: Tests whose edited text was replaced with their prior text.
    restored: list[str]
    #: Tests the edit had deleted, put back where they were.
    returned: list[str]


_Function = ast.FunctionDef | ast.AsyncFunctionDef

#: The blocks a module or class body holds definitions in: the shape #2895
#: widened `symbol_validator.py` for, and #3042 widens this walk for.
_NESTING = (
    ast.If, ast.Try, ast.TryStar, ast.With, ast.AsyncWith,
    ast.For, ast.AsyncFor, ast.While,
)


def _walk_block(body: list[ast.stmt]) -> Iterator[ast.stmt]:
    """Each statement of `body`, and of every `if` / `try` / `with` / `for` /
    `while` block in it (bodies, `else`, `finally`, handlers); never into a
    def or a class."""
    for node in body:
        yield node
        if isinstance(node, _NESTING):
            yield from _walk_block(node.body)
            yield from _walk_block(getattr(node, "orelse", []))
            yield from _walk_block(getattr(node, "finalbody", []))
            for handler in getattr(node, "handlers", []):
                yield from _walk_block(handler.body)


def _test_functions(tree: ast.Module) -> dict[str, tuple[_Function, ast.ClassDef | None]]:
    """Test functions by key: `name` at module level, `Class.name` in a class.

    Both levels are walked through their guards (#3042): a test under
    `if sys.platform == "win32":` is still module-level, and a method under
    one is still its class's. A class nested in a class is not walked.
    """
    found: dict[str, tuple[_Function, ast.ClassDef | None]] = {}
    for node in _walk_block(tree.body):
        if isinstance(node, _Function) and node.name.startswith("test"):
            found[node.name] = (node, None)
        elif isinstance(node, ast.ClassDef):
            for item in _walk_block(node.body):
                if isinstance(item, _Function) and item.name.startswith("test"):
                    found[f"{node.name}.{item.name}"] = (item, node)
    return found


def _span(node: ast.AST) -> tuple[int, int]:
    """1-based inclusive line span, decorators included."""
    first = min([node.lineno, *(d.lineno for d in getattr(node, "decorator_list", []))])
    return first, node.end_lineno or node.lineno


def _text(lines: list[str], span: tuple[int, int]) -> str:
    return "\n".join(lines[span[0] - 1:span[1]])


def _parse(source: str, what: str, path: str) -> ast.Module:
    """Parse one side of the contract, or stop with the reason (standard 0034).

    Which tests are the contract cannot be decided on a side that does not
    parse, so an ERROR line names the side and the file, and the SyntaxError
    propagates to the node's runner, which alerts.
    """
    try:
        return ast.parse(source)
    except SyntaxError as exc:
        subject = f"{what} of {path}" if path else what
        print(
            f"ERROR [test contract] the {subject} does not parse (line "
            f"{exc.lineno}: {exc.msg}); which tests are the contract cannot be "
            f"decided on it, so the stage stops",
            file=sys.stderr, flush=True,
        )
        raise


def keep_passing_tests_as_written(
    before: str, after: str, passing: set[str], path: str = "",
) -> Kept:
    """`after`, with every passing test's text taken from `before`.

    `passing` holds node ids (`passing_test_ids`, #3041), and `path` is the
    file being revised, as pytest names it from the repository root; a test
    is passing when `path::Class::name` (or `path::name`) is in the set. With
    something to decide and no `path`, an ERROR line and ValueError: a bare
    name is not an identity. `Kept` still names tests by function name.

    A passing test whose text the edit changed gets its prior text back in
    place. One the edit deleted is put back: at the end of the module, or at
    the end of its class when the class is still there.

    `after` is returned untouched when there is nothing to keep. A side that
    does not parse, a passing test whose class the edit removed (a method
    is not re-homed into a class that is gone), or a deleted passing test
    that sat under a guard (#3042: at the module's end it would lose its
    guard), is a contract that cannot be
    kept: an ERROR line naming `path` and the tests, then SyntaxError or
    ValueError (#3585; both used to return `after` untouched).
    """
    if not passing or before == after:
        return Kept(after, [], [])
    before_tree = _parse(before, "prior text", path)
    after_tree = _parse(after, "revised text", path)
    if not path:
        raise _no_path("test file being revised")
    prefix = _id_path(path)

    before_lines = before.splitlines()
    after_lines = after.splitlines()
    before_tests = _test_functions(before_tree)
    after_tests = _test_functions(after_tree)
    after_classes = {
        node.name: node
        for node in _walk_block(after_tree.body)
        if isinstance(node, ast.ClassDef)
    }

    # Edits as (start_index, end_index_exclusive, replacement_lines), applied
    # bottom-up so earlier indices stay valid.
    edits: list[tuple[int, int, list[str]]] = []
    trailing: list[str] = []
    restored: list[str] = []
    returned: list[str] = []
    lost: list[str] = []
    for key, (node, owner) in before_tests.items():
        # The test's node id: this file, then `Class::name` or `name` (#3041).
        if f"{prefix}::{key.replace('.', '::')}" not in passing:
            continue
        prior = _text(before_lines, _span(node))
        current = after_tests.get(key)
        if current is not None:
            span = _span(current[0])
            if _text(after_lines, span) != prior:
                edits.append((span[0] - 1, span[1], prior.splitlines()))
                restored.append(node.name)
            continue
        # A deleted test goes back only where its prior text's indentation
        # is right: the module's end for a direct child of the module, its
        # class's end for a direct child of a class the revision kept at the
        # same depth. One that sat under a guard (#3042) is not appended
        # de-guarded: it would run where its guard said it must not.
        if owner is None:
            if node not in before_tree.body:
                lost.append(key)
                continue
            trailing.append(prior)
            returned.append(node.name)
            continue
        home = after_classes.get(owner.name)
        if home is None or node not in owner.body or home.col_offset != owner.col_offset:
            lost.append(key)
            continue
        end = home.end_lineno or home.lineno
        edits.append((end, end, ["", *prior.splitlines()]))
        returned.append(node.name)

    if lost:
        message = (
            f"the revision of {path or 'a test file'} deleted passing test(s) "
            f"{', '.join(lost)} that cannot go back where they were (the class "
            f"holding it is gone, or it sat under a guard, #3042); a passing "
            f"test is the contract (#2905) and is not re-homed, so the stage stops"
        )
        print(f"ERROR [test contract] {message}", file=sys.stderr, flush=True)
        raise ValueError(message)

    if not restored and not returned:
        return Kept(after, [], [])

    out = list(after_lines)
    for start, end, lines in sorted(edits, key=lambda e: e[0], reverse=True):
        out[start:end] = lines
    source = "\n".join(out)
    if trailing:
        source = source.rstrip("\n") + "\n\n\n" + "\n\n\n".join(trailing)
    if after.endswith("\n"):
        source = source.rstrip("\n") + "\n"
    return Kept(source, restored, returned)


def release_spec_twins(
    contract: set[str], spec_suite_source: str | None, path: str = "",
    plan_path: str = "",
) -> tuple[set[str], set[str]]:
    """The contract without the plan file's twins of spec tests, and those twins (#2910).

    A plan-owned test file's `test_req_N` tests are copies of the spec's
    requirements: the LLD plans a unit file per module and the spec suite is
    generated from the same spec, which is the contract (#2709). On
    run-issue4-131639 the plan file's copy of `test_req_13` asserted
    `OSError` (run 39's rewrite) while the spec's asserted
    `NotImplementedError`; the copy passed first, #2905 held it while N4
    chased the spec's, and the loop ended at the cap raising neither. For a
    name both files carry, the spec's copy governs and the plan file's is
    the implementer's to change.

    The contract holds node ids (#3041). A twin is an id of the plan file
    (`plan_path`, the file being revised) whose test function has a name the
    spec suite defines, at module level, in a class or under a guard; the
    same name in another file is not this file's twin and stays held.

    No contract or no spec suite releases nothing. A spec suite (at `path`)
    that does not parse is an ERROR line and a SyntaxError: which names it
    defines cannot be known (#3585). No `plan_path` with both in hand is an
    ERROR line and a ValueError: which ids are the plan file's cannot be known.
    """
    if not contract or not spec_suite_source:
        return set(contract), set()
    tree = _parse(spec_suite_source, "spec suite", path)
    if not plan_path:
        raise _no_path("plan file whose twins the spec suite releases")
    names = {node.name for node, _ in _test_functions(tree).values()}
    prefix = f"{_id_path(plan_path)}::"
    released = {
        test_id for test_id in contract
        if test_id.startswith(prefix) and test_id.rsplit("::", 1)[-1] in names
    }
    return set(contract) - released, released


class Aligned(NamedTuple):
    source: str
    #: Tests whose text was replaced with the spec suite's copy.
    aligned: list[str]
    #: Import statements copied from the spec suite so those copies resolve.
    imports_added: list[str]


def _bound(node: ast.Import | ast.ImportFrom) -> set[str]:
    """What an import binds, as `align_spec_twins` compares it (#3043).

    `import a.b` binds `a`, `import a as b` binds `b`; `from x import a`
    binds `a` (never `x`), `as b` binds `b`, relative or not. A star import
    binds nothing nameable, so it stands for itself: `*` with its level and
    module, equal only to a star import from the same place.
    """
    if isinstance(node, ast.Import):
        return {alias.asname or alias.name.split(".")[0] for alias in node.names}
    return {
        f"*{'.' * node.level}{node.module or ''}" if alias.name == "*"
        else alias.asname or alias.name
        for alias in node.names
    }


def align_spec_twins(
    plan_source: str, spec_source: str, plan_path: str = "", spec_path: str = "",
) -> Aligned:
    """`plan_source` with every module-level test the spec suite also defines
    carrying the spec's text (#2912).

    #2910 released a plan file's twin to the implementer; on run-issue4-135112
    the implementer still read the twin's failure -- `DID NOT RAISE OSError`
    -- as the implementation's fault and rewrote `make_collector` to raise
    `OSError`, which failed the spec's copy, which the hill-climb restored,
    twice. The twin is a copy of the spec's test by construction, so the
    honest state is the spec's text, and the verifier writes that state
    before it measures: a drifted copy is never measured, never reported,
    never chased.

    Module-level functions only: a method's indentation is not a function's,
    and the plan's `test_req_N` copies are module-level as the spec's are. A
    function under a module-level guard is indented as a method is, so it is
    neither aligned nor used as the spec's text (#3042).
    Import statements of the spec suite that bind a name the plan file's
    imports do not (`_bound`, #3043) are copied in verbatim after the plan
    file's imports, so a copied body resolves the names its own file
    resolved; a `from __future__` import is never copied (it binds nothing a
    body resolves, and after other imports it does not compile). No spec
    source aligns nothing. Either
    side failing to parse is an ERROR line naming it (`plan_path`,
    `spec_path`) and a SyntaxError: a drifted copy cannot be found in a file
    that does not parse (#3585; it used to align nothing).
    """
    if not spec_source or plan_source == spec_source:
        return Aligned(plan_source, [], [])
    plan_tree = _parse(plan_source, "plan file", plan_path)
    spec_tree = _parse(spec_source, "spec suite", spec_path)

    plan_lines = plan_source.splitlines()
    spec_lines = spec_source.splitlines()
    # Direct children of the module only (#3042): a def under a guard is
    # indented as a method is, and the splice below copies text verbatim.
    spec_tests = {
        node.name: node for node, owner in _test_functions(spec_tree).values()
        if owner is None and node in spec_tree.body
    }

    edits: list[tuple[int, int, list[str]]] = []
    aligned: list[str] = []
    for node, owner in _test_functions(plan_tree).values():
        if owner is not None or node not in plan_tree.body or node.name not in spec_tests:
            continue
        spec_text = _text(spec_lines, _span(spec_tests[node.name]))
        span = _span(node)
        if _text(plan_lines, span) != spec_text:
            edits.append((span[0] - 1, span[1], spec_text.splitlines()))
            aligned.append(node.name)
    if not aligned:
        return Aligned(plan_source, [], [])

    plan_imports = [
        node for node in plan_tree.body if isinstance(node, (ast.Import, ast.ImportFrom))
    ]
    # #3043: present means bound, read from the parse -- never a line of
    # text, which a docstring could hold and a multi-line import never
    # equals. The plan's imports under a module-level guard bind too.
    plan_bound: set[str] = set().union(*(
        _bound(node) for node in _walk_block(plan_tree.body)
        if isinstance(node, (ast.Import, ast.ImportFrom))
    ))
    imports_added = [
        _text(spec_lines, _span(node))
        for node in spec_tree.body
        if isinstance(node, (ast.Import, ast.ImportFrom))
        and getattr(node, "module", None) != "__future__"
        and not _bound(node) <= plan_bound
    ]
    if imports_added:
        if plan_imports:
            at = max(node.end_lineno or node.lineno for node in plan_imports)
        elif (
            plan_tree.body
            and isinstance(plan_tree.body[0], ast.Expr)
            and isinstance(getattr(plan_tree.body[0], "value", None), ast.Constant)
            and isinstance(plan_tree.body[0].value.value, str)
        ):
            at = plan_tree.body[0].end_lineno or plan_tree.body[0].lineno
        else:
            at = 0
        edits.append((at, at, imports_added))

    out = list(plan_lines)
    for start, end, lines in sorted(edits, key=lambda e: e[0], reverse=True):
        out[start:end] = lines
    source = "\n".join(out)
    if plan_source.endswith("\n"):
        source = source.rstrip("\n") + "\n"
    return Aligned(source, aligned, imports_added)
