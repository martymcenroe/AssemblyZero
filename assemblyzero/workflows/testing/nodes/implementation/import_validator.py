"""AST-based import validation for generated code.

Issue #842: Validates that all imports in generated Python code resolve
to real modules — stdlib, installed third-party packages, or internal
project modules that exist on disk. Catches hallucinated imports like
`assemblyzero.core.metrics` before they reach the test phase.
"""

import ast
import sys
from collections.abc import Callable, Iterable
from pathlib import Path

# Python stdlib module names (Python 3.10+)
_STDLIB_MODULES: frozenset[str] = frozenset(sys.stdlib_module_names)

# Well-known third-party top-level packages that may not appear in
# pyproject.toml under their import name (e.g., "google-cloud-foo"
# installs as "google").  Keep this small — it's a fallback.
_KNOWN_THIRD_PARTY: frozenset[str] = frozenset({
    "pytest", "pytest_cov", "_pytest",
})


# Closes #1518: PyPI package names frequently differ from import names.
# `pip install pyyaml` installs the `yaml` module; `pip install Pillow`
# installs `PIL`. The validator must map declared deps to the top-level
# names they actually expose. Seed the common cases that bite real
# projects; extend as new ones surface.
_PYPI_TO_IMPORT_NAMES: dict[str, frozenset[str]] = {
    "pyyaml": frozenset({"yaml"}),
    "python_dateutil": frozenset({"dateutil"}),
    "python_jose": frozenset({"jose"}),
    "pillow": frozenset({"PIL"}),
    "beautifulsoup4": frozenset({"bs4"}),
    "opencv_python": frozenset({"cv2"}),
    "opencv_python_headless": frozenset({"cv2"}),
    "scikit_learn": frozenset({"sklearn"}),
    "scikit_image": frozenset({"skimage"}),
    "protobuf": frozenset({"google", "google.protobuf"}),
    "msgpack_python": frozenset({"msgpack"}),
    "attrs": frozenset({"attr", "attrs"}),
    "snowflake_connector_python": frozenset({"snowflake"}),
    "google_cloud_storage": frozenset({"google"}),
    "google_cloud_bigquery": frozenset({"google"}),
    "google_cloud_pubsub": frozenset({"google"}),
}


def _import_names_for_pypi(pypi_name_normalized: str) -> set[str]:
    """Return the import-time top-level name(s) a PyPI dist exposes.

    Closes #1518. The validator must recognize both the PyPI distribution
    name and any top-level module name the dist installs as. Tries:

    1. Hardcoded mapping for well-known mismatches.
    2. importlib.metadata.top_level.txt of the locally-installed dist
       (authoritative when the venv has the package installed; opportunistic).
    3. Fallback: the normalized PyPI name itself (matches when import name
       == PyPI name, the common case).

    Returns a set that always contains the normalized PyPI name plus any
    additional import names discovered. A dist that is not installed is
    simply not found. Metadata that cannot be enumerated or read is an ERROR
    line naming the dist, and the exception propagates (#3585): it used to
    fall back to the map without a word, flagging real imports.
    """
    import importlib.metadata as md

    names: set[str] = {pypi_name_normalized}

    hardcoded = _PYPI_TO_IMPORT_NAMES.get(pypi_name_normalized)
    if hardcoded:
        names.update(hardcoded)

    try:
        for dist in md.distributions():
            dist_name = dist.metadata.get("Name", "")
            if not dist_name:
                continue
            if _normalize_package_name(dist_name) != pypi_name_normalized:
                continue
            top_level = dist.read_text("top_level.txt") or ""
            for line in top_level.splitlines():
                module = line.strip()
                if module:
                    names.add(module)
            break
    except Exception as exc:
        print(
            f"ERROR [N4] the installed-package metadata could not be read while "
            f"resolving the import names of {pypi_name_normalized}: "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr, flush=True,
        )
        raise

    return names


