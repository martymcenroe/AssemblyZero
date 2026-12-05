"""Find tests made vacuous by default-argument binding (#2264).

The trap: a parameter written `def f(..., runner=_default_runner)` captures the
VALUE of `_default_runner` at definition time. A test that later patches
`module._default_runner` rebinds the module attribute, not the captured default,
so a call to `f()` that omits the argument uses the ORIGINAL collaborator. The
patch has no effect and the test passes while asserting nothing -- green while
testing nothing, which is the worst failure mode a test has.

Surfaced 2026-08-12 while shipping #2192: the first cut of those tests silently
tested nothing while appearing to pass.

## Why this reports so little

A patch is only vacuous when ALL THREE hold, and the check demands all three:

  1. the patched module itself captures that name as a function default;
  2. some call site invokes the capturing function WITHOUT passing it, so the
     frozen default is what actually gets used. The call site may be in any
     file under the source directories, not only the defining module (#3114):
     one index of every call there, keyed by the called name alone, is built
     once. Calls inside the test directories are not indexed;
  3. a test patches the name at module level.

Dropping condition 2 is what makes this class of audit useless. A first cut of
this script matched on the bare attribute name and reported seven suspects, of
which zero were defects -- `sentinel_migrate.AUDIT_CSV` is captured as a default
AND patched by tests, but every caller passes it explicitly, so the patch is
live. A check that cries wolf seven times trains its reader to skip it.

An audit is a program, not an inspection: this is runnable, exits non-zero on a
finding, and is pinned by fixtures including a positive one, so it is known to
be capable of failing.

Usage:
    poetry run python tools/audit_default_arg_patches.py
    poetry run python tools/audit_default_arg_patches.py --json
    poetry run python tools/audit_default_arg_patches.py --suspects
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from assemblyzero.core import alert

SOURCE_DIRS = ("assemblyzero", "tools")
TEST_DIRS = ("tests",)

# Findings the code already neutralises another way, keyed by
# (test_file, patch_target). Each is listed among the suspects with its reason,
# never dropped, and does not set the exit code. An entry with no live finding
# behind it fails tests/unit/test_audit_default_arg_patches_cross_module_3114.py.
REVIEWED: dict[tuple[str, str], str] = {
    ("tests/home_state_guard.py", "age_meter.AGE_METER_STATE_PATH"): (
        "the guard also sets load_age_meter_state.__defaults__ and "
        "save_age_meter_state.__defaults__ to the same path, so the frozen "
        "defaults point under the test's own folder too"
    ),
}


def module_dotted_name(path: Path) -> str:
    return ".".join(path.relative_to(ROOT).with_suffix("").parts)


def captured_defaults(tree: ast.AST) -> dict[str, list[str]]:
    """{captured_name: [functions capturing it]} for one parsed module.

    Only bare Name defaults count. A literal, a call or an attribute cannot be
    rebound by a module-level patch, so it is not part of this trap.
    """
    captured: dict[str, list[str]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for default in list(node.args.defaults) + [
            d for d in node.args.kw_defaults if d is not None
        ]:
            if isinstance(default, ast.Name):
                captured.setdefault(default.id, []).append(node.name)
    return captured


#: A keyword-only parameter can never be reached positionally.
_UNREACHABLE_POSITIONALLY = 1 << 30


def parameter_for_default(
    tree: ast.AST, function: str, captured_name: str
) -> tuple[str, int] | None:
    """(parameter, positional index) of `function` holding `captured_name`.

    The INDEX is what makes this audit correct rather than merely cautious. A
    first cut treated any positional argument at a call site as possibly
    reaching the parameter and cleared the call; that silently cleared the
    canonical #2192 shape, `repo_slug(repo_root, runner=_default_runner)` called
    as `repo_slug(root)` -- one positional argument, and `runner` sitting at
    index 1 where it cannot possibly land. Caught by this audit's own positive
    fixture, which is the reason to have one.
    """
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if node.name != function:
            continue
        positional = node.args.posonlyargs + node.args.args
        offset = len(positional) - len(node.args.defaults)
        for index, (arg, default) in enumerate(
            zip(positional[offset:], node.args.defaults), start=offset
        ):
            if isinstance(default, ast.Name) and default.id == captured_name:
                return arg.arg, index
        for arg, default in zip(node.args.kwonlyargs, node.args.kw_defaults):
            if (
                default is not None
                and isinstance(default, ast.Name)
                and default.id == captured_name
            ):
                return arg.arg, _UNREACHABLE_POSITIONALLY
    return None


def call_name(node: ast.Call) -> str | None:
    """The called name: `f(...)` and `mod.f(...)` both give `f`."""
    target = node.func
    if isinstance(target, ast.Name):
        return target.id
    if isinstance(target, ast.Attribute):
        return target.attr
    return None


def call_omits(node: ast.Call, parameter: str, index: int) -> bool:
    """Does this call leave `parameter` to its default?

    A call supplies it by keyword, by `**kwargs` (which might carry it), or by
    having enough positional arguments to reach `index`. Anything else omits it,
    and therefore uses the frozen default.
    """
    if any(kw.arg == parameter for kw in node.keywords):
        return False
    if any(kw.arg is None for kw in node.keywords):
        return False  # **kwargs could carry it
    if any(isinstance(a, ast.Starred) for a in node.args):
        return False  # *args could reach it
    return len(node.args) <= index  # more would land a positional on it


_PATCH_STR = re.compile(r"""patch\(\s*["']([\w.]+)["']""")
_PATCH_OBJECT = re.compile(r"""patch\.object\(\s*([\w.]+)\s*,\s*["'](\w+)["']""")
_SETATTR = re.compile(r"""setattr\(\s*([\w.]+)\s*,\s*["'](\w+)["']""")


def patched_names(path: Path) -> list[tuple[int, str, str]]:
    """(line, target_expression, attribute) for every patch in a test file."""
    found: list[tuple[int, str, str]] = []
    try:
        lines = path.read_text(encoding="utf-8-sig", errors="replace").splitlines()
    except OSError as exc:
        raise OSError(f"cannot read test file {path}: {exc}") from exc
    for number, line in enumerate(lines, start=1):
        for match in _PATCH_STR.finditer(line):
            module, _, attribute = match.group(1).rpartition(".")
            if module:
                found.append((number, module, attribute))
        for pattern in (_PATCH_OBJECT, _SETATTR):
            for match in pattern.finditer(line):
                found.append((number, match.group(1), match.group(2)))
    return found


def _module_matches(patch_target: str, dotted: str) -> bool:
    """Does a test's patch target name this module?

    Tests import tools as bare modules (`import sentinel_migrate`) and packages
    dotted, so the tail segment is compared as well as the full path.
    """
    if patch_target == dotted:
        return True
    return patch_target == dotted.rsplit(".", 1)[-1]


def scan_sources(source_dirs: tuple[str, ...] | None = None) -> dict[str, dict]:
    """{dotted_module: {captured_name: {"functions": [...], "frozen": [...]}}}.

    "frozen" has one entry per (function, parameter, calling file) where a call
    omits the argument and therefore uses the captured default:
    {"function", "parameter", "file", "lines"}, sorted by file. The calls are
    looked for in every file under the source directories, not only the
    defining module (#3114), matched by the called name alone, so a function of
    the same name in another module counts as a caller.
    """
    # Resolved at CALL time, never captured as a default -- this script hunts
    # exactly that trap, and its own first cut fell into it: `SOURCE_DIRS` as a
    # default argument meant a test patching the module constant was testing
    # nothing, and the positive fixture failed for that reason rather than for
    # the reason it was written. The tool must not contain the defect it names.
    source_dirs = SOURCE_DIRS if source_dirs is None else source_dirs

    # Pass 1: parse every module, keep each that captures a default, and index
    # every call by its called name.
    capturing: list[tuple[Path, ast.AST, dict[str, list[str]]]] = []
    calls: dict[str, list[tuple[str, ast.Call]]] = {}
    for directory in source_dirs:
        base = ROOT / directory
        if not base.is_dir():
            raise FileNotFoundError(
                f"configured source directory does not exist: {base}"
            )
        for path in base.rglob("*.py"):
            try:
                tree = ast.parse(path.read_text(encoding="utf-8-sig", errors="replace"))
            except (SyntaxError, OSError) as exc:
                raise RuntimeError(
                    f"cannot parse source module {path}: {type(exc).__name__}: {exc}"
                ) from exc
            relative = str(path.relative_to(ROOT)).replace("\\", "/")
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    name = call_name(node)
                    if name is not None:
                        calls.setdefault(name, []).append((relative, node))
            captured = captured_defaults(tree)
            if captured:
                capturing.append((path, tree, captured))

    # Pass 2: ask the omission question of every indexed call of the name.
    index: dict[str, dict] = {}
    for path, tree, captured in capturing:
        dotted = module_dotted_name(path)
        for name, functions in captured.items():
            frozen = []
            for function in sorted(set(functions)):
                resolved = parameter_for_default(tree, function, name)
                if resolved is None:
                    continue
                parameter, position = resolved
                by_file: dict[str, list[int]] = {}
                for file, node in calls.get(function, ()):
                    if call_omits(node, parameter, position):
                        by_file.setdefault(file, []).append(node.lineno)
                for file in sorted(by_file):
                    frozen.append(
                        {"function": function, "parameter": parameter,
                         "file": file, "lines": sorted(by_file[file])}
                    )
            frozen.sort(key=lambda entry: (entry["file"], entry["function"]))
            index.setdefault(dotted, {})[name] = {
                "functions": sorted(set(functions)),
                "frozen": frozen,
            }
    return index


def audit(
    source_dirs: tuple[str, ...] | None = None,
    test_dirs: tuple[str, ...] | None = None,
) -> tuple[list[dict], list[dict]]:
    """(findings, suspects).

    A FINDING is a patch that cannot work: the module captures the name AND a
    call omits it. A SUSPECT captures the name but every call passes it, so the
    patch is live today and one refactor away from not being. A finding whose
    (test_file, patch_target) is a key of `REVIEWED` is a suspect instead, with
    a "reviewed" key holding the reason and its frozen call sites kept.

    Both directory tuples, and `REVIEWED`, resolve at CALL time. See
    `scan_sources`.
    """
    test_dirs = TEST_DIRS if test_dirs is None else test_dirs
    index = scan_sources(source_dirs)
    findings: list[dict] = []
    suspects: list[dict] = []

    for directory in test_dirs:
        base = ROOT / directory
        if not base.is_dir():
            raise FileNotFoundError(
                f"configured test directory does not exist: {base}"
            )
        for path in base.rglob("*.py"):
            for line, target, attribute in patched_names(path):
                for dotted, names in index.items():
                    if not _module_matches(target, dotted):
                        continue
                    entry = names.get(attribute)
                    if entry is None:
                        continue
                    record = {
                        "test_file": str(path.relative_to(ROOT)).replace("\\", "/"),
                        "line": line,
                        "patch_target": f"{target}.{attribute}",
                        "module": dotted,
                        "captured_by": entry["functions"],
                        "frozen_call_sites": entry["frozen"],
                    }
                    if not entry["frozen"]:
                        suspects.append(record)
                        continue
                    reason = REVIEWED.get(
                        (record["test_file"], record["patch_target"])
                    )
                    if reason is None:
                        findings.append(record)
                    else:
                        record["reviewed"] = reason
                        suspects.append(record)
    return findings, suspects


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="machine-readable")
    parser.add_argument(
        "--suspects", action="store_true",
        help="also list live patches whose target is captured as a default",
    )
    args = parser.parse_args(argv)

    try:
        findings, suspects = audit()

        if args.json:
            print(json.dumps({"findings": findings, "suspects": suspects}, indent=2))
            return 1 if findings else 0

        if findings:
            print(
                f"{len(findings)} VACUOUS PATCH(ES): the target is captured as a "
                f"function default and\na call site omits it, so the patch cannot "
                f"take effect and the test asserts nothing.\n"
            )
            for finding in findings:
                print(f"  {finding['test_file']}:{finding['line']}")
                print(f"    patches : {finding['patch_target']}")
                for frozen in finding["frozen_call_sites"]:
                    print(
                        f"    frozen  : {frozen['function']}("
                        f"{frozen['parameter']}=...) called without it at "
                        f"{frozen['file']} line(s) "
                        f"{', '.join(str(n) for n in frozen['lines'])}"
                    )
                print(
                    "    fix     : inject the collaborator explicitly, or patch at "
                    "the call boundary\n"
                )
        else:
            print("No vacuous default-argument patches found.")

        if args.suspects:
            print(
                f"\n{len(suspects)} live patch(es) whose target is ALSO captured as "
                f"a default.\nFor each one not marked reviewed, every call found in "
                f"the source directories ({', '.join(SOURCE_DIRS)}) passes the "
                f"argument;\ncalls in the test directories "
                f"({', '.join(TEST_DIRS)}) are not counted."
            )
            for suspect in suspects:
                print(
                    f"  {suspect['test_file']}:{suspect['line']} -> "
                    f"{suspect['patch_target']} "
                    f"(captured by {', '.join(suspect['captured_by'])})"
                )
                if "reviewed" in suspect:
                    print(f"    reviewed: {suspect['reviewed']}")

        return 1 if findings else 0
    except Exception as exc:  # noqa: BLE001
        cause = f"{type(exc).__name__}: {exc}"
        print(f"ERROR: default-arg patch audit failed: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="default-arg patch audit failed",
            where="tools/audit_default_arg_patches.py:main",
            cause=cause,
            consequence="default-arg patch audit aborted with exit 1",
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
