"""A file read says which of its outcomes it had (#2935).

``read_file_with_budget`` returned one empty result for a sensitive file, a
binary file, an absent path and a directory, so nothing could tell a policy skip
from a path that was not there. ``read_files_within_budget`` dropped every one
of them with no record above debug. ``parse_project_metadata`` caught
``Exception`` twice.

Each result now carries ``outcome``; the batch reader logs one WARNING naming
the listed paths that were missing or not a file, and keeps policy skips at
debug; the two config handlers name the errors their bodies raise. Real files
in ``tmp_path``, no mocks.
"""

from __future__ import annotations

import ast
import logging
from pathlib import Path

import pytest

from assemblyzero.utils import codebase_reader
from assemblyzero.utils.codebase_reader import (
    CodebaseReadError,
    FileReadResult,
    parse_project_metadata,
    read_file_with_budget,
    read_files_within_budget,
)

_LOGGER = "assemblyzero.utils.codebase_reader"


# ---------------------------------------------------------------------------
# R1: each result carries its outcome
# ---------------------------------------------------------------------------


def test_outcome_is_a_required_key():
    assert "outcome" in FileReadResult.__required_keys__


def test_each_path_returns_its_own_outcome(tmp_path):
    normal = tmp_path / "notes.md"
    normal.write_text("hello world", encoding="utf-8")
    secret = tmp_path / ".env"
    secret.write_text("TOKEN=x", encoding="utf-8")
    image = tmp_path / "logo.png"
    image.write_bytes(b"\x89PNG\r\n")
    absent = tmp_path / "absent.md"
    folder = tmp_path / "docs"
    folder.mkdir()

    read = read_file_with_budget(normal)
    sensitive = read_file_with_budget(secret)
    binary = read_file_with_budget(image)
    missing = read_file_with_budget(absent)
    not_a_file = read_file_with_budget(folder)

    assert read["outcome"] == "read"
    assert sensitive["outcome"] == "skipped_sensitive"
    assert binary["outcome"] == "skipped_binary"
    assert missing["outcome"] == "missing"
    assert not_a_file["outcome"] == "not_a_file"

    # The existing values for each stay as they were.
    assert read["content"] == "hello world"
    assert read["token_estimate"] == len("hello world") // 4
    for empty in (sensitive, binary, missing, not_a_file):
        assert empty["content"] == ""
        assert empty["token_estimate"] == 0
        assert empty["truncated"] is False


def test_a_truncated_read_is_still_read(tmp_path):
    big = tmp_path / "big.md"
    big.write_text("x" * 400, encoding="utf-8")

    result = read_file_with_budget(big, max_tokens=10)

    assert result["truncated"] is True
    assert result["outcome"] == "read"


def test_an_empty_file_is_read_with_no_content(tmp_path):
    empty = tmp_path / "empty.md"
    empty.write_text("", encoding="utf-8")

    result = read_file_with_budget(empty)

    assert result["outcome"] == "read"
    assert result["content"] == ""


# ---------------------------------------------------------------------------
# R2: the batch reader records what it dropped
# ---------------------------------------------------------------------------


def _warnings(caplog) -> list[logging.LogRecord]:
    return [
        r for r in caplog.records
        if r.name == _LOGGER and r.levelno == logging.WARNING
    ]


def test_dropped_missing_and_not_a_file_paths_are_named_at_warning(tmp_path, caplog):
    good = tmp_path / "README.md"
    good.write_text("readme text", encoding="utf-8")
    absent = tmp_path / "gone.md"
    folder = tmp_path / "src"
    folder.mkdir()
    secret = tmp_path / ".env"
    secret.write_text("TOKEN=x", encoding="utf-8")
    image = tmp_path / "logo.png"
    image.write_bytes(b"\x89PNG\r\n")

    with caplog.at_level(logging.DEBUG, logger=_LOGGER):
        results = read_files_within_budget([good, absent, folder, secret, image])

    assert [r["path"] for r in results] == [str(good)]

    warnings = _warnings(caplog)
    assert len(warnings) == 1, [r.getMessage() for r in warnings]
    message = warnings[0].getMessage()
    assert str(absent) in message
    assert str(folder) in message
    assert str(secret) not in message
    assert str(image) not in message

    assert all(r["outcome"] == "read" for r in results)


