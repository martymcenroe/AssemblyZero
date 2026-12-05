"""The telemetry backfill previews by default and keys each event by its source line (#3127).

Requirement 1: the bare command previews and writes nothing; ``--apply`` is
the opt-in write; ``--dry-run`` stays accepted and means the default; both
together are a usage error. Requirement 2: ``sk`` is derived from the
parser's source tag, the file name, the line number and the line, so a second
``--apply`` run overwrites every item instead of inserting a parallel set.

Only the AWS boundary (``_get_dynamo_client``) is replaced, by a recorder,
and the emitter's GitHub user lookup, which runs ``gh auth status`` and so
reaches GitHub. The parsers run on real files in ``tmp_path``, except where a
case stubs them exactly as the 4662 file's 501-504 does.

Issue: #3127
"""

from __future__ import annotations

import hashlib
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
HEX = set("0123456789abcdef")


@pytest.fixture(autouse=True)
def _no_github_lookup(monkeypatch):
    monkeypatch.setattr(emitter_mod, "detect_github_user", lambda: "test-user")


class _Recorder:
    """Stands in for the DynamoDB client: records every put_item by its key."""

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.items: dict[tuple[str, str], dict] = {}

    def put_item(self, Item):  # boto3's keyword
        self.calls.append(Item)
        self.items[(Item["pk"], Item["sk"])] = Item


def _stub_parsers(monkeypatch) -> _Recorder:
    event = {
        "event_type": "session.start",
        "timestamp": TS,
        "repo": "repo-a",
        "pk": "REPO#repo-a",
        "sk": f"EVENT#{TS}#000000000000",
    }
    monkeypatch.setattr(telem_mod, "parse_usage_log", lambda _p: [event])
    monkeypatch.setattr(telem_mod, "parse_friction_logs", lambda _p: [])
    monkeypatch.setattr(telem_mod, "parse_workflow_logs", lambda _p: [])
    rec = _Recorder()
    monkeypatch.setattr(telem_mod, "_get_dynamo_client", lambda: rec)
    return rec


def _dir_args(tmp_path: Path) -> list[str]:
    d1 = tmp_path / "friction"
    d2 = tmp_path / "workflow"
    d1.mkdir()
    d2.mkdir()
    return ["--friction-logs", str(d1), "--workflow-logs", str(d2)]


def _usage_log_under_home(monkeypatch, home: Path, text: str) -> list[Path]:
    """Write the usage log at the path the backfill reads under HOME, then run the real parser."""
    real_parse = telem_mod.parse_usage_log
    seen: list[Path] = []

    def parse(path: Path) -> list[dict]:
        seen.append(path)
        if not path.exists():
            path.write_text(text, encoding="utf-8")
        return real_parse(path)

    monkeypatch.setattr(telem_mod, "parse_usage_log", parse)
    return seen


def _assert_sk_shape(sk: str, ts: str) -> None:
    prefix = f"EVENT#{ts}#"
    assert sk.startswith(prefix), sk
    tail = sk[len(prefix):]
    assert len(tail) == 12 and set(tail) <= HEX, sk


# --- requirement 1: preview by default, --apply to write -------------------


def test_bare_run_previews_and_writes_nothing(tmp_path, monkeypatch, capsys):
    rec = _stub_parsers(monkeypatch)
    rc = telem_mod.main(_dir_args(tmp_path))
    out = capsys.readouterr().out
    assert rc == 0
    assert rec.calls == []
    assert "[DRY RUN]" in out
    assert "--apply" in out


def test_dry_run_flag_still_previews(tmp_path, monkeypatch, capsys):
    rec = _stub_parsers(monkeypatch)
    rc = telem_mod.main(["--dry-run", *_dir_args(tmp_path)])
    assert rc == 0
    assert rec.calls == []
    assert "[DRY RUN]" in capsys.readouterr().out


