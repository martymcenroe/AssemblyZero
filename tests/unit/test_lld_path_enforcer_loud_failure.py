"""LLD and Implementation Spec path extraction (#3585, #4270).

#4270 supersedes the earlier won't-do on site 97: ``extract_paths_from_lld``
now parses BOTH LLD Section 2.1 (``### 2.1 Files Changed``) and the
implementation spec's Section 2 (``## 2. Files to Implement``, 4-column
``| Order | File | Change Type | Description |``), and raises
``FilesTableNotFoundError`` naming the headings it looked for whenever a
document has neither section instead of quietly reading absence as "no paths".
"""

from __future__ import annotations

import pytest

from assemblyzero.utils.lld_path_enforcer import (
    FilesTableNotFoundError,
    extract_paths_from_lld,
)

SPEC = """# Implementation Spec: Something

## 1. Overview

What it does.

## 2. Files to Implement

| Order | File | Change Type | Description |
|-------|------|-------------|-------------|
| 1 | `assemblyzero/thing.py` | Add | The thing |

## 3. Current State (for Modify/Delete files)

### 3.1 `pyproject.toml`
"""

LLD = """# 1 - Feature: Something

### 2.1 Files Changed

| File | Change Type | Description |
|------|-------------|-------------|
| `assemblyzero/thing.py` | Add | The thing |

### 2.2 Dependencies
"""

NO_TABLE_DOC = """# Notes

## 1. Overview

Just prose, no files table section.
"""


def test_97_a_spec_with_files_to_implement_yields_its_paths(operator_alerts):
    spec = extract_paths_from_lld(SPEC)

    assert spec["all_allowed_paths"] == {"assemblyzero/thing.py"}
    assert spec["implementation_files"] == ["assemblyzero/thing.py"]
    assert operator_alerts == []


def test_97_an_lld_with_section_2_1_yields_its_paths(operator_alerts):
    spec = extract_paths_from_lld(LLD)

    assert spec["all_allowed_paths"] == {"assemblyzero/thing.py"}


def test_97_a_document_with_no_files_table_raises_naming_headings():
    with pytest.raises(FilesTableNotFoundError) as excinfo:
        extract_paths_from_lld(NO_TABLE_DOC)
    msg = str(excinfo.value)
    assert "2. Files to Implement" in msg
    assert "2.1" in msg