def _read_third_party_packages(repo_root: Path) -> set[str]:
    """Extract third-party package names from pyproject.toml.

    Reads three pyproject layouts:
    - `[tool.poetry.dependencies]` + `[tool.poetry.group.*.dependencies]`
      (Poetry, legacy).
    - `[project] dependencies = [...]` + `[project.optional-dependencies]`
      (PEP 621, canonical).
    - `[dependency-groups]` (PEP 735, used by uv / hatch / modern tooling).

    Closes #1515: previously only the Poetry tables were read, so every
    external repo using PEP 621 lost its declared dependencies and every
    third-party import got misclassified as "unresolvable internal."
    """
    # No pyproject.toml declares nothing. One that cannot be read or does not
    # parse is an ERROR line naming it, and the exception propagates (#3585):
    # reading it as "no dependencies" flagged every third-party import.
    import tomllib

    pyproject = repo_root / "pyproject.toml"
    if not pyproject.exists():
        return set()

    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        print(
            f"ERROR [N4] could not read the declared dependencies in {pyproject}: "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr, flush=True,
        )
        raise

    packages: set[str] = set()

    def _register(pypi_name: str) -> None:
        """Register a PyPI dep + every top-level import name it exposes.
        Closes #1518."""
        normalized = _normalize_package_name(pypi_name)
        if not normalized:
            return
        packages.update(_import_names_for_pypi(normalized))

    # Poetry: [tool.poetry.dependencies] and [tool.poetry.group.*.dependencies]
    poetry = data.get("tool", {}).get("poetry", {})
    for dep_name in poetry.get("dependencies", {}):
        _register(dep_name)
    for group in poetry.get("group", {}).values():
        for dep_name in group.get("dependencies", {}):
            _register(dep_name)

    # PEP 621: [project] dependencies = ["pypdf>=5.0.0", ...]
    project = data.get("project", {})
    for spec in project.get("dependencies", []):
        name = _extract_package_name_from_pep508(spec)
        if name:
            _register(name)
    # PEP 621: [project.optional-dependencies]
    for group_specs in project.get("optional-dependencies", {}).values():
        for spec in group_specs:
            name = _extract_package_name_from_pep508(spec)
            if name:
                _register(name)

    # PEP 735: [dependency-groups] dev = ["pytest>=9.0.3", ...]
    for group_specs in data.get("dependency-groups", {}).values():
        if not isinstance(group_specs, list):
            continue
        for spec in group_specs:
            if not isinstance(spec, str):
                continue
            name = _extract_package_name_from_pep508(spec)
            if name:
                _register(name)

    return packages


def _extract_package_name_from_pep508(spec: str) -> str:
    """Extract the package name from a PEP 508 dependency spec.

    Handles common forms:
    - `"pypdf"` -> `"pypdf"`
    - `"pypdf>=5.0.0"` -> `"pypdf"`
    - `"pytest (>=9.0.3,<10.0.0)"` -> `"pytest"`  (Poetry whitespace form)
    - `"pytest-cov[extra]>=7"` -> `"pytest-cov"`

    Returns empty string on malformed input rather than raising.
    """
    if not spec or not isinstance(spec, str):
        return ""
    # Strip whitespace, then take the part before any version/extras marker.
    s = spec.strip()
    # Cut on the first occurrence of any spec-terminator char.
    for ch in (" ", "[", "(", ">", "<", "=", "!", "~", ";"):
        idx = s.find(ch)
        if idx > 0:
            s = s[:idx]
    return s.strip()


def _normalize_package_name(name: str) -> str:
    """Convert a PyPI package name to its likely top-level import name.

    e.g., "google-cloud-storage" -> "google", "pytest-cov" -> "pytest_cov"
    """
    # Replace hyphens with underscores (PEP 503 normalization)
    return name.lower().replace("-", "_").split(".")[0]


def _is_stdlib_module(module_top: str) -> bool:
    """Check if a top-level module name is part of the Python stdlib.

    #3045: `sys.stdlib_module_names` already lists every underscore stdlib
    module (`_thread`, `_socket`). Any name starting with `_` used to pass
    here, so a hallucinated `import _helpers` skipped the disk probe. A
    private third-party module belongs in `_KNOWN_THIRD_PARTY`, as `_pytest`.
    """
    return module_top in _STDLIB_MODULES


def _modules_imported(source: str, filepath: str) -> set[str]:
    """Every module `source`, the file before this write, imports by name.

    A base that does not parse cannot say what it imported, and the check
    stops on an ERROR line naming it rather than guess (ADR 0236).
    """
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        print(
            f"ERROR [N4] {filepath}: the file before this write does not parse "
            f"(line {exc.lineno}: {exc.msg}), so what it already imported cannot "
            f"be read (#4521)",
            file=sys.stderr, flush=True,
        )
        raise
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            found.add(node.module)
    return found


