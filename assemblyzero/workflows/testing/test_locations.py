"""Resolve each test framework's configured test locations (#4696, #4697).

One parser, two consumers:
- N4 (`orchestrator.py`, #4697): protects spec-owned test files matching any
  configured framework's test locations (such as a nested Vitest suite at
  `web/tests/*.test.ts`), and stops loudly naming the framework when a config
  cannot be resolved.
- N5 (`verify_phases.py`, #4696): before running a Vitest project's whole-suite
  regression gate, counts files matching its resolved `include`/`exclude` globs
  so a project with zero matching test files is reported and skipped cleanly
  rather than halting #3087.

Vitest configs (`vitest.config.*` / `vite.config.*`) are parsed with
`tree-sitter-typescript` (never regex) so computed, imported, or unparseable
`include` expressions are recognised as unresolvable rather than misread.
"""

from __future__ import annotations

import configparser
import fnmatch
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

import tree_sitter
import tree_sitter_typescript

from assemblyzero.workflows.testing.framework_detector import (
    JS_TEST_SUFFIXES,
    TestFramework,
)
from assemblyzero.workflows.testing.framework_ownership import (
    RunFramework,
    framework_label,
    run_frameworks,
)

VITEST_DEFAULT_INCLUDE_DISPLAY: tuple[str, ...] = (
    "**/*.{test,spec}.?(c|m)[jt]s?(x)",
)
VITEST_DEFAULT_EXCLUDE: tuple[str, ...] = (
    "**/node_modules/**",
    "**/dist/**",
    "**/cypress/**",
    "**/.{idea,git,cache,output,temp}/**",
    "**/{karma,rollup,webpack,vite,vitest,jest,ava,babel,nyc,cypress,tsup,build,eslint,prettier}.config.*",
)
VITEST_CONFIG_NAMES: tuple[str, ...] = (
    "vitest.config.ts",
    "vitest.config.mts",
    "vitest.config.cts",
    "vitest.config.js",
    "vitest.config.mjs",
    "vitest.config.cjs",
    "vite.config.ts",
    "vite.config.mts",
    "vite.config.cts",
    "vite.config.js",
    "vite.config.mjs",
    "vite.config.cjs",
)
PYTEST_DEFAULT_PYTHON_FILES: tuple[str, ...] = ("test_*.py", "*_test.py")

_PRUNED_DIRS = frozenset({
    "node_modules",
    ".git",
    "dist",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".venv",
    "venv",
})

_TS_LANGUAGE = tree_sitter.Language(tree_sitter_typescript.language_typescript())


class TestLocationError(ValueError):
    """A framework's test locations could not be determined (#4696, #4697).

    Always names the framework so the caller can stop loudly (N4, #4697 R3)
    or fall back to running the framework directly so #3087 decides (N5, #4696 R4).
    """

    __test__ = False


@dataclass(frozen=True)
class VitestLocations:
    """Resolved static `include` and `exclude` globs for one Vitest project."""

    label: str
    project_dir: Path
    include: tuple[str, ...]
    exclude: tuple[str, ...]
    config_path: Path | None = None

    def matches_relative(self, rel_posix: str) -> bool:
        """True if `rel_posix` (relative to `project_dir`) matches include and not exclude."""
        return _matches_any_glob(rel_posix, self.include) and not _matches_any_glob(
            rel_posix, self.exclude
        )

    def matching_files(self) -> list[Path]:
        """Sorted files under `project_dir` matching `include` and not `exclude`."""
        if not self.project_dir.is_dir():
            return []
        matched: list[Path] = []
        stack = [self.project_dir]
        while stack:
            current = stack.pop()
            try:
                entries = sorted(current.iterdir(), key=lambda p: p.name)
            except OSError as exc:
                raise TestLocationError(
                    f"{self.label}: could not list {current}: {exc}"
                ) from exc
            for entry in entries:
                if entry.is_dir():
                    if entry.name in _PRUNED_DIRS:
                        continue
                    stack.append(entry)
                elif entry.is_file():
                    rel = entry.relative_to(self.project_dir).as_posix()
                    if self.matches_relative(rel):
                        matched.append(entry)
        return sorted(matched)


