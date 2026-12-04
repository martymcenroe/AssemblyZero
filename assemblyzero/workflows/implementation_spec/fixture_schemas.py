"""Validate a spec's Python test fixtures against the target's JSON Schemas (#4691).

The implementation-spec stage approves Section 10's Python test block, and the
implementation stage emits it verbatim and forbids N4 from editing it. A
module-level fixture in that block that violates the target's own JSON Schema
cannot pass the green phase whatever code N4 writes: every iteration fails on
the fixture.

This module extracts Section 10's Python test block, identifies module-level
fixture functions whose return values are passed to a target validator or to
``jsonschema.validate`` (outside ``pytest.raises``), calls each fixture in
isolation with no target code imported and no filesystem access, and validates
the returned JSON-like value against the target's schema on the run's base
branch — reporting every validation error at once, and naming any fixture that
cannot be called in isolation as unchecked.
"""

from __future__ import annotations

import ast
import builtins
import collections
import copy
import dataclasses
import datetime
import decimal
import enum
import fractions
import functools
import itertools
import json
import math
import operator
import posixpath
import re
import string
import typing
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import jsonschema
import jsonschema.exceptions
import jsonschema.validators
from referencing import Registry, Resource

from assemblyzero.workflows.implementation_spec.base_tree import (
    base_ref,
    exists_on_base,
    read_from_base,
)

#: Pure stdlib modules allowed inside an isolated fixture call. No filesystem,
#: process, network, or target-code imports are permitted.
_SAFE_STDLIB_MODULES: dict[str, Any] = {
    "collections": collections,
    "copy": copy,
    "dataclasses": dataclasses,
    "datetime": datetime,
    "decimal": decimal,
    "enum": enum,
    "fractions": fractions,
    "functools": functools,
    "itertools": itertools,
    "json": json,
    "math": math,
    "re": re,
    "string": string,
    "typing": typing,
    "uuid": uuid,
}

#: Modules whose use indicates filesystem or OS access rather than pure data.
_IO_MODULES = frozenset({
    "glob",
    "io",
    "os",
    "pathlib",
    "shutil",
    "sqlite3",
    "subprocess",
    "tempfile",
})

#: JSON Schema keywords that distinguish a schema object from arbitrary JSON.
_SCHEMA_KEYWORDS = frozenset({
    "$defs",
    "$schema",
    "additionalProperties",
    "allOf",
    "anyOf",
    "definitions",
    "items",
    "oneOf",
    "properties",
    "required",
    "type",
})

#: Safe builtins exposed to isolated fixture execution.
_SAFE_BUILTIN_NAMES = (
    "AssertionError",
    "Exception",
    "IndexError",
    "KeyError",
    "RuntimeError",
    "StopIteration",
    "TypeError",
    "ValueError",
    "abs",
    "all",
    "any",
    "bool",
    "bytes",
    "chr",
    "dict",
    "divmod",
    "enumerate",
    "filter",
    "float",
    "frozenset",
    "int",
    "isinstance",
    "issubclass",
    "iter",
    "len",
    "list",
    "map",
    "max",
    "min",
    "next",
    "object",
    "ord",
    "pow",
    "range",
    "repr",
    "reversed",
    "round",
    "set",
    "slice",
    "sorted",
    "str",
    "sum",
    "tuple",
    "type",
    "zip",
)


class FixtureSchemaCheckError(RuntimeError):
    """A target schema or validator file could not be read or parsed as valid
    JSON Schema, so the check cannot run (ADR 0236)."""


class SpecFixtureSyntaxError(ValueError):
    """Section 10's Python test block did not parse as Python."""


class _IsolationBlocked(Exception):
    """Raised when a fixture attempts file I/O, target imports, or other
    non-isolated operations."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _BlockedProxy:
    """Stand-in bound to non-safe imported names inside an isolated fixture
    namespace so any use reports the exact isolation reason instead of
    importing target code or touching the filesystem."""

    def __init__(self, name: str, reason: str) -> None:
        object.__setattr__(self, "_name", name)
        object.__setattr__(self, "_reason", reason)

    def _boom(self) -> Any:
        raise _IsolationBlocked(object.__getattribute__(self, "_reason"))

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self._boom()

    def __getattr__(self, item: str) -> Any:
        return self._boom()

    def __getitem__(self, item: Any) -> Any:
        return self._boom()

    def __truediv__(self, other: Any) -> Any:
        return self._boom()

    def __rtruediv__(self, other: Any) -> Any:
        return self._boom()

    def __iter__(self) -> Any:
        return self._boom()


class _PytestStub:
    """Minimal pytest stand-in so `@pytest.fixture` definitions compile in
    isolation while any other pytest runtime attribute reports unchecked."""

    @staticmethod
    def fixture(func: Any = None, *args: Any, **kwargs: Any) -> Any:
        if callable(func):
            return func

        def decorator(inner: Any) -> Any:
            return inner

        return decorator

    def __getattr__(self, item: str) -> Any:
        raise _IsolationBlocked(f"uses pytest.{item}")


@dataclass(frozen=True)
class FixtureFailure:
    """One fixture value that failed a target JSON Schema, carrying every error."""

    fixture_name: str
    schema_path: str
    errors: tuple[str, ...]


@dataclass(frozen=True)
class UncheckedFixture:
    """One fixture that could not be called or checked in isolation."""

    fixture_name: str
    reason: str


@dataclass(frozen=True)
class FixtureSchemaReport:
    """Outcome of checking Section 10's Python fixtures against target schemas."""

    validated_count: int = 0
    failures: tuple[FixtureFailure, ...] = ()
    unchecked: tuple[UncheckedFixture, ...] = ()


@dataclass
class _VarOrigin:
    """Tracks a local variable bound to a module-level fixture in a test."""

    fixture_name: str
    call_args: tuple[Any, ...] = ()
    call_kwargs: dict[str, Any] = field(default_factory=dict)
    args_resolvable: bool = True
    unresolvable_reason: str = ""
    mutations: list[tuple[tuple[str | int, ...], Any]] = field(default_factory=list)
    had_deletion: bool = False


@dataclass(frozen=True)
class _ValidationUse:
    """One call site where a test passes a fixture value to a schema validator."""

    fixture_name: str
    schema_path: str
    call_args: tuple[Any, ...]
    call_kwargs: dict[str, Any]
    args_resolvable: bool
    unresolvable_reason: str
    mutations: tuple[tuple[tuple[str | int, ...], Any], ...]


@dataclass(frozen=True)
class _ValidatorBinding:
    """Static resolution of a target validator function to its schema file."""

    schema_path: str
    param_index: int = 0
    param_name: str | None = None


class _TreeReader:
    """Reads target files from the run's base branch, or disk when no base
    branch is set."""

    def __init__(self, repo_root: Path, base_branch: str) -> None:
        self.repo_root = repo_root
        self.ref = base_ref(repo_root, base_branch) if base_branch else ""

    def normalize(self, raw: str) -> str | None:
        cleaned = raw.replace("\\", "/").strip()
        if not cleaned or cleaned.startswith("/"):
            return None
        norm = posixpath.normpath(cleaned)
        if norm in ("", ".") or norm == ".." or norm.startswith("../"):
            return None
        return norm

    def exists(self, rel_path: str) -> bool:
        norm = self.normalize(rel_path)
        if not norm:
            return False
        if self.ref:
            return exists_on_base(self.repo_root, self.ref, norm)
        return (self.repo_root / norm).is_file()

    def read_text(self, rel_path: str) -> str:
        norm = self.normalize(rel_path)
        if not norm:
            return ""
        if self.ref:
            return read_from_base(self.repo_root, self.ref, norm)
        target = self.repo_root / norm
        if not target.is_file():
            return ""
        try:
            return target.read_text(encoding="utf-8")
        except OSError as exc:
            raise FixtureSchemaCheckError(
                f"cannot read {norm} in {self.repo_root}: {type(exc).__name__}: {exc}"
            ) from exc


def _is_json_value(value: Any) -> bool:
    if value is None or isinstance(value, (bool, int, float, str)):
        return True
    if isinstance(value, list):
        return all(_is_json_value(item) for item in value)
    if isinstance(value, dict):
        return all(isinstance(k, str) and _is_json_value(v) for k, v in value.items())
    return False


def _is_json_like(value: Any) -> bool:
    return isinstance(value, (dict, list)) and _is_json_value(value)


def _is_fixture_decorated(node: ast.FunctionDef) -> bool:
    for dec in node.decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        if isinstance(target, ast.Name) and target.id == "fixture":
            return True
        if isinstance(target, ast.Attribute) and target.attr == "fixture":
            return True
    return False


def _is_pytest_raises_expr(node: ast.expr) -> bool:
    if not isinstance(node, ast.Call):
        return False
    func = node.func
    if isinstance(func, ast.Name) and func.id == "raises":
        return True
    return (
        isinstance(func, ast.Attribute)
        and func.attr == "raises"
        and isinstance(func.value, ast.Name)
        and func.value.id == "pytest"
    )


