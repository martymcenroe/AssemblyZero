"""#2975: `_search_for_file` returns only the repository's own files.

The search used to `rglob` the whole repository and return the first hit, so a
file that exists only in an ignored or vendored tree (the gitignored `data/`,
a virtualenv, `node_modules`, `.git`) was handed to the drafter as related
code. Every test here builds a real directory tree in pytest's tmp_path.
"""
from __future__ import annotations

import importlib
import os
from pathlib import Path

import pytest

# The package re-exports the node function under the module's own name.
ac = importlib.import_module("assemblyzero.workflows.requirements.nodes.analyze_codebase")


def _write(path: Path, text: str = "x = 1\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.mark.parametrize(
    "vendored",
    [
        "data/replay/venv-stray-1/Lib/site-packages/pip/_internal/config.py",
        "data/config.py",
        ".venv/lib/python3.12/site-packages/pkg/config.py",
        "venv/lib/python3.12/site-packages/pkg/config.py",
        "node_modules/pkg/config.py",
        ".git/hooks/config.py",
        "src/pkg/__pycache__/config.py",
        "tools/vendor/lib/site-packages/pkg/config.py",
    ],
)
def test_r1_a_file_only_in_an_ignored_tree_is_not_found(tmp_path, vendored):
    repo = tmp_path / "repo"
    _write(repo / "README.md", "# repo\n")
    _write(repo / vendored)

    assert ac._search_for_file(repo.resolve(), "config.py") is None


def test_r1_the_first_party_copy_wins_over_a_vendored_one(tmp_path):
    repo = tmp_path / "repo"
    _write(repo / "data/replay/venv-stray-1/Lib/site-packages/pip/state.py")
    _write(repo / ".venv/lib/site-packages/pkg/state.py")
    first_party = _write(repo / "assemblyzero/workflows/state.py")

    found = ac._search_for_file(repo.resolve(), "state.py")

    assert found is not None
    assert found.resolve() == first_party.resolve()


def test_r2_the_shallowest_match_is_returned_not_the_first_one_walked(tmp_path):
    repo = tmp_path / "repo"
    _write(repo / "tools/deep/nested/parser.py")
    _write(repo / "aaa/bbb/ccc/ddd/parser.py")
    shallow = _write(repo / "src/parser.py")

    found = ac._search_for_file(repo.resolve(), "parser.py")

    assert found is not None
    assert found.resolve() == shallow.resolve()


def test_r2_equal_depth_matches_resolve_by_path_order(tmp_path):
    repo = tmp_path / "repo"
    _write(repo / "zeta/models.py")
    first = _write(repo / "alpha/models.py")
    _write(repo / "mid/models.py")

    found = ac._search_for_file(repo.resolve(), "models.py")

    assert found is not None
    assert found.resolve() == first.resolve()


def test_r3_a_file_outside_the_named_source_directories_is_still_found(tmp_path):
    """Recall is kept: the walk still starts at the root, pruned, not narrowed."""
    repo = tmp_path / "repo"
    wanted = _write(repo / "tools/helpers/widget_tool.py")

    found = ac._search_for_file(repo.resolve(), "widget_tool.py")

    assert found is not None
    assert found.resolve() == wanted.resolve()


def test_r3_a_data_package_below_the_top_level_is_first_party(tmp_path):
    """Only the repository's own top-level `data/` is the gitignored scratch tree."""
    repo = tmp_path / "repo"
    wanted = _write(repo / "src/app/data/loader.py")

    found = ac._search_for_file(repo.resolve(), "loader.py")

    assert found is not None
    assert found.resolve() == wanted.resolve()


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode-000 directory")
def test_r4_an_unreadable_first_party_directory_raises(tmp_path):
    """#3585 said a directory that cannot be walked raises; rglob swallowed a
    real PermissionError, so "not found" could still mean "not looked for"."""
    repo = tmp_path / "repo"
    _write(repo / "README.md", "# repo\n")
    locked = repo / "src" / "locked"
    locked.mkdir(parents=True)
    locked.chmod(0)
    try:
        with pytest.raises(PermissionError):
            ac._search_for_file(repo.resolve(), "widget.py")
    finally:
        locked.chmod(0o755)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode-000 directory")
def test_r4_an_unreadable_directory_inside_an_ignored_tree_is_never_entered(tmp_path):
    repo = tmp_path / "repo"
    wanted = _write(repo / "src/widget.py")
    locked = repo / "data" / "locked"
    locked.mkdir(parents=True)
    locked.chmod(0)
    try:
        found = ac._search_for_file(repo.resolve(), "widget.py")
    finally:
        locked.chmod(0o755)

    assert found is not None
    assert found.resolve() == wanted.resolve()


def test_r5_related_files_skip_a_vendored_match(tmp_path):
    """The node's caller: a keyword-matched name that exists only in vendored
    source contributes nothing to related_code."""
    repo = tmp_path / "repo"
    _write(repo / "README.md", "# repo\n")
    _write(repo / "data/replay/venv-stray-1/Lib/site-packages/pip/configuration.py")

    found = ac._find_related_files(
        repo.resolve(), "the configuration loader is wrong", "configuration.py\n"
    )

    assert found == []
