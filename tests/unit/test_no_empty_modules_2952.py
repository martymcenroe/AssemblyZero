"""No tracked module under ``assemblyzero/`` is an empty file (#2952).

``assemblyzero/workflows/orchestrator/orchestrator.py`` was tracked at 0 bytes
and imported by nothing: a file that carries nothing, in the package whose name
it repeats. A package's ``__init__.py`` may be empty; any other module must
hold something or not exist.

The tracked list comes from real ``git ls-files`` in this checkout, and the
importer check parses each tracked file with ``ast`` and reads its import
statements, so a mention in a comment or a string is not counted as an import.
"""
from __future__ import annotations

import ast
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEAD_MODULE = "assemblyzero.workflows.orchestrator.orchestrator"
DEAD_PATH = REPO_ROOT / "assemblyzero" / "workflows" / "orchestrator" / "orchestrator.py"


def _tracked(*pathspecs: str) -> list[Path]:
    result = subprocess.run(
        ["git", "ls-files", "-z", "--", *pathspecs],
        cwd=str(REPO_ROOT),
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    names = [name for name in result.stdout.split("\0") if name]
    assert names, f"git ls-files {pathspecs} listed nothing in {REPO_ROOT}"
    return [REPO_ROOT / name for name in names]


def _module_of(path: Path, root: Path) -> str:
    """Dotted module name of a file under ``root``."""
    parts = list(path.relative_to(root).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _imported_modules(path: Path, root: Path = REPO_ROOT) -> set[str]:
    """Every module an import statement in ``path`` names, resolved to its
    absolute dotted name (``from . import x`` inside a package counts as
    ``<package>.x``)."""
    tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
    module = _module_of(path, root)
    package = module if path.name == "__init__.py" else module.rpartition(".")[0]
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base_parts = package.split(".")
                base_parts = base_parts[: len(base_parts) - (node.level - 1)]
                base = ".".join(base_parts)
                source = f"{base}.{node.module}" if node.module else base
            else:
                source = node.module or ""
            found.add(source)
            found.update(f"{source}.{alias.name}" for alias in node.names)
    return found


def test_no_tracked_module_other_than_an_init_is_zero_bytes():
    modules = _tracked("assemblyzero/*.py")
    empty = [
        str(path.relative_to(REPO_ROOT))
        for path in modules
        if path.name != "__init__.py" and path.stat().st_size == 0
    ]
    assert len(modules) > 100, f"only {len(modules)} tracked modules found"
    assert empty == [], f"tracked zero-byte module(s): {empty}"


def test_the_empty_orchestrator_module_does_not_exist():
    assert not DEAD_PATH.exists(), f"{DEAD_PATH} still exists"


def test_nothing_imports_the_removed_orchestrator_module():
    files = _tracked("assemblyzero/*.py", "tools/*.py", "tests/*.py")
    importers = [
        str(path.relative_to(REPO_ROOT))
        for path in files
        if path.exists() and DEAD_MODULE in _imported_modules(path)
    ]
    assert len(files) > 100, f"only {len(files)} tracked files parsed"
    assert importers == [], f"{DEAD_MODULE} is imported by: {importers}"


def test_the_importer_reader_sees_each_import_form(tmp_path):
    """The checker above is only as good as its reader: each form that would
    import the dead module is recognised, in real files laid out as the
    package is, and a mention in a string or a comment is not."""
    package = tmp_path / "assemblyzero" / "workflows" / "orchestrator"
    package.mkdir(parents=True)
    importing = {
        "absolute.py": "import assemblyzero.workflows.orchestrator.orchestrator\n",
        "from_package.py": "from assemblyzero.workflows.orchestrator import orchestrator\n",
        "from_module.py": "from assemblyzero.workflows.orchestrator.orchestrator import x\n",
        "relative_sibling.py": "from . import orchestrator\n",
        "relative_module.py": "from .orchestrator import y\n",
        "__init__.py": "from .orchestrator import z\n",
    }
    for name, source in importing.items():
        path = package / name
        path.write_text(source, encoding="utf-8")
        assert DEAD_MODULE in _imported_modules(path, tmp_path), name

    mention = package / "mention.py"
    mention.write_text(
        '# see assemblyzero.workflows.orchestrator.orchestrator\n'
        'NOTE = "assemblyzero.workflows.orchestrator.orchestrator"\n'
        "from . import graph\n",
        encoding="utf-8",
    )
    assert DEAD_MODULE not in _imported_modules(mention, tmp_path)