def _eval_path_expr(
    node: ast.expr,
    path_env: dict[str, str],
    current_file: str,
    reader: _TreeReader,
) -> str | None:
    """Statically evaluate common Python path expressions to a POSIX relative path."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        if node.id == "__file__":
            return current_file
        return path_env.get(node.id)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        left = _eval_path_expr(node.left, path_env, current_file, reader)
        right = _eval_path_expr(node.right, path_env, current_file, reader)
        if left is not None and right is not None:
            return posixpath.normpath(posixpath.join(left, right))
        return None
    if isinstance(node, ast.Attribute):
        base = _eval_path_expr(node.value, path_env, current_file, reader)
        if base is None:
            return None
        if node.attr == "parent":
            parent = posixpath.dirname(base)
            return parent if parent else "."
        return None
    if isinstance(node, ast.Subscript):
        if (
            isinstance(node.value, ast.Attribute)
            and node.value.attr == "parents"
            and isinstance(node.slice, ast.Constant)
            and isinstance(node.slice.value, int)
            and node.slice.value >= 0
        ):
            base = _eval_path_expr(node.value.value, path_env, current_file, reader)
            if base is None:
                return None
            cur = base
            for _ in range(node.slice.value + 1):
                cur = posixpath.dirname(cur)
                if not cur:
                    cur = "."
            return cur
        return None
    if isinstance(node, ast.Call):
        func = node.func
        # Path(...) / pathlib.Path(...) / PurePosixPath(...)
        if (
            (isinstance(func, ast.Name) and func.id in ("Path", "PurePosixPath", "PurePath"))
            or (
                isinstance(func, ast.Attribute)
                and func.attr in ("Path", "PurePosixPath", "PurePath")
            )
        ):
            parts = [
                _eval_path_expr(arg, path_env, current_file, reader)
                for arg in node.args
            ]
            if parts and all(p is not None for p in parts):
                return posixpath.normpath(posixpath.join(*parts))  # type: ignore[arg-type]
            return None
        # expr.resolve() / expr.absolute()
        if isinstance(func, ast.Attribute) and func.attr in ("resolve", "absolute"):
            return _eval_path_expr(func.value, path_env, current_file, reader)
        # expr.joinpath(...)
        if isinstance(func, ast.Attribute) and func.attr == "joinpath":
            base = _eval_path_expr(func.value, path_env, current_file, reader)
            parts = [
                _eval_path_expr(arg, path_env, current_file, reader)
                for arg in node.args
            ]
            if base is not None and all(p is not None for p in parts):
                return posixpath.normpath(posixpath.join(base, *parts))  # type: ignore[arg-type]
            return None
        # os.path.dirname(x) / os.path.abspath(x) / os.path.normpath(x)
        if isinstance(func, ast.Attribute) and func.attr == "dirname" and len(node.args) == 1:
            inner = _eval_path_expr(node.args[0], path_env, current_file, reader)
            if inner is not None:
                parent = posixpath.dirname(inner)
                return parent if parent else "."
            return None
        if isinstance(func, ast.Attribute) and func.attr in ("abspath", "normpath") and len(node.args) == 1:
            inner = _eval_path_expr(node.args[0], path_env, current_file, reader)
            return posixpath.normpath(inner) if inner is not None else None
        # os.path.join(...)
        if isinstance(func, ast.Attribute) and func.attr == "join" and node.args:
            parts = [
                _eval_path_expr(arg, path_env, current_file, reader)
                for arg in node.args
            ]
            if all(p is not None for p in parts):
                return posixpath.normpath(posixpath.join(*parts))  # type: ignore[arg-type]
            return None
        # importlib.resources.files("pkg.sub")
        if (
            isinstance(func, ast.Attribute)
            and func.attr == "files"
            and len(node.args) == 1
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            mod_dir = node.args[0].value.replace(".", "/")
            if reader.exists(f"src/{mod_dir}/__init__.py"):
                return f"src/{mod_dir}"
            return mod_dir
    return None


def _extract_schema_path_from_load_expr(
    node: ast.expr,
    path_env: dict[str, str],
    schema_env: dict[str, str],
    file_handle_env: dict[str, str],
    current_file: str,
    reader: _TreeReader,
    helper_schemas: dict[str, str] | None = None,
) -> str | None:
    """Resolve an expression that produces a loaded JSON schema dict back to
    its repo-relative `.json` path."""
    if isinstance(node, ast.Name):
        return schema_env.get(node.id)
    if isinstance(node, ast.Call):
        func = node.func
        # json.loads(path.read_text(...)) or json.loads(open(path).read())
        if (
            (isinstance(func, ast.Attribute) and func.attr == "loads")
            or (isinstance(func, ast.Name) and func.id == "loads")
        ) and node.args:
            arg = node.args[0]
            if isinstance(arg, ast.Call) and isinstance(arg.func, ast.Attribute):
                if arg.func.attr in ("read_text", "read_bytes"):
                    return _eval_path_expr(arg.func.value, path_env, current_file, reader)
                if arg.func.attr == "read":
                    if isinstance(arg.func.value, ast.Call):
                        return _extract_open_path(arg.func.value, path_env, current_file, reader)
                    if isinstance(arg.func.value, ast.Name):
                        return file_handle_env.get(arg.func.value.id)
            if isinstance(arg, ast.Name):
                return file_handle_env.get(arg.id)
        # json.load(f) or json.load(open(path))
        if (
            (isinstance(func, ast.Attribute) and func.attr == "load")
            or (isinstance(func, ast.Name) and func.id == "load")
        ) and node.args:
            arg = node.args[0]
            if isinstance(arg, ast.Name):
                return file_handle_env.get(arg.id)
            if isinstance(arg, ast.Call):
                return _extract_open_path(arg, path_env, current_file, reader)
        # Helper function returning schema
        if helper_schemas and isinstance(func, ast.Name) and func.id in helper_schemas:
            return helper_schemas[func.id]
    return None


def _extract_open_path(
    call: ast.Call,
    path_env: dict[str, str],
    current_file: str,
    reader: _TreeReader,
) -> str | None:
    func = call.func
    if isinstance(func, ast.Name) and func.id == "open" and call.args:
        return _eval_path_expr(call.args[0], path_env, current_file, reader)
    if isinstance(func, ast.Attribute) and func.attr == "open":
        if isinstance(func.value, ast.Name) and func.value.id in ("io", "builtins") and call.args:
            return _eval_path_expr(call.args[0], path_env, current_file, reader)
        return _eval_path_expr(func.value, path_env, current_file, reader)
    return None


def _is_jsonschema_validator_ctor(func: ast.expr) -> bool:
    name = (
        func.id
        if isinstance(func, ast.Name)
        else func.attr
        if isinstance(func, ast.Attribute)
        else ""
    )
    return name.startswith("Draft") and name.endswith("Validator")


def _extract_validator_ctor_schema(
    node: ast.expr,
    path_env: dict[str, str],
    schema_env: dict[str, str],
    file_handle_env: dict[str, str],
    current_file: str,
    reader: _TreeReader,
    helper_schemas: dict[str, str] | None = None,
) -> str | None:
    """Resolve `Draft202012Validator(schema)` or `validator_for(schema)(schema)`
    to its schema file path."""
    if not isinstance(node, ast.Call):
        return None
    if _is_jsonschema_validator_ctor(node.func) and node.args:
        return _extract_schema_path_from_load_expr(
            node.args[0], path_env, schema_env, file_handle_env, current_file, reader, helper_schemas,
        )
    if (
        isinstance(node.func, ast.Call)
        and (
            (isinstance(node.func.func, ast.Name) and node.func.func.id == "validator_for")
            or (isinstance(node.func.func, ast.Attribute) and node.func.func.attr == "validator_for")
        )
        and node.args
    ):
        return _extract_schema_path_from_load_expr(
            node.args[0], path_env, schema_env, file_handle_env, current_file, reader, helper_schemas,
        )
    return None


def _collect_bindings(
    stmts: list[ast.stmt],
    path_env: dict[str, str],
    schema_env: dict[str, str],
    validator_env: dict[str, str],
    file_handle_env: dict[str, str],
    current_file: str,
    reader: _TreeReader,
    helper_schemas: dict[str, str] | None = None,
) -> None:
    """Populate path/schema/validator environments from statements in order."""
    for stmt in stmts:
        if isinstance(stmt, ast.Assign):
            targets = [t.id for t in stmt.targets if isinstance(t, ast.Name)]
            _record_assignment(
                targets, stmt.value, path_env, schema_env, validator_env,
                file_handle_env, current_file, reader, helper_schemas,
            )
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value:
            _record_assignment(
                [stmt.target.id], stmt.value, path_env, schema_env, validator_env,
                file_handle_env, current_file, reader, helper_schemas,
            )
        elif isinstance(stmt, ast.With):
            for item in stmt.items:
                if isinstance(item.context_expr, ast.Call) and isinstance(item.optional_vars, ast.Name):
                    opened = _extract_open_path(item.context_expr, path_env, current_file, reader)
                    if opened:
                        file_handle_env[item.optional_vars.id] = opened
            _collect_bindings(
                stmt.body, path_env, schema_env, validator_env,
                file_handle_env, current_file, reader, helper_schemas,
            )


def _record_assignment(
    names: list[str],
    value: ast.expr,
    path_env: dict[str, str],
    schema_env: dict[str, str],
    validator_env: dict[str, str],
    file_handle_env: dict[str, str],
    current_file: str,
    reader: _TreeReader,
    helper_schemas: dict[str, str] | None,
) -> None:
    if not names:
        return
    p = _eval_path_expr(value, path_env, current_file, reader)
    if p is not None:
        for name in names:
            path_env[name] = p
    s = _extract_schema_path_from_load_expr(
        value, path_env, schema_env, file_handle_env, current_file, reader, helper_schemas,
    )
    if s is not None:
        for name in names:
            schema_env[name] = s
    v = _extract_validator_ctor_schema(
        value, path_env, schema_env, file_handle_env, current_file, reader, helper_schemas,
    )
    if v is not None:
        for name in names:
            validator_env[name] = v
    # Track `text = path.read_text()` so `json.loads(text)` resolves too.
    if (
        isinstance(value, ast.Call)
        and isinstance(value.func, ast.Attribute)
        and value.func.attr in ("read_text", "read_bytes")
    ):
        src = _eval_path_expr(value.func.value, path_env, current_file, reader)
        if src is not None:
            for name in names:
                file_handle_env[name] = src


def _resolve_existing_schema_path(
    raw_path: str | None, current_file: str, reader: _TreeReader,
) -> str | None:
    """Confirm a candidate `.json` path exists on the base branch and holds a
    JSON Schema object."""
    if not raw_path:
        return None
    candidates: list[str] = [raw_path]
    if "/" not in raw_path and current_file:
        sibling = posixpath.join(posixpath.dirname(current_file), raw_path)
        candidates.append(sibling)
    for cand in candidates:
        norm = reader.normalize(cand)
        if not norm or not norm.endswith(".json"):
            continue
        if not reader.exists(norm):
            continue
        text = reader.read_text(norm)
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise FixtureSchemaCheckError(
                f"schema file {norm} is not valid JSON: {exc}"
            ) from exc
        if isinstance(data, dict) and (_SCHEMA_KEYWORDS & set(data.keys())):
            return norm
    return None


def _resolve_target_module_file(
    module_name: str, reader: _TreeReader, plan_code: dict[str, str],
) -> tuple[str, str] | None:
    """Return `(rel_path, source_text)` for a target Python module on the base
    branch (or in Section 6's `plan_code` when the module itself is new)."""
    if not module_name:
        return None
    rel_base = module_name.replace(".", "/")
    candidates = (
        f"{rel_base}.py",
        f"src/{rel_base}.py",
        f"{rel_base}/__init__.py",
        f"src/{rel_base}/__init__.py",
    )
    for cand in candidates:
        if reader.exists(cand):
            return cand, reader.read_text(cand)
    for cand in candidates:
        if cand in plan_code:
            return cand, plan_code[cand]
    return None


def _resolve_relative_module(current_file: str, module: str | None, level: int) -> str:
    """Resolve `from .sub import x` relative to `current_file`."""
    rel = current_file.removeprefix("src/")
    pkg_parts = rel.split("/")[:-1]
    up = max(0, level - 1)
    if up > len(pkg_parts):
        return ""
    base_parts = pkg_parts[: len(pkg_parts) - up] if up else pkg_parts
    if module:
        base_parts = [*base_parts, *module.split(".")]
    return ".".join(base_parts)


def _find_jsonschema_call_in_tree(
    node: ast.AST,
    path_env: dict[str, str],
    schema_env: dict[str, str],
    validator_env: dict[str, str],
    file_handle_env: dict[str, str],
    jsonschema_validate_names: set[str],
    jsonschema_module_names: set[str],
    current_file: str,
    reader: _TreeReader,
    helper_schemas: dict[str, str],
) -> tuple[str | None, ast.expr | None]:
    """Return `(raw_schema_path, instance_expr)` for a `jsonschema.validate` or
    `validator.validate`/`iter_errors` call inside `node`."""
    for sub in ast.walk(node):
        if not isinstance(sub, ast.Call):
            continue
        schema_raw, instance_expr = _match_direct_jsonschema_call(
            sub, path_env, schema_env, validator_env, file_handle_env,
            jsonschema_validate_names, jsonschema_module_names,
            current_file, reader, helper_schemas,
        )
        if schema_raw is not None:
            return schema_raw, instance_expr
    return None, None


def _match_direct_jsonschema_call(
    call: ast.Call,
    path_env: dict[str, str],
    schema_env: dict[str, str],
    validator_env: dict[str, str],
    file_handle_env: dict[str, str],
    jsonschema_validate_names: set[str],
    jsonschema_module_names: set[str],
    current_file: str,
    reader: _TreeReader,
    helper_schemas: dict[str, str] | None = None,
) -> tuple[str | None, ast.expr | None]:
    """If `call` is `jsonschema.validate(...)` or `validator.validate/iter_errors(...)`,
    return `(raw_schema_path, instance_expr)`."""
    func = call.func
    # 1. jsonschema.validate(instance, schema) or imported `validate(instance, schema)`
    is_js_validate = (
        (isinstance(func, ast.Name) and func.id in jsonschema_validate_names)
        or (
            isinstance(func, ast.Attribute)
            and func.attr == "validate"
            and isinstance(func.value, ast.Name)
            and func.value.id in jsonschema_module_names
        )
    )
    if is_js_validate:
        inst_expr: ast.expr | None = call.args[0] if len(call.args) >= 1 else None
        schema_expr: ast.expr | None = call.args[1] if len(call.args) >= 2 else None
        for kw in call.keywords:
            if kw.arg == "instance":
                inst_expr = kw.value
            elif kw.arg == "schema":
                schema_expr = kw.value
        if schema_expr is not None:
            schema_raw = _extract_schema_path_from_load_expr(
                schema_expr, path_env, schema_env, file_handle_env,
                current_file, reader, helper_schemas,
            )
            if schema_raw:
                return schema_raw, inst_expr

    # 2. validator.validate(instance) / validator.iter_errors(instance)
    if isinstance(func, ast.Attribute) and func.attr in ("validate", "iter_errors"):
        inst_expr = call.args[0] if call.args else None
        for kw in call.keywords:
            if kw.arg == "instance":
                inst_expr = kw.value
        if isinstance(func.value, ast.Name) and func.value.id in validator_env:
            return validator_env[func.value.id], inst_expr
        ctor_schema = _extract_validator_ctor_schema(
            func.value, path_env, schema_env, file_handle_env,
            current_file, reader, helper_schemas,
        )
        if ctor_schema:
            return ctor_schema, inst_expr

    return None, None


def _collect_jsonschema_imports(tree: ast.Module) -> tuple[set[str], set[str]]:
    validate_names: set[str] = set()
    module_names: set[str] = set()
    for stmt in tree.body:
        if isinstance(stmt, ast.Import):
            for alias in stmt.names:
                if alias.name == "jsonschema":
                    module_names.add(alias.asname or "jsonschema")
        elif isinstance(stmt, ast.ImportFrom) and stmt.module == "jsonschema":
            for alias in stmt.names:
                if alias.name == "validate":
                    validate_names.add(alias.asname or "validate")
    return validate_names, module_names


def _resolve_target_validator(
    module_name: str,
    symbol_name: str,
    reader: _TreeReader,
    plan_code: dict[str, str],
    cache: dict[tuple[str, str], _ValidatorBinding | None],
    depth: int = 0,
) -> _ValidatorBinding | None:
    """Statically inspect a target module on the base branch to see whether
    `symbol_name` validates its argument against a JSON Schema file."""
    key = (module_name, symbol_name)
    if key in cache:
        return cache[key]
    if depth > 3:
        return None
    cache[key] = None  # cycle guard

    found = _resolve_target_module_file(module_name, reader, plan_code)
    if found is None:
        return None
    rel_path, source = found
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        raise FixtureSchemaCheckError(
            f"target module {rel_path} does not parse as Python: {exc}"
        ) from exc

    # Follow re-export if symbol is imported rather than defined here.
    funcs: dict[str, ast.FunctionDef] = {
        stmt.name: stmt for stmt in tree.body if isinstance(stmt, ast.FunctionDef)
    }
    if symbol_name not in funcs:
        for stmt in tree.body:
            if isinstance(stmt, ast.ImportFrom):
                for alias in stmt.names:
                    bound = alias.asname or alias.name
                    if bound == symbol_name:
                        target_mod = (
                            _resolve_relative_module(rel_path, stmt.module, stmt.level)
                            if stmt.level
                            else (stmt.module or "")
                        )
                        resolved = _resolve_target_validator(
                            target_mod, alias.name, reader, plan_code, cache, depth + 1,
                        )
                        cache[key] = resolved
                        return resolved
        return None

    js_validate_names, js_mod_names = _collect_jsonschema_imports(tree)
    path_env: dict[str, str] = {}
    schema_env: dict[str, str] = {}
    validator_env: dict[str, str] = {}
    file_handle_env: dict[str, str] = {}
    _collect_bindings(
        tree.body, path_env, schema_env, validator_env,
        file_handle_env, rel_path, reader,
    )

    # Identify module-level helper functions that return a loaded schema dict.
    helper_schemas: dict[str, str] = {}
    for fname, fnode in funcs.items():
        if fname == symbol_name:
            continue
        f_paths = dict(path_env)
        f_schemas = dict(schema_env)
        f_validators = dict(validator_env)
        f_handles = dict(file_handle_env)
        _collect_bindings(
            fnode.body, f_paths, f_schemas, f_validators, f_handles, rel_path, reader,
        )
        for sub in ast.walk(fnode):
            if isinstance(sub, ast.Return) and sub.value is not None:
                ret_schema = _extract_schema_path_from_load_expr(
                    sub.value, f_paths, f_schemas, f_handles, rel_path, reader,
                )
                if ret_schema:
                    helper_schemas[fname] = ret_schema
                    break
                ret_val = _extract_validator_ctor_schema(
                    sub.value, f_paths, f_schemas, f_handles, rel_path, reader,
                )
                if ret_val:
                    helper_schemas[fname] = ret_val
                    break

    # Re-run top-level bindings so `VALIDATOR = load_validator()` resolves.
    _collect_bindings(
        tree.body, path_env, schema_env, validator_env,
        file_handle_env, rel_path, reader, helper_schemas,
    )
    for stmt in tree.body:
        if (
            isinstance(stmt, ast.Assign)
            and isinstance(stmt.value, ast.Call)
            and isinstance(stmt.value.func, ast.Name)
            and stmt.value.func.id in helper_schemas
        ):
            for t in stmt.targets:
                if isinstance(t, ast.Name):
                    validator_env.setdefault(t.id, helper_schemas[stmt.value.func.id])
                    schema_env.setdefault(t.id, helper_schemas[stmt.value.func.id])

    fn = funcs[symbol_name]
    local_paths = dict(path_env)
    local_schemas = dict(schema_env)
    local_validators = dict(validator_env)
    local_handles = dict(file_handle_env)
    _collect_bindings(
        fn.body, local_paths, local_schemas, local_validators,
        local_handles, rel_path, reader, helper_schemas,
    )
    for sub in ast.walk(fn):
        if (
            isinstance(sub, ast.Assign)
            and isinstance(sub.value, ast.Call)
            and isinstance(sub.value.func, ast.Name)
            and sub.value.func.id in helper_schemas
        ):
            for t in sub.targets:
                if isinstance(t, ast.Name):
                    local_validators.setdefault(t.id, helper_schemas[sub.value.func.id])
                    local_schemas.setdefault(t.id, helper_schemas[sub.value.func.id])

    raw_schema, inst_expr = _find_jsonschema_call_in_tree(
        fn, local_paths, local_schemas, local_validators, local_handles,
        js_validate_names, js_mod_names, rel_path, reader, helper_schemas,
    )
    if raw_schema is None:
        # Check whether `fn` delegates to another same-module helper validator.
        for sub in ast.walk(fn):
            if isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name):
                callee = sub.func.id
                if callee in funcs and callee != symbol_name:
                    delegated = _resolve_target_validator(
                        module_name, callee, reader, plan_code, cache, depth + 1,
                    )
                    if delegated is not None:
                        raw_schema = delegated.schema_path
                        if sub.args and isinstance(sub.args[0], ast.Name):
                            inst_expr = sub.args[0]
                        break

    schema_path = _resolve_existing_schema_path(raw_schema, rel_path, reader)
    if schema_path is None:
        return None

    param_names = [arg.arg for arg in fn.args.args]
    param_index = 0
    param_name: str | None = param_names[0] if param_names else None
    if isinstance(inst_expr, ast.Name) and inst_expr.id in param_names:
        param_index = param_names.index(inst_expr.id)
        param_name = inst_expr.id

    binding = _ValidatorBinding(
        schema_path=schema_path, param_index=param_index, param_name=param_name,
    )
    cache[key] = binding
    return binding


