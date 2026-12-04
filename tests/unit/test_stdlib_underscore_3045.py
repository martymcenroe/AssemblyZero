"""An underscore-prefixed import is stdlib only when the stdlib names it (#3045).

`_is_stdlib_module` returned True for any name starting with `_`, so a
hallucinated `import _helpers` was waved through before the disk probe ran.
`sys.stdlib_module_names` already lists every underscore stdlib module.

The repository roots here are tmp_path folders with no pyproject.toml, so the
target-environment probe has nothing to ask and starts no process.
"""

from __future__ import annotations

from pathlib import Path

from assemblyzero.workflows.testing.nodes.implementation.import_validator import (
    _is_stdlib_module,
    validate_imports,
)


def test_invented_underscore_name_is_not_stdlib() -> None:
    assert _is_stdlib_module("_helpers") is False
    assert _is_stdlib_module("_shared") is False


def test_real_underscore_stdlib_names_stay_stdlib() -> None:
    for name in ("_thread", "_collections_abc", "_socket"):
        assert _is_stdlib_module(name) is True, name


def test_hallucinated_underscore_import_is_refused(tmp_path: Path) -> None:
    code = "import _helpers\n\n\ndef f():\n    return _helpers.x\n"

    valid, bad = validate_imports(code, "src/pkg/mod.py", tmp_path)

    assert valid is False
    assert bad == ["_helpers (line 1)"]


def test_hallucinated_underscore_from_import_is_refused(tmp_path: Path) -> None:
    code = "import os\nfrom _shared import config\n"

    valid, bad = validate_imports(code, "src/pkg/mod.py", tmp_path)

    assert valid is False
    assert bad == ["_shared (line 2)"]


def test_underscore_stdlib_and_known_third_party_imports_pass(tmp_path: Path) -> None:
    code = "import _thread\nimport _collections_abc\nfrom _pytest import fixtures\n"

    assert validate_imports(code, "tests/test_x.py", tmp_path) == (True, [])


def test_underscore_module_the_repository_has_resolves_on_disk(tmp_path: Path) -> None:
    (tmp_path / "_internal_helpers.py").write_text("X = 1\n", encoding="utf-8")
    code = "from _internal_helpers import X\n"

    assert validate_imports(code, "app.py", tmp_path) == (True, [])
