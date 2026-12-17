"""The passphrase box gives the secret's master worksheet number (#5115).

tools/_pat_session.py reads ~/.secrets/labels.json, non-secret metadata
mapping an encrypted file's name to its number on the operator's paper
worksheet, its label and the day the paper was made. A matching entry puts
`#NN <label>` and `Created <YYYY-MM-DD>.` in the box, the banner and an
`Unlocked` line; anything else leaves the text the box had before.

No test reads the operator's labels file: the root conftest points
DEFAULT_LABELS_PATH at a missing file under the run's temporary directory,
and every test here writes its own file under tmp_path. Every label is
invented. No gpg, gpg-agent or pinentry runs: subprocess.run is replaced.
"""

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

TOOLS_DIR = Path(__file__).resolve().parents[2] / "tools"
sys.path.insert(0, str(TOOLS_DIR))

import _pat_session

# Invented for these tests; no real worksheet line is copied here.
LABEL = "Invented paper label"
CREATED = "2026-01-02"
# Planted in every refused file: if the module printed any of the file's
# text, this is the text it would print.
PLANTED = "PLANTED-5115-FILE-TEXT"

SESSIONS = [
    pytest.param(_pat_session.classic_pat_session, "classic-pat.gpg",
                 _pat_session.SECRET_CLASSIC_PAT, id="classic_pat"),
    pytest.param(_pat_session.cerberus_pem_session, "cerberus-pem.gpg",
                 _pat_session.SECRET_CERBERUS_PEM, id="cerberus_pem"),
    pytest.param(_pat_session.pr_sentinel_app_session, "pr-sentinel-app.gpg",
                 _pat_session.SECRET_PR_SENTINEL_APP, id="pr_sentinel_app"),
    pytest.param(lambda path: _pat_session.gpg_secret_session(path, "read-only CI token"),
                 "token.gpg", "read-only CI token", id="gpg_secret"),
]


def _completed(stdout="", stderr="", returncode=0):
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


def _boundary():
    # mock-ok: subprocess boundary. gpg-agent answers the named box with the
    # passphrase in hex, then gpg decrypts; real ones would open a real box.
    return mock.Mock(side_effect=[_completed(stdout="OK 7479706564\n"), _completed(stdout="value")])


def _entry(num=8, label=LABEL, created=CREATED):
    return {"num": num, "label": label, "created": created}


@pytest.fixture
def labels_file(tmp_path, monkeypatch):
    """Write the labels file under tmp_path and point the module at it."""
    path = tmp_path / "labels.json"
    monkeypatch.setattr(_pat_session, "DEFAULT_LABELS_PATH", path)

    def write(content):
        if isinstance(content, bytes):
            path.write_bytes(content)
        elif isinstance(content, str):
            path.write_text(content, encoding="utf-8")
        else:
            path.write_text(json.dumps(content), encoding="utf-8")
        return path

    return write


def _secret(tmp_path, filename):
    secret_file = tmp_path / filename
    secret_file.write_bytes(b"fake gpg blob")
    return secret_file


# ---------------------------------------------------------------------------
# (a) A matching entry reaches the box, the banner and the Unlocked line
# ---------------------------------------------------------------------------