def _is_literal_expr(node: ast.expr) -> bool:
    """Whether `node` is a Python literal expression `ast.literal_eval` accepts."""
    if isinstance(node, ast.Constant):
        return True
    if (
        isinstance(node, ast.UnaryOp)
        and isinstance(node.op, (ast.UAdd, ast.USub))
        and isinstance(node.operand, ast.Constant)
        and isinstance(node.operand.value, (int, float, complex))
        and not isinstance(node.operand.value, bool)
    ):
        return True
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return all(_is_literal_expr(elt) for elt in node.elts)
    if isinstance(node, ast.Dict):
        return all(
            k is not None and _is_literal_expr(k) and _is_literal_expr(v)
            for k, v in zip(node.keys, node.values, strict=True)
        )
    return False


def _eval_literal(node: ast.expr) -> tuple[bool, Any]:
    if not _is_literal_expr(node):
        return False, None
    return True, ast.literal_eval(node)


def _extract_subscript_chain(target: ast.expr) -> tuple[str | None, tuple[str | int, ...] | None]:
    """Turn `pack["scoring"]["metrics"]` into `("pack", ("scoring", "metrics"))`."""
    keys: list[str | int] = []
    cur = target
    while isinstance(cur, ast.Subscript):
        ok, key = _eval_literal(cur.slice)
        if not ok or not isinstance(key, (str, int)):
            return None, None
        keys.append(key)
        cur = cur.value
    if isinstance(cur, ast.Name) and keys:
        keys.reverse()
        return cur.id, tuple(keys)
    return None, None


