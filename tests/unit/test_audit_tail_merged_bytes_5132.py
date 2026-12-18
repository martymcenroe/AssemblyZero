"""#5132: ReviewAuditLog reads a left shard's merged lines once.

A shard that grew while the consolidator ran stays in ``logs/active/`` with the
count of its bytes already in the history recorded in ``<shard>.merged``. Until
the next consolidation, ``tail``, ``__iter__`` and ``count`` skip those bytes.
Real files in ``tmp_path``; no mocks.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from assemblyzero.core import audit
from assemblyzero.core.audit import ReviewAuditLog
from tools.consolidate_logs import _merged_bytes as consolidator_merged_bytes

E1 = {"timestamp": "2026-01-01T00:00:01Z", "node": "a"}
E2 = {"timestamp": "2026-01-01T00:00:02Z", "node": "b"}
E3 = {"timestamp": "2026-01-01T00:00:03Z", "node": "c"}


def _lines(*entries: dict) -> str:
    return "".join(json.dumps(e) + "\n" for e in entries)


def _setup(tmp_path: Path) -> tuple[ReviewAuditLog, Path]:
    log = ReviewAuditLog(repo_root=tmp_path, session_id="abcd1234")
    log.history_file.parent.mkdir(parents=True, exist_ok=True)
    log.history_file.write_text(_lines(E1, E2), encoding="utf-8")
    shard = log.active_dir / "s1.jsonl"
    shard.write_text(_lines(E1, E2, E3), encoding="utf-8")
    return log, shard


def _record(shard: Path, text: str) -> Path:
    record = shard.with_name(shard.name + ".merged")
    record.write_text(text, encoding="utf-8")
    return record


def test_tail_skips_merged_bytes_once_each(tmp_path: Path) -> None:
    log, shard = _setup(tmp_path)
    _record(shard, f"{len(_lines(E1, E2).encode())}\n")
    assert log.tail(n=0) == [E1, E2, E3]
    assert list(log) == [E1, E2, E3]
    assert log.count() == 3


def test_shard_without_record_is_read_whole(tmp_path: Path) -> None:
    log, _ = _setup(tmp_path)
    assert len(log.tail(n=0)) == 5


@pytest.mark.parametrize("text", ["abc\n", "-1\n", "", "1.5", "٣"])
def test_record_not_a_byte_count_raises_naming_it(tmp_path: Path, text: str) -> None:
    log, shard = _setup(tmp_path)
    record = _record(shard, text)
    with pytest.raises(ValueError, match="s1.jsonl.merged"):
        log.tail(n=0)
    assert str(record) in _message(log)


def test_record_past_shard_end_raises_naming_it(tmp_path: Path) -> None:
    log, shard = _setup(tmp_path)
    record = _record(shard, f"{shard.stat().st_size + 1}\n")
    assert str(record) in _message(log)


def test_bad_line_after_merged_bytes_names_its_file_line(tmp_path: Path) -> None:
    log, shard = _setup(tmp_path)
    shard.write_text(_lines(E1, E2) + "not json\n", encoding="utf-8")
    _record(shard, f"{len(_lines(E1, E2).encode())}\n")
    with pytest.raises(ValueError, match="line 3 "):
        log.tail(n=0)


def test_consolidator_and_log_share_one_reader() -> None:
    assert consolidator_merged_bytes is audit.merged_bytes


def _message(log: ReviewAuditLog) -> str:
    with pytest.raises(ValueError) as info:
        log.tail(n=0)
    return str(info.value)