class TestMatchingEntry:

    @pytest.mark.parametrize("session, filename, name", SESSIONS)
    def test_number_label_and_date_reach_box_banner_and_unlocked_line(
            self, tmp_path, monkeypatch, capsys, labels_file, session, filename, name):
        labels_file({filename: _entry()})
        secret_file = _secret(tmp_path, filename)
        run_mock = _boundary()
        monkeypatch.setattr(_pat_session.subprocess, "run", run_mock)

        with session(secret_file) as value:
            assert value == "value"

        agent_input = run_mock.call_args_list[0].kwargs["input"]
        expected_box = (
            f"#08 {LABEL}\n{name}\n\nThe passphrase for the file {secret_file}.\n"
            f"Created {CREATED}."
        )
        assert f" {_pat_session._assuan(expected_box)}\n" in agent_input
        err = capsys.readouterr().err
        assert f"  worksheet: #08 {LABEL}. Created {CREATED}.\n" in err
        assert err.endswith(f"Unlocked #08 {LABEL}: {name}. Created {CREATED}. OK.\n")

    def test_the_exact_box_text_with_an_entry_and_a_reason(self):
        entry = _pat_session.WorksheetEntry(8, LABEL, CREATED)
        text = _pat_session._box_text(
            _pat_session.SECRET_CLASSIC_PAT, Path("/x/classic-pat.gpg"), "deploy it.", entry)
        assert text == (
            f"#08 {LABEL}\n"
            "GitHub classic PAT (admin scope)\n\n"
            f"The passphrase for the file {Path('/x/classic-pat.gpg')}.\n"
            f"Created {CREATED}.\n\n"
            "For: deploy it."
        )

    def test_a_three_digit_number_is_not_cut(self):
        assert _pat_session.WorksheetEntry(123, LABEL, CREATED).heading == f"#123 {LABEL}"

    def test_the_unlocked_line_comes_after_gpg_succeeds(self, tmp_path, monkeypatch, labels_file):
        labels_file({"classic-pat.gpg": _entry()})
        secret_file = _secret(tmp_path, "classic-pat.gpg")
        order: list[str] = []
        monkeypatch.setattr(_pat_session.subprocess, "run", lambda *a, **k: (
            order.append("subprocess"), _completed(stdout="OK 7479706564\n" if not order[1:] else "v"))[1])
        monkeypatch.setattr(_pat_session, "_announce_unlocked", lambda *a: order.append("unlocked"))

        with _pat_session.classic_pat_session(secret_file):
            pass

        assert order == ["subprocess", "subprocess", "unlocked"]

    def test_no_unlocked_line_when_the_decrypt_fails(self, tmp_path, monkeypatch, capsys, labels_file):
        labels_file({"classic-pat.gpg": _entry()})
        secret_file = _secret(tmp_path, "classic-pat.gpg")
        monkeypatch.setattr(_pat_session, "_ask_passphrase", lambda text, error, name: b"typed")
        # mock-ok: subprocess boundary; gpg refuses every passphrase.
        monkeypatch.setattr(_pat_session.subprocess, "run", mock.Mock(return_value=_completed(
            stderr="gpg: decryption failed: Bad session key", returncode=2)))

        with pytest.raises(RuntimeError), _pat_session.classic_pat_session(secret_file):
            pass

        assert "Unlocked" not in capsys.readouterr().err

    def test_the_labels_file_is_read_once_per_session_not_per_try(
            self, tmp_path, monkeypatch, labels_file):
        labels_file({"classic-pat.gpg": _entry()})
        secret_file = _secret(tmp_path, "classic-pat.gpg")
        reads: list[Path] = []
        real_read = _pat_session._read_labels
        monkeypatch.setattr(_pat_session, "_read_labels", lambda p: (reads.append(p), real_read(p))[1])
        monkeypatch.setattr(_pat_session, "_ask_passphrase", lambda text, error, name: b"typed")
        # mock-ok: subprocess boundary; one wrong passphrase, then the right one.
        monkeypatch.setattr(_pat_session.subprocess, "run", mock.Mock(side_effect=[
            _completed(stderr="gpg: decryption failed: Bad session key", returncode=2),
            _completed(stdout="value"),
        ]))

        with _pat_session.classic_pat_session(secret_file):
            pass

        assert len(reads) == 1

    def test_a_non_ascii_label_reaches_the_box_whole_and_stderr_as_escapes(
            self, tmp_path, monkeypatch, capsys, labels_file):
        label = "Invented label été"
        labels_file({"classic-pat.gpg": _entry(label=label)})
        secret_file = _secret(tmp_path, "classic-pat.gpg")
        run_mock = _boundary()
        monkeypatch.setattr(_pat_session.subprocess, "run", run_mock)

        with _pat_session.classic_pat_session(secret_file):
            pass

        agent_call = run_mock.call_args_list[0]
        assert _pat_session._assuan(f"#08 {label}") in agent_call.kwargs["input"]
        # Independent review, question b: the line goes to gpg-connect-agent as
        # UTF-8 whatever the locale's code page, never as other bytes.
        assert agent_call.args[0] == ["gpg-connect-agent"]
        assert agent_call.kwargs["encoding"] == "utf-8"
        assert "text" not in agent_call.kwargs
        err = capsys.readouterr().err
        err.encode("ascii")  # the stderr lines stay ASCII-only (#1853)
        assert "#08 Invented label \\xe9t\\xe9" in err


# ---------------------------------------------------------------------------
# The label is outside data on its way into an Assuan command
# ---------------------------------------------------------------------------