def _fixture_call_origin(
    expr: ast.expr,
    module_fixtures: dict[str, ast.FunctionDef],
    var_origins: dict[str, _VarOrigin],
) -> _VarOrigin | None:
    """Resolve an expression passed to a validator back to a module-level fixture."""
    if isinstance(expr, ast.Name):
        origin = var_origins.get(expr.id)
        if origin is not None and not origin.had_deletion:
            return origin
        return None
    if isinstance(expr, ast.Call):
        func = expr.func
        # Direct call: _minimal_pack(...)
        if isinstance(func, ast.Name) and func.id in module_fixtures:
            args: list[Any] = []
            kwargs: dict[str, Any] = {}
            resolvable = True
            reason = ""
            for arg in expr.args:
                if isinstance(arg, ast.Starred):
                    resolvable = False
                    reason = "uses starred call arguments"
                    break
                ok, val = _eval_literal(arg)
                if not ok:
                    resolvable = False
                    reason = "called with non-literal argument(s)"
                    break
                args.append(val)
            if resolvable:
                for kw in expr.keywords:
                    if kw.arg is None:
                        resolvable = False
                        reason = "uses **kwargs call arguments"
                        break
                    ok, val = _eval_literal(kw.value)
                    if not ok:
                        resolvable = False
                        reason = f"called with non-literal keyword `{kw.arg}`"
                        break
                    kwargs[kw.arg] = val
            return _VarOrigin(
                fixture_name=func.id,
                call_args=tuple(args),
                call_kwargs=kwargs,
                args_resolvable=resolvable,
                unresolvable_reason=reason,
            )
        # copy.deepcopy(x) / dict(x) / list(x) / x.copy()
        if (
            (isinstance(func, ast.Attribute) and func.attr == "deepcopy" and len(expr.args) == 1)
            or (isinstance(func, ast.Name) and func.id in ("deepcopy", "dict", "list") and len(expr.args) == 1)
        ):
            inner = _fixture_call_origin(expr.args[0], module_fixtures, var_origins)
            if inner is not None:
                return _VarOrigin(
                    fixture_name=inner.fixture_name,
                    call_args=inner.call_args,
                    call_kwargs=dict(inner.call_kwargs),
                    args_resolvable=inner.args_resolvable,
                    unresolvable_reason=inner.unresolvable_reason,
                    mutations=list(inner.mutations),
                    had_deletion=inner.had_deletion,
                )
        if isinstance(func, ast.Attribute) and func.attr == "copy" and not expr.args:
            inner = _fixture_call_origin(func.value, module_fixtures, var_origins)
            if inner is not None:
                return _VarOrigin(
                    fixture_name=inner.fixture_name,
                    call_args=inner.call_args,
                    call_kwargs=dict(inner.call_kwargs),
                    args_resolvable=inner.args_resolvable,
                    unresolvable_reason=inner.unresolvable_reason,
                    mutations=list(inner.mutations),
                    had_deletion=inner.had_deletion,
                )
    return None


def _collect_test_block_imports(tree: ast.Module) -> tuple[dict[str, tuple[str, str]], dict[str, str]]:
    """Return `(symbol_imports, module_imports)` for non-stdlib imports."""
    symbol_imports: dict[str, tuple[str, str]] = {}
    module_imports: dict[str, str] = {}
    for stmt in tree.body:
        if isinstance(stmt, ast.Import):
            for alias in stmt.names:
                module_imports[alias.asname or alias.name] = alias.name
        elif isinstance(stmt, ast.ImportFrom) and stmt.module and stmt.level == 0:
            for alias in stmt.names:
                if alias.name == "*":
                    continue
                symbol_imports[alias.asname or alias.name] = (stmt.module, alias.name)
    return symbol_imports, module_imports


