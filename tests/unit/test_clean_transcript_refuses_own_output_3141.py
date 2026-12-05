"""#3141: clean_transcript refuses an input that is its own output.

`tools/clean_transcript.py` writes `<stem>.clean` and `<stem>.user` beside its
input with `with_suffix`, which replaces the last suffix. Run on its own
`.clean` or `.user` output, it used to write the result back over the input.
It now refuses, before reading anything, an input that is one of the two
output paths (by resolved path, or the same file through a link), with
`ERROR`, one alert and exit 1, so the original is never overwritten.

Each test runs the tool's real `main` in process on real files in tmp_path.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"


def _load_tool(filename: str, mod_name: str):
    spec = importlib.util.spec_from_file_location(mod_name, TOOLS_DIR / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


clean_transcript_mod = _load_tool("clean_transcript.py", "tool_3141_clean_transcript")

TRANSCRIPT = (
    "The operator asked for the build log of the nightly run.\n"
    "The agent read the log and found two failing tests.\n"
    "The agent read the log and found two failing tests.\n"
    "Both failures came from one missing fixture file.\n"
    "The fixture was restored and the run passed.\n"
)


def _first_run(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Write session.raw and clean it once; return (raw, clean, user)."""
    raw = tmp_path / "session.raw"
    raw.write_text(TRANSCRIPT, encoding="utf-8")
    rc = clean_transcript_mod.main([str(raw)])
    assert rc == 0
    return raw, tmp_path / "session.clean", tmp_path / "session.user"


def test_f_first_run_writes_clean_and_user_and_leaves_the_raw(tmp_path, operator_alerts):
    raw, clean, user = _first_run(tmp_path)
    assert clean.is_file()
    assert user.is_file()
    assert raw.read_bytes() == TRANSCRIPT.encode("utf-8")
    assert operator_alerts == []


def test_g_rerun_on_the_clean_output_is_refused_and_overwrites_nothing(
    tmp_path, capsys, operator_alerts,
):
    raw, clean, user = _first_run(tmp_path)
    clean_before, user_before = clean.read_bytes(), user.read_bytes()
    capsys.readouterr()

    rc = clean_transcript_mod.main([str(clean)])

    err = capsys.readouterr().err
    assert rc == 1
    assert "ERROR" in err
    assert "session.clean" in err
    assert len(operator_alerts) == 1
    assert clean.read_bytes() == clean_before
    assert user.read_bytes() == user_before
    assert raw.read_bytes() == TRANSCRIPT.encode("utf-8")


def test_h_rerun_on_the_user_output_is_refused_and_overwrites_nothing(
    tmp_path, capsys, operator_alerts,
):
    _raw, clean, user = _first_run(tmp_path)
    clean_before, user_before = clean.read_bytes(), user.read_bytes()
    capsys.readouterr()

    rc = clean_transcript_mod.main([str(user)])

    err = capsys.readouterr().err
    assert rc == 1
    assert "ERROR" in err
    assert "session.user" in err
    assert len(operator_alerts) == 1
    assert clean.read_bytes() == clean_before
    assert user.read_bytes() == user_before


def test_i_an_output_linked_to_the_input_is_refused(tmp_path, capsys, operator_alerts):
    raw = tmp_path / "session.raw"
    raw.write_text(TRANSCRIPT, encoding="utf-8")
    (tmp_path / "session.clean").symlink_to(raw)

    rc = clean_transcript_mod.main([str(raw)])

    assert rc == 1
    assert "ERROR" in capsys.readouterr().err
    assert len(operator_alerts) == 1
    assert raw.read_bytes() == TRANSCRIPT.encode("utf-8")
    assert not (tmp_path / "session.user").exists()


def test_j_a_name_holding_clean_is_not_refused(tmp_path, operator_alerts):
    raw = tmp_path / "session.clean.raw"
    raw.write_text(TRANSCRIPT, encoding="utf-8")

    rc = clean_transcript_mod.main([str(raw)])

    assert rc == 0
    assert (tmp_path / "session.clean.clean").is_file()
    assert (tmp_path / "session.clean.user").is_file()
    assert raw.read_bytes() == TRANSCRIPT.encode("utf-8")
    assert operator_alerts == []