class TestAssuanEscaping:

    def test_percent_plus_and_spaces_are_escaped_in_the_command_line(
            self, tmp_path, monkeypatch, labels_file):
        labels_file({"classic-pat.gpg": _entry(label="50% off + two  spaces")})
        secret_file = _secret(tmp_path, "classic-pat.gpg")
        run_mock = _boundary()
        monkeypatch.setattr(_pat_session.subprocess, "run", run_mock)

        with _pat_session.classic_pat_session(secret_file):
            pass

        agent_input = run_mock.call_args_list[0].kwargs["input"]
        [command] = [line for line in agent_input.splitlines() if line.startswith("GET_PASSPHRASE")]
        assert " #08+50%25+off+%2B+two++spaces%0AGitHub+classic+PAT" in command
        assert "50% off" not in command and " + " not in command
        assert all(ord(c) >= 0x20 for c in command), "one command line, no control characters"


# ---------------------------------------------------------------------------
# (b) Absent, unmatched, unreadable or wrongly shaped: today's text, no file text
# ---------------------------------------------------------------------------

def _good(**overrides):
    return {"classic-pat.gpg": {**_entry(), **overrides}}


def _json(data) -> bytes:
    return json.dumps(data).encode("utf-8")


_GOOD_ENTRY_JSON = json.dumps(_entry())

REFUSED_FILES = [
    pytest.param(_json(_good(label=f"{PLANTED}\nsecond line")), id="label-line-feed"),
    pytest.param(_json(_good(label=f"{PLANTED}\rreturn")), id="label-carriage-return"),
    pytest.param(_json(_good(label=f"{PLANTED}\ttab")), id="label-tab"),
    pytest.param(_json(_good(label=f"{PLANTED}\x1b[31m")), id="label-escape-sequence"),
    pytest.param(_json(_good(label=f"{PLANTED}\x7f")), id="label-delete"),
    pytest.param(_json(_good(label=f"{PLANTED} sep")), id="label-line-separator"),
    pytest.param(_json(_good(label=f"{PLANTED}\u202eedis")), id="label-bidi-override"),
    pytest.param(_json(_good(label=f"{PLANTED}\u2029para")), id="label-paragraph-separator"),
    pytest.param(_json(_good(label=f"{PLANTED}\u0085nel")), id="label-next-line"),
    pytest.param(_json(_good(label=f"{PLANTED}\u200bzwsp")), id="label-zero-width-space"),
    pytest.param(_json(_good(label=f"{PLANTED}\ufeffbom")), id="label-zero-width-no-break"),
    pytest.param(_json(_good(created="2026\u201101\u201102")), id="created-non-ascii-hyphens"),
    pytest.param(_json(_good(label=f"{PLANTED}\x00nul")), id="label-nul"),
    pytest.param(_json(_good(label=PLANTED + "x" * 81)), id="label-over-80"),
    pytest.param(_json({PLANTED: _entry(label="")}), id="label-empty"),
    pytest.param(_json(_good()) + b" " + PLANTED.encode(), id="text-after-the-object"),
    pytest.param(_json({PLANTED: _entry(label="   ")}), id="label-blank"),
    pytest.param(_json({PLANTED: _entry(label=7)}), id="label-not-text"),
    pytest.param(_json({PLANTED: _entry(num=0)}), id="num-zero"),
    pytest.param(_json({PLANTED: _entry(num=1000)}), id="num-over-999"),
    pytest.param(_json({PLANTED: _entry(num=True)}), id="num-bool"),
    pytest.param(_json({PLANTED: _entry(num=3.0)}), id="num-float"),
    pytest.param(_json({PLANTED: _entry(num="3")}), id="num-text"),
    pytest.param(_json({PLANTED: _entry(created="2026-1-02")}), id="created-short"),
    pytest.param(_json({PLANTED: _entry(created="2026-02-30")}), id="created-no-such-day"),
    pytest.param(_json({PLANTED: _entry(created="02-01-2026")}), id="created-wrong-order"),
    pytest.param(_json({PLANTED: _entry(created="２０２６-01-02")}),
                 id="created-fullwidth-digits"),
    pytest.param(_json({PLANTED: _entry(created="0000-01-02")}), id="created-year-zero"),
    pytest.param(_json({"classic-pat.gpg": {**_entry(), "note": PLANTED}}), id="extra-key"),
    pytest.param(_json({PLANTED: {"num": 8, "label": LABEL}}), id="missing-key"),
    pytest.param(_json({"classic-pat.gpg": PLANTED}), id="entry-not-object"),
    pytest.param(_json([PLANTED]), id="top-level-list"),
    pytest.param(_json({f"{PLANTED}\n": _entry()}), id="name-line-feed"),
    pytest.param(_json({**_good(), "other.gpg": _entry(num=0, label=PLANTED)}),
                 id="one-bad-entry-refuses-the-file"),
    pytest.param(('{"classic-pat.gpg": ' + _GOOD_ENTRY_JSON + ', "classic-pat.gpg": {"num": 9, '
                  f'"label": "{PLANTED}", "created": "{CREATED}"' + "}}").encode(),
                 id="duplicate-name"),
    pytest.param(('{"classic-pat.gpg": ' + _GOOD_ENTRY_JSON + f', "{PLANTED}": NaN' + "}").encode(),
                 id="nan"),
    pytest.param(b'{"classic-pat.gpg": {"num": 8, "label": "' + PLANTED.encode()
                 + b' \xff", "created": "2026-01-02"}}', id="not-utf8"),
    pytest.param(b"\xef\xbb\xbf" + _json(_good(label=PLANTED)), id="utf8-bom"),
    pytest.param(f"{PLANTED} is not JSON".encode(), id="not-json"),
    pytest.param(b"[" * 30000 + PLANTED.encode() + b"]" * 30000, id="nested-too-deep"),
    pytest.param(_json(_good(label=PLANTED)) + b" " * _pat_session.LABELS_MAX_BYTES,
                 id="oversized"),
]