def _find_fixture_validations(
    tree: ast.Module,
    reader: _TreeReader,
    plan_code: dict[str, str],
) -> list[_ValidationUse]:
    """Find every non-`pytest.raises` validator call in Section 10's tests
    that receives a value from a module-level fixture function."""
    module_fixtures: dict[str, ast.FunctionDef] = {
        stmt.name: stmt
        for stmt in tree.body
        if isinstance(stmt, ast.FunctionDef) and not stmt.name.startswith("test_")
    }
    if not module_fixtures:
        return []

    decorated_fixtures = {
        name for name, fn in module_fixtures.items() if _is_fixture_decorated(fn)
    }
    js_validate_names, js_mod_names = _collect_jsonschema_imports(tree)
    symbol_imports, module_imports = _collect_test_block_imports(tree)

    top_paths: dict[str, str] = {}
    top_schemas: dict[str, str] = {}
    top_validators: dict[str, str] = {}
    top_handles: dict[str, str] = {}
    _collect_bindings(
        tree.body, top_paths, top_schemas, top_validators,
        top_handles, "tests/spec_test.py", reader,
    )

    validator_cache: dict[tuple[str, str], _ValidatorBinding | None] = {}
    uses: list[_ValidationUse] = []

    def inspect_call(
        call: ast.Call,
        var_origins: dict[str, _VarOrigin],
        local_paths: dict[str, str],
        local_schemas: dict[str, str],
        local_validators: dict[str, str],
        local_handles: dict[str, str],
    ) -> None:
        # 1. Direct jsonschema.validate / validator.validate / iter_errors
        raw_schema, inst_expr = _match_direct_jsonschema_call(
            call, local_paths, local_schemas, local_validators, local_handles,
            js_validate_names, js_mod_names, "tests/spec_test.py", reader,
        )
        if raw_schema is not None and inst_expr is not None:
            schema_path = _resolve_existing_schema_path(raw_schema, "tests/spec_test.py", reader)
            if schema_path is not None:
                origin = _fixture_call_origin(inst_expr, module_fixtures, var_origins)
                if origin is not None:
                    uses.append(
                        _ValidationUse(
                            fixture_name=origin.fixture_name,
                            schema_path=schema_path,
                            call_args=origin.call_args,
                            call_kwargs=dict(origin.call_kwargs),
                            args_resolvable=origin.args_resolvable,
                            unresolvable_reason=origin.unresolvable_reason,
                            mutations=tuple(origin.mutations),
                        )
                    )
                return

        # 2. Target validator function call
        target_mod = ""
        target_sym = ""
        if isinstance(call.func, ast.Name) and call.func.id in symbol_imports:
            target_mod, target_sym = symbol_imports[call.func.id]
        elif isinstance(call.func, ast.Attribute):
            dotted = _dotted_name(call.func.value)
            if dotted:
                if dotted in module_imports:
                    target_mod = module_imports[dotted]
                    target_sym = call.func.attr
                elif dotted in symbol_imports:
                    mod, sym = symbol_imports[dotted]
                    target_mod = f"{mod}.{sym}"
                    target_sym = call.func.attr
                else:
                    head, _, rest = dotted.partition(".")
                    if head in module_imports and rest:
                        target_mod = f"{module_imports[head]}.{rest}"
                        target_sym = call.func.attr

        if not target_mod or target_mod in _SAFE_STDLIB_MODULES or target_mod == "jsonschema":
            return

        binding = _resolve_target_validator(
            target_mod, target_sym, reader, plan_code, validator_cache,
        )
        if binding is None:
            return

        arg_expr: ast.expr | None = None
        if binding.param_index < len(call.args):
            arg_expr = call.args[binding.param_index]
        if arg_expr is None and binding.param_name:
            for kw in call.keywords:
                if kw.arg == binding.param_name:
                    arg_expr = kw.value
                    break
        if arg_expr is None:
            return
        origin = _fixture_call_origin(arg_expr, module_fixtures, var_origins)
        if origin is None:
            return
        uses.append(
            _ValidationUse(
                fixture_name=origin.fixture_name,
                schema_path=binding.schema_path,
                call_args=origin.call_args,
                call_kwargs=dict(origin.call_kwargs),
                args_resolvable=origin.args_resolvable,
                unresolvable_reason=origin.unresolvable_reason,
                mutations=tuple(origin.mutations),
            )
        )

    def walk_stmts(
        stmts: list[ast.stmt],
        var_origins: dict[str, _VarOrigin],
        local_paths: dict[str, str],
        local_schemas: dict[str, str],
        local_validators: dict[str, str],
        local_handles: dict[str, str],
        in_raises: bool,
    ) -> None:
        for stmt in stmts:
            if isinstance(stmt, ast.Assign):
                targets = [t.id for t in stmt.targets if isinstance(t, ast.Name)]
                _record_assignment(
                    targets, stmt.value, local_paths, local_schemas, local_validators,
                    local_handles, "tests/spec_test.py", reader, None,
                )
                origin = _fixture_call_origin(stmt.value, module_fixtures, var_origins)
                for target in stmt.targets:
                    if isinstance(target, ast.Name):
                        if origin is not None:
                            var_origins[target.id] = _VarOrigin(
                                fixture_name=origin.fixture_name,
                                call_args=origin.call_args,
                                call_kwargs=dict(origin.call_kwargs),
                                args_resolvable=origin.args_resolvable,
                                unresolvable_reason=origin.unresolvable_reason,
                                mutations=list(origin.mutations),
                                had_deletion=origin.had_deletion,
                            )
                        else:
                            var_origins.pop(target.id, None)
                    elif isinstance(target, ast.Subscript):
                        var_name, keys = _extract_subscript_chain(target)
                        if var_name and keys and var_name in var_origins:
                            ok, val = _eval_literal(stmt.value)
                            if ok:
                                var_origins[var_name].mutations.append((keys, val))
                if not in_raises:
                    for sub in ast.walk(stmt.value):
                        if isinstance(sub, ast.Call):
                            inspect_call(
                                sub, var_origins, local_paths, local_schemas,
                                local_validators, local_handles,
                            )
            elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
                if isinstance(stmt.target, ast.Name):
                    _record_assignment(
                        [stmt.target.id], stmt.value, local_paths, local_schemas,
                        local_validators, local_handles, "tests/spec_test.py", reader, None,
                    )
                    origin = _fixture_call_origin(stmt.value, module_fixtures, var_origins)
                    if origin is not None:
                        var_origins[stmt.target.id] = origin
                    else:
                        var_origins.pop(stmt.target.id, None)
                if not in_raises:
                    for sub in ast.walk(stmt.value):
                        if isinstance(sub, ast.Call):
                            inspect_call(
                                sub, var_origins, local_paths, local_schemas,
                                local_validators, local_handles,
                            )
            elif isinstance(stmt, ast.Delete):
                for target in stmt.targets:
                    var_name, _keys = _extract_subscript_chain(target)
                    if var_name and var_name in var_origins:
                        var_origins[var_name].had_deletion = True
            elif isinstance(stmt, ast.Expr):
                # Track `pack.pop(...)` / `pack.clear()` as mutations that delete keys.
                if (
                    isinstance(stmt.value, ast.Call)
                    and isinstance(stmt.value.func, ast.Attribute)
                    and stmt.value.func.attr in ("pop", "clear")
                ):
                    root_var = _root_var_name(stmt.value.func.value)
                    if root_var and root_var in var_origins:
                        var_origins[root_var].had_deletion = True
                # Track `p.write_text(json.dumps(pack))` -> `var_origins[p]`
                if (
                    isinstance(stmt.value, ast.Call)
                    and isinstance(stmt.value.func, ast.Attribute)
                    and stmt.value.func.attr == "write_text"
                    and isinstance(stmt.value.func.value, ast.Name)
                    and stmt.value.args
                ):
                    dumped = _extract_json_dumps_arg(stmt.value.args[0])
                    if dumped is not None:
                        origin = _fixture_call_origin(dumped, module_fixtures, var_origins)
                        if origin is not None:
                            var_origins[stmt.value.func.value.id] = origin
                if not in_raises:
                    for sub in ast.walk(stmt.value):
                        if isinstance(sub, ast.Call):
                            inspect_call(
                                sub, var_origins, local_paths, local_schemas,
                                local_validators, local_handles,
                            )
            elif isinstance(stmt, ast.With):
                raises_here = in_raises or any(
                    _is_pytest_raises_expr(item.context_expr) for item in stmt.items
                )
                for item in stmt.items:
                    if isinstance(item.context_expr, ast.Call) and isinstance(item.optional_vars, ast.Name):
                        opened = _extract_open_path(
                            item.context_expr, local_paths, "tests/spec_test.py", reader,
                        )
                        if opened:
                            local_handles[item.optional_vars.id] = opened
                walk_stmts(
                    stmt.body, var_origins, local_paths, local_schemas,
                    local_validators, local_handles, raises_here,
                )
            elif isinstance(stmt, ast.If):
                walk_stmts(
                    stmt.body, dict(var_origins), dict(local_paths), dict(local_schemas),
                    dict(local_validators), dict(local_handles), in_raises,
                )
                walk_stmts(
                    stmt.orelse, dict(var_origins), dict(local_paths), dict(local_schemas),
                    dict(local_validators), dict(local_handles), in_raises,
                )
            elif isinstance(stmt, (ast.For, ast.AsyncFor)):
                walk_stmts(
                    stmt.body, var_origins, local_paths, local_schemas,
                    local_validators, local_handles, in_raises,
                )
            elif isinstance(stmt, ast.Try):
                walk_stmts(
                    stmt.body, var_origins, local_paths, local_schemas,
                    local_validators, local_handles, in_raises,
                )
                for handler in stmt.handlers:
                    walk_stmts(
                        handler.body, var_origins, local_paths, local_schemas,
                        local_validators, local_handles, in_raises,
                    )
                walk_stmts(
                    stmt.finalbody, var_origins, local_paths, local_schemas,
                    local_validators, local_handles, in_raises,
                )
            elif isinstance(stmt, (ast.Assert, ast.Return)) and not in_raises:
                expr = stmt.test if isinstance(stmt, ast.Assert) else stmt.value
                if expr is not None:
                    for sub in ast.walk(expr):
                        if isinstance(sub, ast.Call):
                            inspect_call(
                                sub, var_origins, local_paths, local_schemas,
                                local_validators, local_handles,
                            )

    for stmt in tree.body:
        if not isinstance(stmt, ast.FunctionDef) or not stmt.name.startswith("test_"):
            continue
        var_origins: dict[str, _VarOrigin] = {
            arg.arg: _VarOrigin(fixture_name=arg.arg)
            for arg in stmt.args.args
            if arg.arg in decorated_fixtures
        }
        walk_stmts(
            stmt.body,
            var_origins,
            dict(top_paths),
            dict(top_schemas),
            dict(top_validators),
            dict(top_handles),
            in_raises=False,
        )

    return uses