def test_policy_skips_stay_below_warning(tmp_path, caplog):
    secret = tmp_path / ".env"
    secret.write_text("TOKEN=x", encoding="utf-8")
    image = tmp_path / "logo.png"
    image.write_bytes(b"\x89PNG\r\n")
    good = tmp_path / "README.md"
    good.write_text("readme text", encoding="utf-8")

    with caplog.at_level(logging.DEBUG, logger=_LOGGER):
        results = read_files_within_budget([secret, image, good])

    assert [r["path"] for r in results] == [str(good)]
    assert _warnings(caplog) == []


# ---------------------------------------------------------------------------
# R3: the two config handlers name the errors they mean
# ---------------------------------------------------------------------------


def _broad(node: ast.expr | None) -> bool:
    if node is None:
        return True
    names = node.elts if isinstance(node, ast.Tuple) else [node]
    return any(
        isinstance(n, ast.Name) and n.id in {"Exception", "BaseException"}
        for n in names
    )


def test_no_handler_catches_exception_or_is_bare():
    tree = ast.parse(Path(codebase_reader.__file__).read_text(encoding="utf-8"))
    broad = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.ExceptHandler) and _broad(node.type)
    ]
    assert broad == []


@pytest.mark.parametrize(
    "text",
    [
        'project = "x"\n',  # [project] is a string: .get on a str
        '[project]\nname = "p"\ndependencies = 5\n',  # iterating an int
        'tool = "x"\n',  # [tool] is a string: .get on a str
        '[tool]\npoetry = "x"\n',  # [tool.poetry] is a string
    ],
    ids=["project-str", "deps-int", "tool-str", "poetry-str"],
)
def test_a_malformed_pyproject_shape_raises_naming_the_file(tmp_path, text):
    (tmp_path / "pyproject.toml").write_text(text, encoding="utf-8")

    with pytest.raises(CodebaseReadError, match="pyproject.toml"):
        parse_project_metadata(tmp_path)


def test_a_pyproject_not_in_utf8_raises_naming_the_file(tmp_path):
    (tmp_path / "pyproject.toml").write_bytes(b'[project]\nname = "\xff\xfe"\n')

    with pytest.raises(CodebaseReadError, match="pyproject.toml"):
        parse_project_metadata(tmp_path)


def test_a_pyproject_that_is_a_directory_raises_naming_the_file(tmp_path):
    (tmp_path / "pyproject.toml").mkdir()

    with pytest.raises(CodebaseReadError, match="pyproject.toml"):
        parse_project_metadata(tmp_path)


@pytest.mark.parametrize(
    "text",
    ["5", "null", '["name"]', '"name-only"'],
    ids=["int", "null", "list", "str"],
)
def test_a_package_json_that_is_not_an_object_raises_naming_the_file(tmp_path, text):
    (tmp_path / "package.json").write_text(text, encoding="utf-8")

    with pytest.raises(CodebaseReadError, match="package.json"):
        parse_project_metadata(tmp_path)


def test_a_package_json_not_in_utf8_raises_naming_the_file(tmp_path):
    (tmp_path / "package.json").write_bytes(b'{"name": "\xff\xfe"}')

    with pytest.raises(CodebaseReadError, match="package.json"):
        parse_project_metadata(tmp_path)


def test_a_package_json_that_is_a_directory_raises_naming_the_file(tmp_path):
    (tmp_path / "package.json").mkdir()

    with pytest.raises(CodebaseReadError, match="package.json"):
        parse_project_metadata(tmp_path)


def test_a_package_json_with_non_object_dependencies_is_already_guarded(tmp_path):
    (tmp_path / "package.json").write_text(
        '{"name": "app", "dependencies": 5}', encoding="utf-8"
    )

    assert parse_project_metadata(tmp_path) == {"name": "app"}
