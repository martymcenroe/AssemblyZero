"""A backfill record with no timestamp stops the run instead of being filed under today (#3128).

An unparseable timestamp already raised (#4665). A missing or empty one now
raises too, naming the file and line, in the friction and workflow parsers,
so the run exits 1 with one alert and writes nothing.

Only the AWS boundary (``_get_dynamo_client``) is replaced, by a recorder,
and the emitter's GitHub user lookup, which runs ``gh auth status`` and so
reaches GitHub. The parsers run on real files in ``tmp_path``.

Issue: #3128
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import assemblyzero.telemetry.emitter as emitter_mod
import tools.backfill_telemetry as telem_mod

TS = "2026-01-02T03:04:05+00:00"
USAGE_TWO_LINES = (
    f"{TS}\tmode\t/work/repo-a\t1.0\n"
    f"{TS}\tmode\t/work/repo-b\t1.0\n"
)


@pytest.fixture(autouse=True)
def _no_github_lookup(monkeypatch):
    monkeypatch.setattr(emitter_mod, "detect_github_user", lambda: "test-user")


class _Recorder:
    """Stands in for the DynamoDB client: records every put_item."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def put_item(self, Item):  # noqa: N803 - boto3's keyword
        self.calls.append(Item)


@pytest.mark.parametrize(
    "record",
    [{"type": "permission_prompt"}, {"type": "permission_prompt", "ts": ""}],
    ids=["absent01", "empty01"],
)
def test_friction_record_without_timestamp_raises(tmp_path, record):
    fdir = tmp_path / "friction"
    fdir.mkdir()
    log = fdir / "friction-1.jsonl"
    log.write_text(json.dumps(record) + "\n", encoding="utf-8")
    with pytest.raises(ValueError) as excinfo:
        telem_mod.parse_friction_logs(fdir)
    assert "missing timestamp" in str(excinfo.value)
    assert f"{log}:1" in str(excinfo.value)


def test_workflow_record_without_timestamp_raises(tmp_path):
    wdir = tmp_path / "workflow"
    wdir.mkdir()
    log = wdir / "run-1.jsonl"
    log.write_text(json.dumps({"verdict": "APPROVED"}) + "\n", encoding="utf-8")
    with pytest.raises(ValueError) as excinfo:
        telem_mod.parse_workflow_logs(wdir)
    assert "missing timestamp" in str(excinfo.value)
    assert f"{log}:1" in str(excinfo.value)


def test_run_with_untimed_friction_record_exits_1_and_writes_nothing(
    tmp_path, monkeypatch, capsys, operator_alerts
):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    real_parse = telem_mod.parse_usage_log

    def parse(path: Path) -> list[dict]:
        # The usage log is written at the path the backfill reads under HOME.
        if not path.exists():
            path.write_text(USAGE_TWO_LINES, encoding="utf-8")
        return real_parse(path)

    monkeypatch.setattr(telem_mod, "parse_usage_log", parse)
    fdir = tmp_path / "friction"
    fdir.mkdir()
    (fdir / "friction-1.jsonl").write_text(
        json.dumps({"type": "permission_prompt"}) + "\n", encoding="utf-8"
    )
    wdir = tmp_path / "workflow"
    wdir.mkdir()
    (wdir / "run-1.jsonl").write_text(
        json.dumps({"timestamp": TS, "verdict": "APPROVED"}) + "\n", encoding="utf-8"
    )
    rec = _Recorder()
    monkeypatch.setattr(telem_mod, "_get_dynamo_client", lambda: rec)

    rc = telem_mod.main(["--friction-logs", str(fdir), "--workflow-logs", str(wdir)])
    assert rc == 1
    assert "missing timestamp" in capsys.readouterr().err
    assert len(operator_alerts) == 1
    assert rec.calls == []