def _dotted_name(expr: ast.expr) -> str | None:
    parts: list[str] = []
    cur = expr
    while isinstance(cur, ast.Attribute):
        parts.append(cur.attr)
        cur = cur.value
    if isinstance(cur, ast.Name):
        parts.append(cur.id)
        parts.reverse()
        return ".".join(parts)
    return None


def _root_var_name(expr: ast.expr) -> str | None:
    cur = expr
    while isinstance(cur, ast.Subscript):
        cur = cur.value
    return cur.id if isinstance(cur, ast.Name) else None


def _extract_json_dumps_arg(expr: ast.expr) -> ast.expr | None:
    if (
        isinstance(expr, ast.Call)
        and isinstance(expr.func, ast.Attribute)
        and expr.func.attr == "dumps"
        and expr.args
    ):
        return expr.args[0]
    if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name) and expr.func.id == "dumps" and expr.args:
        return expr.args[0]
    return None


_BIN_OPS: dict[type[ast.operator], Any] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
    ast.BitOr: operator.or_,
    ast.BitAnd: operator.and_,
    ast.BitXor: operator.xor,
    ast.LShift: operator.lshift,
    ast.RShift: operator.rshift,
}

_UNARY_OPS: dict[type[ast.unaryop], Any] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
    ast.Not: operator.not_,
    ast.Invert: operator.invert,
}

_CMP_OPS: dict[type[ast.cmpop], Any] = {
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.Is: operator.is_,
    ast.IsNot: operator.is_not,
    ast.In: lambda a, b: a in b,
    ast.NotIn: lambda a, b: a not in b,
}