def _importable_in_target(repo_root: Path, tops: list[str], filepath: str) -> dict[str, bool]:
    """Ask the target's own environment which of `tops` import (#4521).

    The question the spec stage already asks, by the same probe. A target with
    no pyproject.toml has no environment to ask, and nothing is passed. One
    that cannot answer raises the probe's CompletenessCannotCheck, naming the
    cause: an answer nobody gave is neither a pass nor a refusal (ADR 0236).
    """
    if not tops or not (repo_root / "pyproject.toml").is_file():
        return {}
    from assemblyzero.workflows.implementation_spec.nodes.validate_completeness import (
        _probe_target_env,
    )

    print(f"    [N4] {filepath}: asking the target's environment about {', '.join(tops)} (#4521)")
    return _probe_target_env(repo_root, tops)


def validate_imports(
    code: str,
    filepath: str,
    repo_root: Path,
    planned_paths: Iterable[str] | None = None,
    base_text: Callable[[], str] | None = None,
) -> tuple[bool, list[str]]:
    """Validate that all imports in generated code resolve to real modules.

    Args:
        code: Python source code to validate.
        filepath: Relative path of the file being generated (for context).
        repo_root: Repository root for resolving internal imports.
        planned_paths: Repo-relative paths the plan will write (#2883). The
            plan is implemented one file at a time, so a file that imports a
            planned sibling is validated before the sibling is on disk. An
            internal import that maps to a planned path resolves; one that
            is neither on disk nor in the plan is still refused, which is
            the hallucination #842 exists to catch.
        base_text: Reads the file as it stands before this write (#4521),
            and is called only when an import would otherwise be refused. An
            import the file already makes is never refused: on a real run the check
            refused `import numpy as np` kept from the base, numpy being
            installed through scipy, and the retry rewrote the line as
            `importlib.import_module("numpy")` to get past it.

    A module neither declared, internal nor planned is asked of the target's
    own environment, and passes when it imports there (#4521): a transitive
    dependency is resolvable. A name the repository or the plan owns is never
    passed that way, so `pkg.no_such_module` stays refused when `pkg` imports.

    Returns:
        Tuple of (valid, list_of_unresolvable_imports).
        valid is True when there are no unresolvable imports. Code that does
        not parse cannot be checked, so it is (False, [the syntax error]) with
        an ERROR line (#3585); it used to pass. validate_code_response checks
        syntax first, so a run never sends unparsed code here.
    """
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        problem = f"code does not parse, imports not checked (line {exc.lineno}: {exc.msg})"
        print(f"ERROR [N4] {filepath}: {problem}", file=sys.stderr, flush=True)
        return False, [problem]

    # Collect all imported module top-level names
    imports: list[tuple[str, int]] = []  # (full_module_path, line_number)

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.append((alias.name, node.lineno))
        elif isinstance(node, ast.ImportFrom):
            # Closes #1516: relative imports (level > 0, e.g. `from .chunker
            # import X`) are intra-package by definition. Without knowing
            # the importing file's package the validator can't resolve them
            # against repo_root paths; Python's import machinery will catch
            # genuine misses at test/runtime, so skip rather than flag.
            if node.level and node.level > 0:
                continue
            if node.module:
                imports.append((node.module, node.lineno))

    if not imports:
        return True, []

    # Load third-party package names
    third_party = _read_third_party_packages(repo_root) | _KNOWN_THIRD_PARTY
    planned = _planned_set(planned_paths)

    already: set[str] | None = None

    bad_imports: list[str] = []
    unknown: list[tuple[str, int, bool]] = []
    checked: set[str] = set()

    for module_path, lineno in imports:
        top_level = module_path.split(".")[0]

        # Skip duplicates
        if module_path in checked:
            continue
        checked.add(module_path)

        # 1. Stdlib
        if _is_stdlib_module(top_level):
            continue

        # 2. Third-party (from pyproject.toml or known list)
        if top_level in third_party:
            continue

        # 3. Relative imports within the same package are fine
        # (ast.ImportFrom with level > 0 has module=None or partial)
        # We already skip those since node.module would be partial

        # 4. Internal imports — verify the target exists on disk, or is a
        #    file the plan is about to write (#2883)
        if _resolve_internal_import(module_path, repo_root):
            continue
        if _resolves_in_plan(module_path, planned):
            continue
        # #4521: the file already made this import before this write.
        if already is None:
            base = base_text() if base_text else ""
            already = _modules_imported(base, filepath) if base else set()
        if module_path in already:
            continue
        # A name the repository or the plan owns is first-party: the
        # environment importing its top level says nothing about the rest.
        first_party = (
            _resolve_internal_import(top_level, repo_root)
            or _resolves_in_plan(top_level, planned)
        )
        unknown.append((module_path, lineno, first_party))

    # 5. #4521: what is left is asked of the target's own environment.
    tops = sorted({path.split(".")[0] for path, _, first_party in unknown if not first_party})
    importable = _importable_in_target(repo_root, tops, filepath)
    for module_path, lineno, first_party in unknown:
        if first_party or not importable.get(module_path.split(".")[0]):
            bad_imports.append(f"{module_path} (line {lineno})")

    return len(bad_imports) == 0, bad_imports


