"""#3144: log consolidation merges a shard's good lines and keeps a bad shard aside.

A shard line that is not valid UTF-8, not valid JSON, or not a JSON object is
counted, not merged. The shard's good lines land in the history, the whole
shard is moved aside to ``<name>.bad`` in ``logs/active/`` (which the
``*.jsonl`` glob no longer reads), and the run prints ``ERROR:`` with the
counts, alerts once and raises ``_MalformedLinesKept``; ``main`` exits 1. A
malformed line in the history file still refuses the whole run (#4036).

Real files in ``tmp_path``, the real ``consolidate``, ``main`` and
``ReviewAuditLog``, and a real ``git init`` for ``main``'s ``git rev-parse``;
nothing is patched. The autouse ``operator_alerts`` fixture records alerts.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

import tools.consolidate_logs as consolidate_mod
from assemblyzero.core.audit import ReviewAuditLog
from assemblyzero.core.config import DEFAULT_AUDIT_LOG_PATH, LOGS_ACTIVE_DIR

GOOD_1 = {"timestamp": "2026-01-01T00:00:01Z", "node": "x"}
GOOD_2 = {"timestamp": "2026-01-01T00:00:02Z", "node": "x"}
GOOD_3 = {"timestamp": "2026-01-01T00:00:03Z", "node": "x"}
GOOD_4 = {"timestamp": "2026-01-01T00:00:04Z", "node": "x"}
# A process killed mid-write: the last line is cut and has no newline.
TRUNCATED = b'{"timestamp": "2026-01-01T00:00:03Z", "node": "x"'


def _line(entry: dict) -> bytes:
    return (json.dumps(entry) + "\n").encode("utf-8")


# Two good lines and a truncated third (case a).
SHARD_A = _line(GOOD_1) + _line(GOOD_2) + TRUNCATED


def _shard(repo: Path, name: str, body: bytes) -> Path:
    active = repo / LOGS_ACTIVE_DIR
    active.mkdir(parents=True, exist_ok=True)
    shard = active / name
    shard.write_bytes(body)
    return shard


def _history_path(repo: Path) -> Path:
    return repo / DEFAULT_AUDIT_LOG_PATH


def _history(repo: Path) -> list[dict]:
    text = _history_path(repo).read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _git_init(repo: Path) -> None:
    subprocess.run(["git", "init", "-q", str(repo)], check=True)


def test_a_truncated_line_is_counted_good_lines_merge_shard_kept_aside(
    tmp_path, operator_alerts, capsys,
):
    shard = _shard(tmp_path, "shard_001.jsonl", SHARD_A)

    with pytest.raises(
        consolidate_mod._MalformedLinesKept, match="shard_001.jsonl",
    ) as info:
        consolidate_mod.consolidate(tmp_path)

    assert _history(tmp_path) == [GOOD_1, GOOD_2]
    assert not shard.exists()
    aside = tmp_path / LOGS_ACTIVE_DIR / "shard_001.jsonl.bad"
    assert aside.read_bytes() == SHARD_A
    err = capsys.readouterr().err
    assert "ERROR" in err
    assert "1 malformed" in err
    assert "line 3" in err
    assert "shard_001.jsonl.bad" in err
    assert len(operator_alerts) == 1
    assert info.value.merged == 2
    assert info.value.skipped == 1


def test_b_clean_shard_deleted_bad_shard_aside_history_sorted(
    tmp_path, operator_alerts,
):
    clean = _shard(tmp_path, "shard_001.jsonl", _line(GOOD_2))
    bad = _shard(
        tmp_path, "shard_002.jsonl", _line(GOOD_3) + b"{not json\n" + _line(GOOD_1),
    )

    with pytest.raises(consolidate_mod._MalformedLinesKept, match="shard_002.jsonl"):
        consolidate_mod.consolidate(tmp_path)

    assert not clean.exists()
    assert not (tmp_path / LOGS_ACTIVE_DIR / "shard_001.jsonl.bad").exists()
    assert not bad.exists()
    assert (tmp_path / LOGS_ACTIVE_DIR / "shard_002.jsonl.bad").exists()
    assert _history(tmp_path) == [GOOD_1, GOOD_2, GOOD_3]
    assert len(operator_alerts) == 1


def test_c_only_line_malformed_no_history_shard_aside(tmp_path, operator_alerts):
    shard = _shard(tmp_path, "shard_001.jsonl", TRUNCATED)

    with pytest.raises(consolidate_mod._MalformedLinesKept) as info:
        consolidate_mod.consolidate(tmp_path)

    assert not _history_path(tmp_path).exists()
    assert not shard.exists()
    assert (tmp_path / LOGS_ACTIVE_DIR / "shard_001.jsonl.bad").read_bytes() == TRUNCATED
    assert len(operator_alerts) == 1
    assert info.value.merged == 0
    assert info.value.skipped == 1


def test_d_line_cut_inside_multibyte_character_is_malformed(
    tmp_path, operator_alerts,
):
    cut = b'{"timestamp": "2026-01-01T00:00:02Z", "note": "caf\xc3'
    _shard(tmp_path, "shard_001.jsonl", _line(GOOD_1) + cut)

    with pytest.raises(consolidate_mod._MalformedLinesKept) as info:
        consolidate_mod.consolidate(tmp_path)

    assert info.value.skipped == 1
    assert info.value.merged == 1
    assert _history(tmp_path) == [GOOD_1]
    assert len(operator_alerts) == 1


def test_e_line_that_is_not_an_object_is_malformed(
    tmp_path, operator_alerts, capsys,
):
    _shard(tmp_path, "shard_001.jsonl", _line(GOOD_1) + b"[1, 2]\n" + _line(GOOD_2))

    with pytest.raises(consolidate_mod._MalformedLinesKept) as info:
        consolidate_mod.consolidate(tmp_path)

    assert info.value.skipped == 1
    assert _history(tmp_path) == [GOOD_1, GOOD_2]
    assert "line 2" in capsys.readouterr().err
    assert len(operator_alerts) == 1


def test_f_bad_file_is_not_read_again_and_never_overwritten(
    tmp_path, operator_alerts,
):
    _shard(tmp_path, "shard_001.jsonl", SHARD_A)
    with pytest.raises(consolidate_mod._MalformedLinesKept):
        consolidate_mod.consolidate(tmp_path)

    # Second run: only the .bad file is left, and the glob does not read it.
    assert consolidate_mod.consolidate(tmp_path) == 0
    assert len(_history(tmp_path)) == 2

    # A second bad shard of the same name goes to .bad2; .bad is unchanged.
    second = _line(GOOD_4) + b"{broken\n"
    _shard(tmp_path, "shard_001.jsonl", second)
    with pytest.raises(consolidate_mod._MalformedLinesKept):
        consolidate_mod.consolidate(tmp_path)

    active = tmp_path / LOGS_ACTIVE_DIR
    assert (active / "shard_001.jsonl.bad").read_bytes() == SHARD_A
    assert (active / "shard_001.jsonl.bad2").read_bytes() == second
    assert not (active / "shard_001.jsonl").exists()
    assert _history(tmp_path) == [GOOD_1, GOOD_2, GOOD_4]
    assert len(operator_alerts) == 2


def test_g_audit_log_tail_reads_after_bad_shard_is_kept_aside(
    tmp_path, operator_alerts,
):
    _shard(tmp_path, "shard_001.jsonl", SHARD_A)
    with pytest.raises(consolidate_mod._MalformedLinesKept):
        consolidate_mod.consolidate(tmp_path)

    entries = ReviewAuditLog(repo_root=tmp_path).tail(n=10)

    assert entries == [GOOD_1, GOOD_2]


def test_h_main_prints_counts_and_exits_1_on_malformed_line(
    tmp_path, monkeypatch, operator_alerts, capsys,
):
    _git_init(tmp_path)
    monkeypatch.chdir(tmp_path)
    _shard(tmp_path, "shard_001.jsonl", SHARD_A)

    rc = consolidate_mod.main()

    assert rc == 1
    out = capsys.readouterr().out
    assert (
        "Consolidated 1 audit shard(s): 2 entries merged, "
        "1 malformed line(s) skipped"
    ) in out
    assert len(operator_alerts) == 1


def test_h_main_clean_shard_exits_0_and_reports_zero_skipped(
    tmp_path, monkeypatch, operator_alerts, capsys,
):
    _git_init(tmp_path)
    monkeypatch.chdir(tmp_path)
    _shard(tmp_path, "shard_001.jsonl", _line(GOOD_1) + _line(GOOD_2))

    rc = consolidate_mod.main()

    assert rc == 0
    out = capsys.readouterr().out
    assert (
        "Consolidated 1 audit shard(s): 2 entries merged, "
        "0 malformed line(s) skipped"
    ) in out
    assert operator_alerts == []


def test_i_malformed_history_line_still_refuses_whole_run(
    tmp_path, operator_alerts,
):
    history = _history_path(tmp_path)
    history.parent.mkdir(parents=True, exist_ok=True)
    history.write_text("{bad history line\n", encoding="utf-8")
    shard_1 = _shard(tmp_path, "shard_001.jsonl", _line(GOOD_1))
    shard_2 = _shard(tmp_path, "shard_002.jsonl", SHARD_A)

    with pytest.raises(ValueError, match="review_history.jsonl"):
        consolidate_mod.consolidate(tmp_path)

    assert shard_1.read_bytes() == _line(GOOD_1)
    assert shard_2.read_bytes() == SHARD_A
    assert sorted(p.name for p in (tmp_path / LOGS_ACTIVE_DIR).iterdir()) == [
        "shard_001.jsonl",
        "shard_002.jsonl",
    ]
    assert history.read_text(encoding="utf-8") == "{bad history line\n"