class _FixtureEvaluator:
    """Bounded AST interpreter for isolated module-level fixture functions.

    Evaluates pure data-constructing Python fixtures with zero `exec`/`eval`,
    no target code imported, no filesystem/OS access, and a strict step budget.
    Any blocked operation raises `_IsolationBlocked` with the exact reason so
    the fixture is named as unchecked rather than passed silently (#4691 R3).
    """

    MAX_STEPS = 5000
    MAX_DEPTH = 20

    def __init__(self, tree: ast.Module) -> None:
        self._steps = 0
        self._depth = 0
        self._globals: dict[str, Any] = {}
        self._const_exprs: dict[str, ast.expr] = {}
        self._resolving_consts: set[str] = set()
        self._functions: dict[str, ast.FunctionDef] = {}
        self._builtins: dict[str, Any] = {
            name: getattr(builtins, name) for name in _SAFE_BUILTIN_NAMES
        }
        self._builtins["open"] = _BlockedProxy("open", "opens a file")
        self._load_module(tree)

    def _tick(self) -> None:
        self._steps += 1
        if self._steps > self.MAX_STEPS:
            raise _IsolationBlocked("exceeded isolated evaluation step limit")

    def _bind_import(self, stmt: ast.Import | ast.ImportFrom, env: dict[str, Any]) -> None:
        if isinstance(stmt, ast.Import):
            for alias in stmt.names:
                bound = alias.asname or alias.name.split(".", 1)[0]
                root = alias.name.split(".", 1)[0]
                if root in _SAFE_STDLIB_MODULES:
                    env[bound] = _SAFE_STDLIB_MODULES[root]
                elif root == "pytest":
                    env[bound] = _PytestStub()
                elif root in _IO_MODULES:
                    env[bound] = _BlockedProxy(bound, f"uses `{alias.name}` (reads files/OS)")
                else:
                    env[bound] = _BlockedProxy(
                        bound, f"imports target/external code `{alias.name}`",
                    )
        else:
            mod = stmt.module or ""
            root = mod.split(".", 1)[0]
            for alias in stmt.names:
                if alias.name == "*":
                    continue
                bound = alias.asname or alias.name
                if stmt.level == 0 and root in _SAFE_STDLIB_MODULES:
                    mod_obj = _SAFE_STDLIB_MODULES[root]
                    if hasattr(mod_obj, alias.name):
                        env[bound] = getattr(mod_obj, alias.name)
                    else:
                        env[bound] = _BlockedProxy(bound, f"uses unknown `{mod}.{alias.name}`")
                elif stmt.level == 0 and root == "pytest":
                    if alias.name == "fixture":
                        env[bound] = _PytestStub.fixture
                    else:
                        env[bound] = _BlockedProxy(bound, f"uses `pytest.{alias.name}`")
                elif stmt.level == 0 and root in _IO_MODULES:
                    env[bound] = _BlockedProxy(
                        bound, f"uses `{mod}.{alias.name}` (reads files/OS)",
                    )
                else:
                    env[bound] = _BlockedProxy(
                        bound, f"imports target/external code `{mod}.{alias.name}`",
                    )

    def _load_module(self, tree: ast.Module) -> None:
        for stmt in tree.body:
            if isinstance(stmt, (ast.Import, ast.ImportFrom)):
                self._bind_import(stmt, self._globals)
            elif isinstance(stmt, ast.FunctionDef) and not stmt.name.startswith("test_"):
                self._functions[stmt.name] = stmt
            elif isinstance(stmt, ast.Assign):
                for target in stmt.targets:
                    if isinstance(target, ast.Name):
                        self._const_exprs[target.id] = stmt.value
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value is not None:
                self._const_exprs[stmt.target.id] = stmt.value

    def call_function(
        self,
        fn_node: ast.FunctionDef,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
    ) -> Any:
        self._depth += 1
        if self._depth > self.MAX_DEPTH:
            raise _IsolationBlocked("exceeded recursion limit in isolation")
        try:
            local_env = self._bind_arguments(fn_node, args, kwargs)
            for stmt in fn_node.body:
                returned, value = self._exec_stmt(stmt, local_env)
                if returned:
                    return value
            return None
        finally:
            self._depth -= 1

    def _bind_arguments(
        self,
        fn_node: ast.FunctionDef,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
    ) -> dict[str, Any]:
        spec = fn_node.args
        pos_params = [a.arg for a in (*spec.posonlyargs, *spec.args)]
        defaults_offset = len(pos_params) - len(spec.defaults)
        bound: dict[str, Any] = {}
        remaining_kwargs = dict(kwargs)

        if len(args) > len(pos_params) and spec.vararg is None:
            raise _IsolationBlocked(
                f"received {len(args)} positional arg(s), expected at most {len(pos_params)}"
            )

        for idx, param in enumerate(pos_params):
            if idx < len(args):
                bound[param] = args[idx]
            elif param in remaining_kwargs:
                bound[param] = remaining_kwargs.pop(param)
            elif idx >= defaults_offset:
                default_node = spec.defaults[idx - defaults_offset]
                bound[param] = self._eval_expr(default_node, self._globals)
            else:
                raise _IsolationBlocked(f"requires parameter `{param}` unavailable in isolation")

        if spec.vararg is not None:
            bound[spec.vararg.arg] = args[len(pos_params) :]

        for kw_arg, kw_default in zip(spec.kwonlyargs, spec.kw_defaults, strict=True):
            if kw_arg.arg in remaining_kwargs:
                bound[kw_arg.arg] = remaining_kwargs.pop(kw_arg.arg)
            elif kw_default is not None:
                bound[kw_arg.arg] = self._eval_expr(kw_default, self._globals)
            else:
                raise _IsolationBlocked(
                    f"requires keyword parameter `{kw_arg.arg}` unavailable in isolation"
                )

        if spec.kwarg is not None:
            bound[spec.kwarg.arg] = remaining_kwargs
        elif remaining_kwargs:
            unexpected = ", ".join(sorted(remaining_kwargs))
            raise _IsolationBlocked(f"received unexpected keyword argument(s): {unexpected}")

        return bound

    def _lookup(self, name: str, env: dict[str, Any]) -> Any:
        if name in env:
            val = env[name]
        elif name in self._globals:
            val = self._globals[name]
        elif name in self._const_exprs:
            if name in self._resolving_consts:
                raise _IsolationBlocked(f"has cyclic global definition `{name}`")
            self._resolving_consts.add(name)
            try:
                val = self._eval_expr(self._const_exprs[name], self._globals)
            finally:
                self._resolving_consts.discard(name)
            self._globals[name] = val
        elif name in self._functions:
            val = self._functions[name]
        elif name in self._builtins:
            val = self._builtins[name]
        else:
            raise _IsolationBlocked(f"references undefined name `{name}`")
        if isinstance(val, _BlockedProxy):
            raise _IsolationBlocked(object.__getattribute__(val, "_reason"))
        return val

    def _assign_target(self, target: ast.expr, value: Any, env: dict[str, Any]) -> None:
        if isinstance(target, ast.Name):
            env[target.id] = value
        elif isinstance(target, (ast.Tuple, ast.List)):
            items = list(value)
            if len(items) != len(target.elts):
                raise ValueError(f"cannot unpack {len(items)} values into {len(target.elts)}")
            for elt, item in zip(target.elts, items, strict=True):
                self._assign_target(elt, item, env)
        elif isinstance(target, ast.Subscript):
            container = self._eval_expr(target.value, env)
            key = self._eval_expr(target.slice, env)
            container[key] = value
        else:
            raise _IsolationBlocked(f"uses unsupported assignment target `{type(target).__name__}`")

    def _exec_stmt(self, stmt: ast.stmt, env: dict[str, Any]) -> tuple[bool, Any]:
        self._tick()
        if isinstance(stmt, ast.Pass):
            return False, None
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            mod_name = (
                stmt.names[0].name
                if isinstance(stmt, ast.Import)
                else (stmt.module or "")
            )
            root = mod_name.split(".", 1)[0]
            if isinstance(stmt, ast.ImportFrom) and stmt.level:
                raise _IsolationBlocked(f"uses relative import `{mod_name}`")
            if root in _SAFE_STDLIB_MODULES:
                self._bind_import(stmt, env)
                return False, None
            if root in _IO_MODULES:
                raise _IsolationBlocked(f"imports filesystem/OS module `{mod_name}`")
            raise _IsolationBlocked(f"imports target/external code `{mod_name}`")
        if isinstance(stmt, ast.Assign):
            val = self._eval_expr(stmt.value, env)
            for target in stmt.targets:
                self._assign_target(target, val, env)
            return False, None
        if isinstance(stmt, ast.AnnAssign):
            if stmt.value is not None:
                val = self._eval_expr(stmt.value, env)
                self._assign_target(stmt.target, val, env)
            return False, None
        if isinstance(stmt, ast.AugAssign):
            cur = self._eval_expr(stmt.target, env)
            rhs = self._eval_expr(stmt.value, env)
            op_fn = _BIN_OPS.get(type(stmt.op))
            if op_fn is None:
                raise _IsolationBlocked(f"uses unsupported operator `{type(stmt.op).__name__}`")
            self._assign_target(stmt.target, op_fn(cur, rhs), env)
            return False, None
        if isinstance(stmt, ast.Delete):
            for target in stmt.targets:
                if isinstance(target, ast.Subscript):
                    container = self._eval_expr(target.value, env)
                    key = self._eval_expr(target.slice, env)
                    del container[key]
                elif isinstance(target, ast.Name):
                    env.pop(target.id, None)
                else:
                    raise _IsolationBlocked("uses unsupported delete target")
            return False, None
        if isinstance(stmt, ast.Return):
            val = self._eval_expr(stmt.value, env) if stmt.value is not None else None
            return True, val
        if isinstance(stmt, ast.Expr):
            if isinstance(stmt.value, ast.Yield):
                val = (
                    self._eval_expr(stmt.value.value, env)
                    if stmt.value.value is not None
                    else None
                )
                return True, val
            self._eval_expr(stmt.value, env)
            return False, None
        if isinstance(stmt, ast.If):
            branch = stmt.body if self._eval_expr(stmt.test, env) else stmt.orelse
            for inner in branch:
                returned, val = self._exec_stmt(inner, env)
                if returned:
                    return True, val
            return False, None
        if isinstance(stmt, ast.For):
            iterable = self._eval_expr(stmt.iter, env)
            for item in iterable:
                self._tick()
                self._assign_target(stmt.target, item, env)
                for inner in stmt.body:
                    returned, val = self._exec_stmt(inner, env)
                    if returned:
                        return True, val
            return False, None
        if isinstance(stmt, ast.While):
            while self._eval_expr(stmt.test, env):
                self._tick()
                for inner in stmt.body:
                    returned, val = self._exec_stmt(inner, env)
                    if returned:
                        return True, val
            return False, None
        if isinstance(stmt, ast.With):
            for item in stmt.items:
                # Evaluating the context expr triggers `_BlockedProxy` for open()/Path.open().
                self._eval_expr(item.context_expr, env)
            raise _IsolationBlocked("uses a `with` context manager unavailable in isolation")
        raise _IsolationBlocked(f"uses `{type(stmt).__name__}` unsupported in isolation")

    def _eval_expr(self, expr: ast.expr, env: dict[str, Any]) -> Any:
        self._tick()
        if isinstance(expr, ast.Constant):
            return expr.value
        if isinstance(expr, ast.Name):
            return self._lookup(expr.id, env)
        if isinstance(expr, ast.List):
            out: list[Any] = []
            for elt in expr.elts:
                if isinstance(elt, ast.Starred):
                    out.extend(self._eval_expr(elt.value, env))
                else:
                    out.append(self._eval_expr(elt, env))
            return out
        if isinstance(expr, ast.Tuple):
            out_t: list[Any] = []
            for elt in expr.elts:
                if isinstance(elt, ast.Starred):
                    out_t.extend(self._eval_expr(elt.value, env))
                else:
                    out_t.append(self._eval_expr(elt, env))
            return tuple(out_t)
        if isinstance(expr, ast.Set):
            out_s: set[Any] = set()
            for elt in expr.elts:
                if isinstance(elt, ast.Starred):
                    out_s.update(self._eval_expr(elt.value, env))
                else:
                    out_s.add(self._eval_expr(elt, env))
            return out_s
        if isinstance(expr, ast.Dict):
            out_d: dict[Any, Any] = {}
            for k_node, v_node in zip(expr.keys, expr.values, strict=True):
                if k_node is None:
                    mapping = self._eval_expr(v_node, env)
                    out_d.update(mapping)
                else:
                    out_d[self._eval_expr(k_node, env)] = self._eval_expr(v_node, env)
            return out_d
        if isinstance(expr, ast.JoinedStr):
            parts = []
            for part in expr.values:
                if isinstance(part, ast.Constant):
                    parts.append(str(part.value))
                elif isinstance(part, ast.FormattedValue):
                    val = self._eval_expr(part.value, env)
                    if part.conversion == 115:
                        val = str(val)
                    elif part.conversion == 114:
                        val = repr(val)
                    elif part.conversion == 97:
                        val = ascii(val)
                    spec_str = (
                        self._eval_expr(part.format_spec, env)
                        if part.format_spec is not None
                        else ""
                    )
                    parts.append(format(val, spec_str))
            return "".join(parts)
        if isinstance(expr, ast.UnaryOp):
            op_fn = _UNARY_OPS.get(type(expr.op))
            if op_fn is None:
                raise _IsolationBlocked(f"uses unsupported unary op `{type(expr.op).__name__}`")
            return op_fn(self._eval_expr(expr.operand, env))
        if isinstance(expr, ast.BinOp):
            op_fn = _BIN_OPS.get(type(expr.op))
            if op_fn is None:
                raise _IsolationBlocked(f"uses unsupported binary op `{type(expr.op).__name__}`")
            return op_fn(self._eval_expr(expr.left, env), self._eval_expr(expr.right, env))
        if isinstance(expr, ast.BoolOp):
            if isinstance(expr.op, ast.And):
                val = True
                for item in expr.values:
                    val = self._eval_expr(item, env)
                    if not val:
                        return val
                return val
            val = False
            for item in expr.values:
                val = self._eval_expr(item, env)
                if val:
                    return val
            return val
        if isinstance(expr, ast.Compare):
            left = self._eval_expr(expr.left, env)
            for op, comp in zip(expr.ops, expr.comparators, strict=True):
                right = self._eval_expr(comp, env)
                cmp_fn = _CMP_OPS.get(type(op))
                if cmp_fn is None:
                    raise _IsolationBlocked(f"uses unsupported comparison `{type(op).__name__}`")
                if not cmp_fn(left, right):
                    return False
                left = right
            return True
        if isinstance(expr, ast.IfExp):
            return (
                self._eval_expr(expr.body, env)
                if self._eval_expr(expr.test, env)
                else self._eval_expr(expr.orelse, env)
            )
        if isinstance(expr, ast.Subscript):
            container = self._eval_expr(expr.value, env)
            key = self._eval_expr(expr.slice, env)
            return container[key]
        if isinstance(expr, ast.Slice):
            lower = self._eval_expr(expr.lower, env) if expr.lower is not None else None
            upper = self._eval_expr(expr.upper, env) if expr.upper is not None else None
            step = self._eval_expr(expr.step, env) if expr.step is not None else None
            return slice(lower, upper, step)
        if isinstance(expr, ast.Attribute):
            if expr.attr.startswith("__"):
                raise _IsolationBlocked(f"accesses restricted attribute `{expr.attr}`")
            target = self._eval_expr(expr.value, env)
            return getattr(target, expr.attr)
        if isinstance(expr, (ast.ListComp, ast.SetComp, ast.GeneratorExp)):
            items: list[Any] = []
            self._eval_comp(expr.generators, 0, dict(env), lambda e: items.append(self._eval_expr(expr.elt, e)))
            return set(items) if isinstance(expr, ast.SetComp) else items
        if isinstance(expr, ast.DictComp):
            result_dict: dict[Any, Any] = {}
            self._eval_comp(
                expr.generators,
                0,
                dict(env),
                lambda e: result_dict.__setitem__(
                    self._eval_expr(expr.key, e), self._eval_expr(expr.value, e),
                ),
            )
            return result_dict
        if isinstance(expr, ast.Call):
            callee = self._eval_expr(expr.func, env)
            pos_args: list[Any] = []
            for arg in expr.args:
                if isinstance(arg, ast.Starred):
                    pos_args.extend(self._eval_expr(arg.value, env))
                else:
                    pos_args.append(self._eval_expr(arg, env))
            kw_args: dict[str, Any] = {}
            for kw in expr.keywords:
                if kw.arg is None:
                    kw_args.update(self._eval_expr(kw.value, env))
                else:
                    kw_args[kw.arg] = self._eval_expr(kw.value, env)
            if isinstance(callee, ast.FunctionDef):
                return self.call_function(callee, tuple(pos_args), kw_args)
            if isinstance(callee, _BlockedProxy):
                raise _IsolationBlocked(object.__getattribute__(callee, "_reason"))
            if callable(callee):
                return callee(*pos_args, **kw_args)
            raise _IsolationBlocked(f"attempted to call non-callable `{type(callee).__name__}`")
        raise _IsolationBlocked(f"uses `{type(expr).__name__}` unsupported in isolation")

    def _eval_comp(
        self,
        generators: list[ast.comprehension],
        idx: int,
        env: dict[str, Any],
        emit: Any,
    ) -> None:
        if idx >= len(generators):
            emit(env)
            return
        gen = generators[idx]
        if gen.is_async:
            raise _IsolationBlocked("uses async comprehension unsupported in isolation")
        iterable = self._eval_expr(gen.iter, env)
        for item in iterable:
            self._tick()
            step_env = dict(env)
            self._assign_target(gen.target, item, step_env)
            if all(self._eval_expr(cond, step_env) for cond in gen.ifs):
                self._eval_comp(generators, idx + 1, step_env, emit)