def _planned_set(planned_paths: Iterable[str] | None) -> frozenset[str]:
    """The plan's paths as posix-relative strings, for membership tests."""
    if not planned_paths:
        return frozenset()
    # Backslashes are separators on the machine the plan was read on, and a
    # POSIX `Path` keeps them as characters -- normalise them by hand.
    return frozenset(
        Path(str(p).replace("\\", "/")).as_posix() for p in planned_paths if p
    )


def _resolves_in_plan(module_path: str, planned: frozenset[str]) -> bool:
    """Whether a file the plan will write satisfies this import (#2883).

    boostgauge #4, run-issue4-003342: the plan's first file, collector.py,
    imports `boostgauge.collectors.windows`, the plan's second file. The
    disk probe refused it twice and the stage halted -- the design required
    the import and the second file was forty seconds from being written.

    The candidates are the disk probe's, matched against the plan instead of
    the tree. One more form: a planned file anywhere under the module's own
    directory satisfies the package import (`boostgauge.collectors` when
    `src/boostgauge/collectors/windows.py` is planned) -- Python 3 imports
    the directory as a namespace package the moment the file exists. That
    rule applies to the full module path only, never to its parent, so
    `boostgauge.collectors.linux` is not resolved by a planned windows.py.
    """
    if not planned:
        return False
    parts = module_path.split(".")
    candidates: list[Path] = [
        Path(*parts).with_suffix(".py"),
        Path(*parts) / "__init__.py",
    ]
    if len(parts) > 1:
        candidates.extend([
            Path(*parts[:-1]).with_suffix(".py"),
            Path(*parts[:-1]) / "__init__.py",
        ])
    package_dir = Path(*parts)

    for prefix in _SOURCE_ROOT_PREFIXES:
        for candidate in candidates:
            rel = Path(prefix) / candidate if prefix else candidate
            if rel.as_posix() in planned:
                return True
        head = (Path(prefix) / package_dir if prefix else package_dir).as_posix() + "/"
        if any(p.startswith(head) for p in planned):
            return True

    return False


# Closes #1500: src-layout repos place importable modules under a
# source-root prefix (src/ is canonical; lib/, source/, python/, apps/ are
# common alternatives — same list as the spec-stage validator extended in
# #1477). The earlier resolver only checked repo_root/Path(*parts), which
# missed every external target that uses src-layout.
_SOURCE_ROOT_PREFIXES: tuple[str, ...] = (
    "", "src", "lib", "source", "python", "apps",
)


def _resolve_internal_import(module_path: str, repo_root: Path) -> bool:
    """Check if an internal import resolves to a file or package on disk.

    Handles both flat-layout and src-layout (and lib/source/python/apps
    variants). Mirrors the spec-stage validator at
    assemblyzero/workflows/implementation_spec/nodes/validate_completeness.py
    (PR #1462 + #1477). Closes #1500.
    """
    parts = module_path.split(".")
    candidates: list[Path] = [
        Path(*parts).with_suffix(".py"),
        Path(*parts) / "__init__.py",
    ]
    if len(parts) > 1:
        candidates.extend([
            Path(*parts[:-1]).with_suffix(".py"),
            Path(*parts[:-1]) / "__init__.py",
        ])

    for candidate in candidates:
        for prefix in _SOURCE_ROOT_PREFIXES:
            probe = (
                repo_root / prefix / candidate if prefix
                else repo_root / candidate
            )
            if probe.exists():
                return True

    return False