@dataclass(frozen=True)
class PytestLocations:
    """Resolved pytest `testpaths` and `python_files` for one pytest project."""

    label: str
    project_dir: Path
    testpaths: tuple[str, ...]
    python_files: tuple[str, ...]

    def matches_relative(self, rel_posix: str) -> bool:
        """True if `rel_posix` (relative to `project_dir`) is a pytest test file."""
        clean = rel_posix.removeprefix("./")
        if not clean.endswith(".py"):
            return False
        name = clean.rsplit("/", 1)[-1]
        if not any(fnmatch.fnmatch(name, pat) for pat in self.python_files):
            return False
        if not self.testpaths:
            return True
        for raw_tp in self.testpaths:
            tp = raw_tp.replace("\\", "/").strip("/")
            if not tp or tp == ".":
                return True
            if clean == tp or clean.startswith(tp + "/"):
                return True
        return False


# ---------------------------------------------------------------------------
# Glob expansion and matching (supports **, *, ?, [abc], {a,b}, ?(a|b))
# ---------------------------------------------------------------------------


def _expand_braces(pattern: str) -> list[str]:
    """Expand `{a,b}` and `?(a|b)` groups into concrete glob patterns."""
    # Expand ?(a|b) -> "" or each alternative.
    idx = pattern.find("?(")
    if idx != -1:
        depth = 0
        end = -1
        for i in range(idx + 1, len(pattern)):
            ch = pattern[i]
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    end = i
                    break
        if end != -1:
            prefix = pattern[:idx]
            inner = pattern[idx + 2 : end]
            suffix = pattern[end + 1 :]
            alts = ["", *inner.split("|")]
            out: list[str] = []
            for alt in alts:
                out.extend(_expand_braces(prefix + alt + suffix))
            return out

    # Expand {a,b} -> each alternative.
    idx = pattern.find("{")
    if idx != -1:
        depth = 0
        end = -1
        parts: list[str] = []
        part_start = idx + 1
        for i in range(idx, len(pattern)):
            ch = pattern[i]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    parts.append(pattern[part_start:i])
                    end = i
                    break
            elif ch == "," and depth == 1:
                parts.append(pattern[part_start:i])
                part_start = i + 1
        if end != -1 and parts:
            prefix = pattern[:idx]
            suffix = pattern[end + 1 :]
            out = []
            for part in parts:
                out.extend(_expand_braces(prefix + part + suffix))
            return out

    return [pattern]


def _single_glob_to_regex(glob: str) -> re.Pattern[str]:
    """Translate one brace-expanded POSIX glob (with `**`) into an anchored regex."""
    norm = glob.replace("\\", "/").removeprefix("./")
    i = 0
    n = len(norm)
    parts: list[str] = ["^"]
    while i < n:
        ch = norm[i]
        if ch == "*":
            if i + 1 < n and norm[i + 1] == "*":
                if i + 2 < n and norm[i + 2] == "/":
                    parts.append("(?:.*/)?")
                    i += 3
                else:
                    parts.append(".*")
                    i += 2
            else:
                parts.append("[^/]*")
                i += 1
        elif ch == "?":
            parts.append("[^/]")
            i += 1
        elif ch == "[":
            j = i + 1
            if j < n and norm[j] in ("!", "^"):
                j += 1
            if j < n and norm[j] == "]":
                j += 1
            while j < n and norm[j] != "]":
                j += 1
            if j < n:
                body = norm[i + 1 : j]
                if body.startswith("!"):
                    body = "^" + body[1:]
                parts.append(f"[{body}]")
                i = j + 1
            else:
                parts.append(re.escape(ch))
                i += 1
        else:
            parts.append(re.escape(ch))
            i += 1
    parts.append("$")
    return re.compile("".join(parts))


def _matches_any_glob(rel_posix: str, globs: tuple[str, ...]) -> bool:
    clean = rel_posix.replace("\\", "/").removeprefix("./")
    for glob in globs:
        for expanded in _expand_braces(glob):
            if _single_glob_to_regex(expanded).match(clean):
                return True
    return False