def _apply_literal_mutations(
    value: Any, mutations: tuple[tuple[tuple[str | int, ...], Any], ...],
) -> Any:
    if not mutations:
        return value
    mutated = copy.deepcopy(value)
    for keys, new_val in mutations:
        cur: Any = mutated
        valid = True
        for key in keys[:-1]:
            if (isinstance(cur, dict) and key in cur) or (
                isinstance(cur, list) and isinstance(key, int) and -len(cur) <= key < len(cur)
            ):
                cur = cur[key]
            else:
                valid = False
                break
        if not valid:
            continue
        last = keys[-1]
        if isinstance(cur, dict) or (
            isinstance(cur, list) and isinstance(last, int) and -len(cur) <= last < len(cur)
        ):
            cur[last] = copy.deepcopy(new_val)
    return mutated


def _isolation_failed(reason: str) -> tuple[Any, str]:
    """Explicit failure record for a fixture that cannot run in isolation (#4691 R3)."""
    return None, reason


def _call_fixture_isolated(
    evaluator: _FixtureEvaluator,
    fn_node: ast.FunctionDef,
    use: _ValidationUse,
) -> tuple[Any, str | None]:
    """Call `fn_node` inside the isolated AST evaluator.

    Returns `(json_value, None)` on success, or `(None, unchecked_reason)` when
    the fixture cannot be called in isolation or does not return a JSON-like value.
    """
    if not use.args_resolvable:
        return _isolation_failed(use.unresolvable_reason or "called with non-literal arguments")

    try:
        result = evaluator.call_function(fn_node, use.call_args, use.call_kwargs)
    except _IsolationBlocked as exc:
        return _isolation_failed(exc.reason)
    except (
        ArithmeticError,
        AttributeError,
        LookupError,
        NameError,
        RuntimeError,
        TypeError,
        ValueError,
    ) as exc:
        return _isolation_failed(f"raised {type(exc).__name__} in isolation: {exc}")

    result = _apply_literal_mutations(result, use.mutations)
    if not _is_json_like(result):
        return _isolation_failed(f"returned non-JSON-like value ({type(result).__name__})")
    return result, None


def _validate_value_against_schema(
    value: Any, schema_path: str, reader: _TreeReader,
) -> list[str]:
    """Validate `value` against `schema_path` on the run's base branch,
    returning EVERY validation error (never only the first)."""
    text = reader.read_text(schema_path)
    if not text:
        raise FixtureSchemaCheckError(
            f"schema file {schema_path} could not be read from the target's base tree"
        )
    try:
        schema = json.loads(text)
    except json.JSONDecodeError as exc:
        raise FixtureSchemaCheckError(
            f"schema file {schema_path} is not valid JSON: {exc}"
        ) from exc
    if not isinstance(schema, dict):
        raise FixtureSchemaCheckError(
            f"schema file {schema_path} must be a JSON object, got {type(schema).__name__}"
        )

    schema_dir = posixpath.dirname(schema_path)

    def _retrieve(uri: str) -> Resource[Any]:
        if "://" in uri:
            raise FixtureSchemaCheckError(
                f"schema {schema_path} references remote URI {uri!r}, which is not fetched"
            )
        rel = posixpath.normpath(posixpath.join(schema_dir, uri)) if schema_dir else uri
        ref_text = reader.read_text(rel)
        if not ref_text:
            raise FixtureSchemaCheckError(
                f"schema {schema_path} references {uri!r} ({rel}), which is not on the base tree"
            )
        return Resource.from_contents(json.loads(ref_text))

    registry: Registry[Any] = Registry(retrieve=_retrieve)
    validator_cls = jsonschema.validators.validator_for(schema)
    try:
        validator_cls.check_schema(schema)
    except jsonschema.exceptions.SchemaError as exc:
        raise FixtureSchemaCheckError(
            f"schema file {schema_path} is not a valid JSON Schema: {exc.message}"
        ) from exc

    validator = validator_cls(schema, registry=registry)
    raw_errors = list(validator.iter_errors(value))
    raw_errors.sort(key=lambda err: ([str(p) for p in err.absolute_path], err.message))

    formatted: list[str] = []
    for err in raw_errors:
        if err.absolute_path:
            loc = "$." + ".".join(str(p) for p in err.absolute_path)
            formatted.append(f"{loc}: {err.message}")
        else:
            formatted.append(err.message)
    return formatted


def validate_spec_fixtures_against_schemas(
    suite: dict[str, Any],
    repo_root: Path,
    base_branch: str = "",
) -> FixtureSchemaReport:
    """Run the #4691 fixture-vs-schema check over Section 10's extracted Python suite."""
    functions = suite.get("functions") or []
    if not functions:
        return FixtureSchemaReport()

    block_parts = [suite.get("imports", "")] + [f.get("source", "") for f in functions]
    block_source = "\n\n".join(part for part in block_parts if part).strip()
    if not block_source:
        return FixtureSchemaReport()

    try:
        tree = ast.parse(block_source)
    except SyntaxError as exc:
        raise SpecFixtureSyntaxError(
            f"Section 10 Python test block does not parse: {exc}"
        ) from exc

    reader = _TreeReader(repo_root, base_branch)
    plan_code: dict[str, str] = dict(suite.get("plan_code") or {})
    uses = _find_fixture_validations(tree, reader, plan_code)
    if not uses:
        return FixtureSchemaReport()

    module_fixtures: dict[str, ast.FunctionDef] = {
        stmt.name: stmt
        for stmt in tree.body
        if isinstance(stmt, ast.FunctionDef) and not stmt.name.startswith("test_")
    }
    evaluator = _FixtureEvaluator(tree)

    validated_count = 0
    failures: list[FixtureFailure] = []
    unchecked: list[UncheckedFixture] = []
    seen_unchecked: set[tuple[str, str]] = set()
    seen_checks: set[tuple[str, str, tuple[Any, ...], tuple[tuple[str, Any], ...], tuple[Any, ...]]] = set()

    for use in uses:
        dedup_key = (
            use.fixture_name,
            use.schema_path,
            use.call_args,
            tuple(sorted(use.call_kwargs.items())),
            use.mutations,
        )
        if dedup_key in seen_checks:
            continue
        seen_checks.add(dedup_key)

        fn_node = module_fixtures[use.fixture_name]
        value, reason = _call_fixture_isolated(evaluator, fn_node, use)
        if reason is not None:
            pair = (use.fixture_name, reason)
            if pair not in seen_unchecked:
                seen_unchecked.add(pair)
                unchecked.append(UncheckedFixture(fixture_name=use.fixture_name, reason=reason))
            continue

        errors = _validate_value_against_schema(value, use.schema_path, reader)
        if errors:
            failures.append(
                FixtureFailure(
                    fixture_name=use.fixture_name,
                    schema_path=use.schema_path,
                    errors=tuple(errors),
                )
            )
        else:
            validated_count += 1

    return FixtureSchemaReport(
        validated_count=validated_count,
        failures=tuple(failures),
        unchecked=tuple(unchecked),
    )