class TestRefusedFilesFallBack:

    @pytest.mark.parametrize("content", REFUSED_FILES)
    def test_a_refused_file_gives_no_entry_and_prints_none_of_it(
            self, capsys, labels_file, content, operator_alerts):
        path = labels_file(content)

        assert _pat_session._worksheet_entry(Path("/x/classic-pat.gpg")) is None

        captured = capsys.readouterr()
        assert captured.out == ""
        assert "Worksheet labels not used:" in captured.err
        assert PLANTED not in captured.err
        assert LABEL not in captured.err
        # Standard 0034: the refusal reaches the operator alert, naming the
        # file and the reason, and none of the file's text (independent review).
        [alert_call] = operator_alerts
        assert alert_call["where"] == "tools/_pat_session.py _worksheet_entry"
        assert str(path) in alert_call["cause"] and "was refused because" in alert_call["cause"]
        assert "no worksheet number" in alert_call["consequence"]
        assert not any(PLANTED in str(value) or LABEL in str(value) for value in alert_call.values())

    def test_an_absent_file_or_a_missing_entry_alerts_nobody(
            self, tmp_path, monkeypatch, labels_file, operator_alerts):
        monkeypatch.setattr(_pat_session, "DEFAULT_LABELS_PATH", tmp_path / "absent.json")
        assert _pat_session._worksheet_entry(Path("/x/classic-pat.gpg")) is None
        labels_file({"some-other-file.gpg": _entry()})
        assert _pat_session._worksheet_entry(Path("/x/classic-pat.gpg")) is None
        assert operator_alerts == []

    @pytest.mark.parametrize("session, filename, name", SESSIONS)
    def test_a_refused_file_leaves_the_box_as_it_was(
            self, tmp_path, monkeypatch, capsys, labels_file, session, filename, name):
        labels_file(_json({filename: _entry(label=f"{PLANTED}\nsecond line")}))
        secret_file = _secret(tmp_path, filename)
        run_mock = _boundary()
        monkeypatch.setattr(_pat_session.subprocess, "run", run_mock)

        with session(secret_file):
            pass

        plain = _pat_session._box_text(name, secret_file, None)
        assert f" {_pat_session._assuan(plain)}\n" in run_mock.call_args_list[0].kwargs["input"]
        assert PLANTED not in run_mock.call_args_list[0].kwargs["input"]
        captured = capsys.readouterr()
        assert PLANTED not in captured.out + captured.err
        assert "Unlocked" not in captured.err
        assert "worksheet:" not in captured.err

    def test_exactly_the_size_limit_is_still_read(self, labels_file):
        body = _json(_good())
        labels_file(body + b" " * (_pat_session.LABELS_MAX_BYTES - len(body)))
        entry = _pat_session._worksheet_entry(Path("/x/classic-pat.gpg"))
        assert entry == _pat_session.WorksheetEntry(8, LABEL, CREATED)

    def test_a_directory_is_not_a_regular_file(self, tmp_path, monkeypatch, capsys):
        folder = tmp_path / "labels.json"
        folder.mkdir()
        monkeypatch.setattr(_pat_session, "DEFAULT_LABELS_PATH", folder)
        assert _pat_session._worksheet_entry(Path("/x/classic-pat.gpg")) is None
        assert "Worksheet labels not used:" in capsys.readouterr().err

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFOs are POSIX")
    def test_a_fifo_is_refused_without_waiting_for_a_writer(self, tmp_path, monkeypatch, capsys):
        fifo = tmp_path / "labels.json"
        os.mkfifo(fifo)
        monkeypatch.setattr(_pat_session, "DEFAULT_LABELS_PATH", fifo)
        assert _pat_session._worksheet_entry(Path("/x/classic-pat.gpg")) is None
        assert "is not a regular file" in capsys.readouterr().err

    @pytest.mark.skipif(not os.path.exists(os.devnull) or sys.platform == "win32",
                        reason="a character device to link to")
    def test_a_link_to_a_device_is_refused(self, tmp_path, monkeypatch, capsys):
        link = tmp_path / "labels.json"
        link.symlink_to(os.devnull)
        monkeypatch.setattr(_pat_session, "DEFAULT_LABELS_PATH", link)
        assert _pat_session._worksheet_entry(Path("/x/classic-pat.gpg")) is None
        assert "is not a regular file" in capsys.readouterr().err

    @pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
    def test_a_dangling_link_is_reported_and_refused(self, tmp_path, monkeypatch, capsys):
        link = tmp_path / "labels.json"
        link.symlink_to(tmp_path / "gone.json")
        monkeypatch.setattr(_pat_session, "DEFAULT_LABELS_PATH", link)
        assert _pat_session._worksheet_entry(Path("/x/classic-pat.gpg")) is None
        assert "could not be opened or read" in capsys.readouterr().err

    @pytest.mark.skipif(sys.platform == "win32" or os.geteuid() == 0,
                        reason="POSIX permission bits, and root reads anything")
    def test_an_unreadable_file_is_reported_and_refused(self, capsys, labels_file):
        path = labels_file(_good(label=PLANTED))
        path.chmod(0)
        try:
            assert _pat_session._worksheet_entry(Path("/x/classic-pat.gpg")) is None
        finally:
            path.chmod(0o600)
        err = capsys.readouterr().err
        assert "could not be opened or read" in err and PLANTED not in err

    def test_an_absent_file_falls_back_silently(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(_pat_session, "DEFAULT_LABELS_PATH", tmp_path / "labels.json")
        assert _pat_session._worksheet_entry(Path("/x/classic-pat.gpg")) is None
        assert capsys.readouterr().err == ""

    def test_a_file_with_no_entry_for_this_name_falls_back_silently(self, capsys, labels_file):
        labels_file({"some-other-file.gpg": _entry()})
        assert _pat_session._worksheet_entry(Path("/x/classic-pat.gpg")) is None
        assert capsys.readouterr().err == ""

    def test_a_key_id_entry_is_accepted_and_matches_nothing_by_file_name(self, labels_file):
        labels_file({"0123456789ABCDEF": _entry(), "classic-pat.gpg": _entry(num=3)})
        entry = _pat_session._worksheet_entry(Path("/x/classic-pat.gpg"))
        assert entry == _pat_session.WorksheetEntry(3, LABEL, CREATED)


# ---------------------------------------------------------------------------
# (c) No repository is named in the reader or these tests
# ---------------------------------------------------------------------------

def _repo_slugs(text: str) -> set[str]:
    """Every `<owner>/<name>` this repo's owner writes, by plain string search."""
    owner = "martymcenroe" + "/"
    names = set()
    start = text.find(owner)
    while start != -1:
        rest = text[start + len(owner):]
        name = ""
        for char in rest:
            if not (char.isalnum() or char in "-_."):
                break
            name += char
        names.add(name)
        start = text.find(owner, start + 1)
    return names


@pytest.mark.parametrize("path", [
    TOOLS_DIR / "_pat_session.py",
    TOOLS_DIR / "verify_encrypted_secret.py",
    Path(__file__),
], ids=lambda p: p.name)
def test_no_repository_but_this_public_one_is_named(path):
    text = path.read_text(encoding="utf-8")
    assert _repo_slugs(text) <= {"AssemblyZero"}
    assert "github.com" + "/" not in text