# ---------------------------------------------------------------------------
# Vitest config AST resolution (tree-sitter-typescript)
# ---------------------------------------------------------------------------


def _node_text(source: bytes, node: tree_sitter.Node) -> str:
    return source[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _unquote_string_node(source: bytes, node: tree_sitter.Node) -> str | None:
    """Return string value for a static string literal node, or None if non-static."""
    if node.type == "string":
        raw = _node_text(source, node)
        if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ("'", '"'):
            return raw[1:-1]
        return None
    if node.type == "template_string":
        # Static template literal only if it contains no ${...} substitutions.
        for child in node.named_children:
            if child.type == "template_substitution":
                return None
        raw = _node_text(source, node)
        if len(raw) >= 2 and raw[0] == "`" and raw[-1] == "`":
            return raw[1:-1]
    return None


def _property_key_name(source: bytes, key_node: tree_sitter.Node) -> str | None:
    if key_node.type in ("property_identifier", "identifier"):
        return _node_text(source, key_node)
    return _unquote_string_node(source, key_node)


def _unwrap_expression(node: tree_sitter.Node) -> tree_sitter.Node:
    """Unwrap parenthesized / TypeScript type-assertion wrappers around an expression."""
    cur = node
    while cur.type in (
        "parenthesized_expression",
        "as_expression",
        "satisfies_expression",
        "non_null_expression",
        "type_assertion",
    ):
        named = [c for c in cur.named_children if c.type not in ("type_annotation",)]
        if not named:
            break
        cur = named[0]
    return cur


@dataclass(frozen=True)
class VitestResolution:
    """Outcome of attempting to statically resolve a Vitest project's config (#4696, #4697)."""

    locations: VitestLocations | None
    error: str | None = None


def _extract_config_object(
    source: bytes, expr: tree_sitter.Node, label: str, cfg_name: str
) -> tuple[tree_sitter.Node | None, str | None]:
    """Extract the top-level object literal from an exported Vitest config expression."""
    node = _unwrap_expression(expr)
    if node.type == "object":
        return node, None
    if node.type == "call_expression":
        func = node.child_by_field_name("function")
        args = node.child_by_field_name("arguments")
        func_name = _node_text(source, func) if func is not None else ""
        if func_name in ("defineConfig", "defineProject") and args is not None:
            arg_nodes = list(args.named_children)
            if len(arg_nodes) == 1:
                inner = _unwrap_expression(arg_nodes[0])
                if inner.type == "object":
                    return inner, None
                if inner.type == "arrow_function":
                    body = inner.child_by_field_name("body")
                    if body is not None:
                        unwrapped = _unwrap_expression(body)
                        if unwrapped.type == "object":
                            return unwrapped, None
                        if unwrapped.type == "statement_block":
                            for stmt in unwrapped.named_children:
                                if stmt.type == "return_statement" and stmt.named_children:
                                    ret = _unwrap_expression(stmt.named_children[0])
                                    if ret.type == "object":
                                        return ret, None
    return (
        None,
        f"{label}: config {cfg_name} uses a dynamic or non-literal export that cannot be statically resolved",
    )


def _find_exported_config_expression(
    source: bytes, root: tree_sitter.Node
) -> tree_sitter.Node | None:
    """Find `export default <expr>` or `module.exports = <expr>` at top level."""
    for child in root.named_children:
        if child.type == "export_statement":
            raw = _node_text(source, child).lstrip()
            if raw.startswith("export default"):
                value = child.child_by_field_name("value")
                if value is not None:
                    return value
                for sub in child.named_children:
                    if sub.type not in ("decorator", "comment"):
                        return sub
        if child.type == "expression_statement" and child.named_children:
            assign = child.named_children[0]
            if assign.type == "assignment_expression":
                left = assign.child_by_field_name("left")
                right = assign.child_by_field_name("right")
                if (
                    left is not None
                    and right is not None
                    and _node_text(source, left).strip() == "module.exports"
                ):
                    return right
    return None


def _object_properties(
    source: bytes, obj_node: tree_sitter.Node, label: str, cfg_name: str
) -> tuple[dict[str, tree_sitter.Node] | None, str | None]:
    """Extract `{key: value_node}` from an object literal, refusing spreads."""
    props: dict[str, tree_sitter.Node] = {}
    for child in obj_node.named_children:
        if child.type == "spread_element":
            return (
                None,
                f"{label}: config {cfg_name} uses a spread element whose test globs cannot be statically resolved",
            )
        if child.type == "pair":
            key_node = child.child_by_field_name("key")
            val_node = child.child_by_field_name("value")
            if key_node is not None and val_node is not None:
                key = _property_key_name(source, key_node)
                if key is not None:
                    props[key] = val_node
        elif child.type == "shorthand_property_identifier":
            name = _node_text(source, child)
            if name in ("test", "include", "exclude"):
                return (
                    None,
                    f"{label}: `{name}` in {cfg_name} references a variable and cannot be statically resolved",
                )
    return props, None


def _extract_string_array(
    source: bytes, val_node: tree_sitter.Node, field: str, label: str, cfg_name: str
) -> tuple[tuple[str, ...] | None, str | None]:
    node = _unwrap_expression(val_node)
    if node.type != "array":
        return (
            None,
            f"{label}: `test.{field}` in {cfg_name} is not a static string array and cannot be resolved",
        )
    items: list[str] = []
    for child in node.named_children:
        if child.type == "comment":
            continue
        unwrapped = _unwrap_expression(child)
        text = _unquote_string_node(source, unwrapped)
        if text is None:
            return (
                None,
                f"{label}: `test.{field}` in {cfg_name} contains a computed or imported entry that cannot be resolved",
            )
        items.append(text)
    return tuple(items), None


def try_resolve_vitest_locations(
    project_dir: Path, label: str = "vitest"
) -> VitestResolution:
    """Attempt static resolution of `test.include` / `test.exclude` for a Vitest project (#4696 R4).

    Returns `VitestResolution(locations=..., error=None)` when statically resolved,
    or `VitestResolution(locations=None, error=...)` when the config is computed,
    imported, spread, or unparseable. Raises `TestLocationError` on OS read errors.
    """
    cfg_path: Path | None = None
    for candidate in VITEST_CONFIG_NAMES:
        p = project_dir / candidate
        if p.is_file():
            cfg_path = p
            break

    if cfg_path is None:
        return VitestResolution(
            locations=VitestLocations(
                label=label,
                project_dir=project_dir,
                include=VITEST_DEFAULT_INCLUDE_DISPLAY,
                exclude=VITEST_DEFAULT_EXCLUDE,
                config_path=None,
            )
        )

    try:
        source = cfg_path.read_bytes()
    except OSError as exc:
        raise TestLocationError(
            f"{label}: could not read {cfg_path}: {exc}"
        ) from exc

    parser = tree_sitter.Parser(_TS_LANGUAGE)
    tree = parser.parse(source)
    if tree.root_node.has_error:
        return VitestResolution(
            locations=None,
            error=f"{label}: {cfg_path.name} has syntax errors and its test include cannot be read",
        )

    exported = _find_exported_config_expression(source, tree.root_node)
    if exported is None:
        return VitestResolution(
            locations=None,
            error=f"{label}: {cfg_path.name} has no default export whose test include can be read",
        )

    top_obj, err = _extract_config_object(source, exported, label, cfg_path.name)
    if err is not None or top_obj is None:
        return VitestResolution(locations=None, error=err)

    top_props, err = _object_properties(source, top_obj, label, cfg_path.name)
    if err is not None or top_props is None:
        return VitestResolution(locations=None, error=err)

    if "test" not in top_props:
        return VitestResolution(
            locations=VitestLocations(
                label=label,
                project_dir=project_dir,
                include=VITEST_DEFAULT_INCLUDE_DISPLAY,
                exclude=VITEST_DEFAULT_EXCLUDE,
                config_path=cfg_path,
            )
        )

    test_node = _unwrap_expression(top_props["test"])
    if test_node.type != "object":
        return VitestResolution(
            locations=None,
            error=f"{label}: `test` in {cfg_path.name} is not an object literal and cannot be resolved",
        )
    test_props, err = _object_properties(source, test_node, label, cfg_path.name)
    if err is not None or test_props is None:
        return VitestResolution(locations=None, error=err)

    if "include" in test_props:
        include, err = _extract_string_array(
            source, test_props["include"], "include", label, cfg_path.name
        )
        if err is not None or include is None:
            return VitestResolution(locations=None, error=err)
    else:
        include = VITEST_DEFAULT_INCLUDE_DISPLAY

    if "exclude" in test_props:
        exclude, err = _extract_string_array(
            source, test_props["exclude"], "exclude", label, cfg_path.name
        )
        if err is not None or exclude is None:
            return VitestResolution(locations=None, error=err)
    else:
        exclude = VITEST_DEFAULT_EXCLUDE

    return VitestResolution(
        locations=VitestLocations(
            label=label,
            project_dir=project_dir,
            include=include,
            exclude=exclude,
            config_path=cfg_path,
        )
    )


def resolve_vitest_locations(
    project_dir: Path, label: str = "vitest"
) -> VitestLocations:
    """Resolve `test.include` and `test.exclude` for a Vitest project directory (#4697).

    Raises `TestLocationError` naming `label` whenever a config exists and cannot
    be parsed or its `test.include`/`test.exclude` is computed or imported.
    """
    res = try_resolve_vitest_locations(project_dir, label=label)
    if res.locations is None:
        raise TestLocationError(
            res.error or f"{label}: test locations could not be resolved"
        )
    return res.locations


# ---------------------------------------------------------------------------
# Pytest config resolution
# ---------------------------------------------------------------------------


def _split_ini_list(raw: str) -> tuple[str, ...]:
    tokens = [tok.strip() for tok in raw.replace(",", " ").split() if tok.strip()]
    return tuple(tokens)


def resolve_pytest_locations(
    project_dir: Path, label: str = "pytest"
) -> PytestLocations:
    """Resolve `testpaths` and `python_files` from pytest config, or defaults."""
    pyproject = project_dir / "pyproject.toml"
    if pyproject.is_file():
        try:
            data = tomllib.loads(pyproject.read_text(encoding="utf-8-sig"))
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise TestLocationError(
                f"{label}: could not parse {pyproject}: {exc}"
            ) from exc
        ini = data.get("tool", {}).get("pytest", {}).get("ini_options")
        if isinstance(ini, dict):
            raw_tp = ini.get("testpaths", [])
            if isinstance(raw_tp, str):
                testpaths = _split_ini_list(raw_tp)
            elif isinstance(raw_tp, list):
                testpaths = tuple(str(x) for x in raw_tp if str(x).strip())
            else:
                testpaths = ()
            raw_pf = ini.get("python_files")
            if isinstance(raw_pf, str):
                python_files = _split_ini_list(raw_pf) or PYTEST_DEFAULT_PYTHON_FILES
            elif isinstance(raw_pf, list):
                python_files = (
                    tuple(str(x) for x in raw_pf if str(x).strip())
                    or PYTEST_DEFAULT_PYTHON_FILES
                )
            else:
                python_files = PYTEST_DEFAULT_PYTHON_FILES
            return PytestLocations(
                label=label,
                project_dir=project_dir,
                testpaths=testpaths,
                python_files=python_files,
            )

    for ini_name, section in (
        ("pytest.ini", "pytest"),
        ("setup.cfg", "tool:pytest"),
        ("tox.ini", "pytest"),
    ):
        ini_path = project_dir / ini_name
        if not ini_path.is_file():
            continue
        parser = configparser.ConfigParser()
        try:
            parser.read(ini_path, encoding="utf-8-sig")
        except (OSError, configparser.Error) as exc:
            raise TestLocationError(
                f"{label}: could not parse {ini_path}: {exc}"
            ) from exc
        if parser.has_section(section):
            testpaths = _split_ini_list(parser.get(section, "testpaths", fallback=""))
            pf = _split_ini_list(parser.get(section, "python_files", fallback=""))
            return PytestLocations(
                label=label,
                project_dir=project_dir,
                testpaths=testpaths,
                python_files=pf or PYTEST_DEFAULT_PYTHON_FILES,
            )

    return PytestLocations(
        label=label,
        project_dir=project_dir,
        testpaths=(),
        python_files=PYTEST_DEFAULT_PYTHON_FILES,
    )


# ---------------------------------------------------------------------------
# Unified test-file matcher for N4 test-file protection (#4697)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ProjectTestMatcher:
    """Recognises test files across every configured framework in a repository (#4697)."""

    repo_root: Path
    vitest_projects: tuple[VitestLocations, ...]
    pytest_projects: tuple[PytestLocations, ...]
    other_js_dirs: tuple[Path, ...]
    spec_owned_paths: frozenset[str]

    def is_protected_test_file(self, filepath: str) -> bool:
        """True if `filepath` (repo-relative or absolute) is a test file protected from whole-file rewrite."""
        norm = filepath.replace("\\", "/")
        candidate = Path(norm)
        if not candidate.is_absolute():
            candidate = self.repo_root / candidate
        resolved_cand = candidate.resolve()
        resolved_root = self.repo_root.resolve()
        if resolved_cand.is_relative_to(resolved_root):
            rel_repo = resolved_cand.relative_to(resolved_root).as_posix()
        else:
            rel_repo = norm.removeprefix("./")

        if rel_repo in self.spec_owned_paths:
            return True

        for vp in self.vitest_projects:
            vp_root = vp.project_dir.resolve()
            if not resolved_cand.is_relative_to(vp_root):
                continue
            rel_proj = resolved_cand.relative_to(vp_root).as_posix()
            if vp.matches_relative(rel_proj):
                return True

        for pp in self.pytest_projects:
            pp_root = pp.project_dir.resolve()
            if not resolved_cand.is_relative_to(pp_root):
                continue
            rel_proj = resolved_cand.relative_to(pp_root).as_posix()
            if pp.matches_relative(rel_proj):
                return True

        for js_dir in self.other_js_dirs:
            js_root = js_dir.resolve()
            if not resolved_cand.is_relative_to(js_root):
                continue
            rel_proj = resolved_cand.relative_to(js_root).as_posix()
            if rel_proj.endswith(JS_TEST_SUFFIXES):
                return True

        return False


def build_test_matcher(state: dict, repo_root: Path) -> ProjectTestMatcher:
    """Build a `ProjectTestMatcher` from workflow state's frameworks (#4697).

    Raises `TestLocationError` (naming the framework) if any configured framework's
    test locations cannot be determined. Never silently falls back to treating
    nothing as a test file.
    """
    frameworks: list[RunFramework] = run_frameworks(state)
    vitest_projects: list[VitestLocations] = []
    pytest_projects: list[PytestLocations] = []
    other_js_dirs: list[Path] = []

    for rf in frameworks:
        project_dir = repo_root if rf.directory == "." else (repo_root / rf.directory)
        label = framework_label(rf.framework, rf.directory)
        if rf.framework == TestFramework.VITEST:
            vitest_projects.append(resolve_vitest_locations(project_dir, label=label))
        elif rf.framework == TestFramework.PYTEST:
            pytest_projects.append(resolve_pytest_locations(project_dir, label=label))
        elif rf.framework in (TestFramework.JEST, TestFramework.PLAYWRIGHT):
            other_js_dirs.append(project_dir)
        else:
            raise TestLocationError(
                f"{label}: cannot determine test locations for unsupported framework {rf.framework.value!r}"
            )

    spec_owned: set[str] = set()
    resolved_root = repo_root.resolve()
    for raw_tf in state.get("test_files") or []:
        if not raw_tf:
            continue
        raw_norm = str(raw_tf).replace("\\", "/")
        p = Path(raw_norm)
        if not p.is_absolute():
            p = repo_root / p
        resolved_tf = p.resolve()
        if resolved_tf.is_relative_to(resolved_root):
            spec_owned.add(resolved_tf.relative_to(resolved_root).as_posix())
        else:
            spec_owned.add(raw_norm.removeprefix("./"))

    return ProjectTestMatcher(
        repo_root=repo_root,
        vitest_projects=tuple(vitest_projects),
        pytest_projects=tuple(pytest_projects),
        other_js_dirs=tuple(other_js_dirs),
        spec_owned_paths=frozenset(spec_owned),
    )