def test_apply_writes(tmp_path, monkeypatch, capsys):
    rec = _stub_parsers(monkeypatch)
    rc = telem_mod.main(["--apply", *_dir_args(tmp_path)])
    out = capsys.readouterr().out
    assert rc == 0
    assert len(rec.calls) == 1
    assert "[DRY RUN]" not in out
    assert "Backfill complete: 1 written" in out


def test_apply_with_dry_run_is_a_usage_error(tmp_path, monkeypatch, capsys):
    rec = _stub_parsers(monkeypatch)
    with pytest.raises(SystemExit) as excinfo:
        telem_mod.main(["--apply", "--dry-run", *_dir_args(tmp_path)])
    assert excinfo.value.code == 2
    # argparse's mutual-exclusion refusal, not an unknown-flag refusal.
    assert "not allowed with argument" in capsys.readouterr().err
    assert rec.calls == []


# --- requirement 2: sk derived from the source line -------------------------


def test_usage_log_sk_is_stable_and_per_line(tmp_path):
    log = tmp_path / "usage.log"
    log.write_text(USAGE_TWO_LINES, encoding="utf-8")
    first = [e["sk"] for e in telem_mod.parse_usage_log(log)]
    second = [e["sk"] for e in telem_mod.parse_usage_log(log)]
    assert first == second
    assert len(first) == 2 and first[0] != first[1]
    for sk in first:
        _assert_sk_shape(sk, TS)
    line1 = USAGE_TWO_LINES.splitlines()[0]
    # Source tag, file name, line number and line, joined by newlines.
    digest = hashlib.sha256(
        f"backfill:usage-log\nusage.log\n1\n{line1}".encode()
    ).hexdigest()[:12]
    assert first[0] == f"EVENT#{TS}#{digest}"


def test_friction_log_sk_is_stable(tmp_path):
    fdir = tmp_path / "friction"
    fdir.mkdir()
    (fdir / "friction-1.jsonl").write_text(json.dumps({"ts": TS}) + "\n", encoding="utf-8")
    first = [e["sk"] for e in telem_mod.parse_friction_logs(fdir)]
    second = [e["sk"] for e in telem_mod.parse_friction_logs(fdir)]
    assert first == second
    assert len(first) == 1
    _assert_sk_shape(first[0], TS)


def test_workflow_log_sk_is_stable(tmp_path):
    wdir = tmp_path / "workflow"
    wdir.mkdir()
    (wdir / "run-1.jsonl").write_text(
        json.dumps({"timestamp": TS, "verdict": "APPROVED"}) + "\n", encoding="utf-8"
    )
    first = [e["sk"] for e in telem_mod.parse_workflow_logs(wdir)]
    second = [e["sk"] for e in telem_mod.parse_workflow_logs(wdir)]
    assert first == second
    assert len(first) == 1
    _assert_sk_shape(first[0], TS)


def test_apply_twice_overwrites_instead_of_duplicating(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    seen = _usage_log_under_home(monkeypatch, home, USAGE_TWO_LINES)
    fdir = tmp_path / "friction"
    fdir.mkdir()
    (fdir / "friction-1.jsonl").write_text(json.dumps({"ts": TS}) + "\n", encoding="utf-8")
    wdir = tmp_path / "workflow"
    wdir.mkdir()
    (wdir / "run-1.jsonl").write_text(
        json.dumps({"timestamp": TS, "verdict": "APPROVED"}) + "\n", encoding="utf-8"
    )
    rec = _Recorder()
    monkeypatch.setattr(telem_mod, "_get_dynamo_client", lambda: rec)
    args = ["--apply", "--friction-logs", str(fdir), "--workflow-logs", str(wdir)]

    assert telem_mod.main(args) == 0
    assert len(rec.items) == 4
    assert telem_mod.main(args) == 0
    assert len(rec.calls) == 8
    assert len(rec.items) == 4
    assert len(seen) == 2 and {p.parent for p in seen} == {home}
