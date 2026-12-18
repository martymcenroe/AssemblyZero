"""#5078: log consolidation never deletes or moves aside a line it did not read.

A live session appends to its shard each time it logs (``ReviewAuditLog.log``
opens the shard on every call), so a line can land after the consolidator has
read the shard and before it deletes it, or before it moves a bad shard aside.
A shard whose size changed since it was read is left in ``logs/active/``, with
the count of its bytes already merged recorded beside it, so the next run
merges only the lines after them: every line reaches the history exactly once.

Real files in ``tmp_path``, the real ``consolidate`` and the real
``ReviewAuditLog`` writer. The one seam is ``read_shard``: it is wrapped so the
live session's append lands right after the real read returns, which is the
window the race needs; the read itself and everything after it run unchanged.
The autouse ``operator_alerts`` fixture records alerts.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import tools.consolidate_logs as consolidate_mod
from assemblyzero.core.audit import ReviewAuditLog
from assemblyzero.core.config import DEFAULT_AUDIT_LOG_PATH, LOGS_ACTIVE_DIR

GOOD_1 = {"timestamp": "2026-01-01T00:00:01Z", "node": "x"}
GOOD_2 = {"timestamp": "2026-01-01T00:00:02Z", "node": "x"}
GOOD_3 = {"timestamp": "2026-01-01T00:00:03Z", "node": "x"}


def _history(repo: Path) -> list[dict]:
    path = repo / DEFAULT_AUDIT_LOG_PATH
    text = path.read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _shard_lines(shard: Path) -> list[str]:
    return [line for line in shard.read_text(encoding="utf-8").splitlines() if line.strip()]


def _append_after_first_read(monkeypatch, shard: Path, append) -> list[int]:
    """Run ``append`` once, right after the real ``read_shard`` first reads ``shard``.

    Returns a list that holds one item once the append has run.
    """
    real_read = consolidate_mod.read_shard
    appended: list[int] = []

    def read_then_append(path, *args, **kwargs):
        result = real_read(path, *args, **kwargs)
        if Path(path) == shard and not appended:
            append()
            appended.append(1)
        return result

    monkeypatch.setattr(consolidate_mod, "read_shard", read_then_append)
    return appended


def _live_session(repo: Path) -> ReviewAuditLog:
    return ReviewAuditLog(repo_root=repo, session_id="live5078")


def test_a_clean_shard_that_grew_after_the_read_is_left_with_the_new_line(
    tmp_path, monkeypatch,
):
    session = _live_session(tmp_path)
    session.log(GOOD_1)
    session.log(GOOD_2)
    shard = session.shard_file
    appended = _append_after_first_read(monkeypatch, shard, lambda: session.log(GOOD_3))

    consolidate_mod.consolidate(tmp_path)

    assert appended == [1]
    assert shard.exists(), "the shard a live session appended to was deleted unread"
    assert json.loads(_shard_lines(shard)[-1]) == GOOD_3
    assert _history(tmp_path) == [GOOD_1, GOOD_2]


def test_the_next_run_merges_the_appended_line_once_and_the_earlier_lines_not_again(
    tmp_path, monkeypatch,
):
    session = _live_session(tmp_path)
    session.log(GOOD_1)
    session.log(GOOD_2)
    shard = session.shard_file
    _append_after_first_read(monkeypatch, shard, lambda: session.log(GOOD_3))
    consolidate_mod.consolidate(tmp_path)

    consolidate_mod.consolidate(tmp_path)

    assert _history(tmp_path) == [GOOD_1, GOOD_2, GOOD_3]
    assert not shard.exists()
    # Nothing is left behind in logs/active/ once the shard is merged.
    assert sorted(p.name for p in (tmp_path / LOGS_ACTIVE_DIR).iterdir()) == []


def test_a_bad_shard_that_grew_after_the_read_keeps_no_new_line_only_in_bad(
    tmp_path, monkeypatch, operator_alerts,
):
    session = _live_session(tmp_path)
    shard = session.shard_file
    shard.write_bytes(
        (json.dumps(GOOD_1) + "\n").encode("utf-8")
        + b"not json\n"
        + (json.dumps(GOOD_2) + "\n").encode("utf-8")
    )
    _append_after_first_read(monkeypatch, shard, lambda: session.log(GOOD_3))

    # The shard grew after the read, so this run neither moves it aside nor
    # reports it: it is left whole for the next run.
    consolidate_mod.consolidate(tmp_path)
    assert shard.exists()
    assert _history(tmp_path) == [GOOD_1, GOOD_2]

    with pytest.raises(consolidate_mod._MalformedLinesKept):
        consolidate_mod.consolidate(tmp_path)

    assert _history(tmp_path) == [GOOD_1, GOOD_2, GOOD_3]
    aside = shard.with_name(shard.name + ".bad")
    assert not shard.exists()
    assert _shard_lines(aside) == [
        json.dumps(GOOD_1), "not json", json.dumps(GOOD_2), json.dumps(GOOD_3),
    ]
    assert len(operator_alerts) == 1


def test_a_line_cut_by_a_live_write_is_merged_whole_once_the_write_ends(
    tmp_path, monkeypatch, operator_alerts,
):
    session = _live_session(tmp_path)
    session.log(GOOD_1)
    shard = session.shard_file
    line_2 = (json.dumps(GOOD_2) + "\n").encode("utf-8")
    cut = len(line_2) // 2
    with open(shard, "ab") as f:
        f.write(line_2[:cut])

    def finish_the_write() -> None:
        with open(shard, "ab") as f:
            f.write(line_2[cut:])

    _append_after_first_read(monkeypatch, shard, finish_the_write)

    consolidate_mod.consolidate(tmp_path)
    assert _history(tmp_path) == [GOOD_1]
    assert shard.exists()

    consolidate_mod.consolidate(tmp_path)

    assert _history(tmp_path) == [GOOD_1, GOOD_2]
    assert not shard.exists()
    assert operator_alerts == []
