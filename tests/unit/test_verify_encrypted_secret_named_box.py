"""verify_encrypted_secret.py decrypts through _pat_session's named box (#5115).

It used to run a bare `gpg --decrypt`, so its prompt was gpg's own box, which
names neither the secret nor the worksheet number. Now it opens
gpg_secret_session: the named box with `#NN <label>` when the labels file has
the file, no time limit, an immediate stop on Cancel or when no box can be
shown, and the passphrase on a pipe.

No gpg, gpg-agent or pinentry runs: subprocess.run is replaced at the
boundary. No test reads the operator's labels file (root conftest); the one
that needs a labels file writes its own under tmp_path, with an invented label.
"""

import ast
import json
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

import pytest

TOOLS_DIR = Path(__file__).resolve().parents[2] / "tools"
sys.path.insert(0, str(TOOLS_DIR))

import _pat_session
import verify_encrypted_secret

TOOL_SOURCE = TOOLS_DIR / "verify_encrypted_secret.py"
DUMMY_VALUE = "dummy-value-5115"


def _completed(stdout="", stderr="", returncode=0):
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


class _Boundary:
    """Stands in for subprocess.run: records each command and answers in turn."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls: list[tuple[list[str], dict]] = []

    def __call__(self, cmd, **kwargs):
        self.calls.append((list(cmd), kwargs))
        return self.answers.pop(0)


def _secret(tmp_path, name="token.gpg"):
    path = tmp_path / name
    path.write_bytes(b"fake gpg blob")
    return path


class TestTheSourceHasNoBareGpg:

    def test_no_subprocess_and_no_gpg_command_in_the_tool(self):
        tree = ast.parse(TOOL_SOURCE.read_text(encoding="utf-8"))
        imported = {alias.name for node in ast.walk(tree)
                    if isinstance(node, (ast.Import, ast.ImportFrom)) for alias in node.names}
        assert "subprocess" not in imported
        assert not any(isinstance(node, ast.ImportFrom) and node.module == "subprocess"
                       for node in ast.walk(tree))
        constants = {node.value for node in ast.walk(tree)
                     if isinstance(node, ast.Constant) and isinstance(node.value, str)}
        assert "gpg" not in constants and "--decrypt" not in constants

    def test_decrypt_opens_the_session_helper(self):
        tree = ast.parse(TOOL_SOURCE.read_text(encoding="utf-8"))
        [decrypt] = [node for node in tree.body
                     if isinstance(node, ast.FunctionDef) and node.name == "_decrypt"]
        called = {node.func.attr for node in ast.walk(decrypt)
                  if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)}
        assert "gpg_secret_session" in called


class TestDecryptGoesThroughTheSession:

    def test_decrypt_yields_what_the_session_yields(self, tmp_path, monkeypatch):
        secret_file = _secret(tmp_path)
        opened: list[tuple] = []

        @contextmanager
        def session(path, name, reason=None, *, strip=True):
            opened.append((path, name, reason, strip))
            yield DUMMY_VALUE

        monkeypatch.setattr(_pat_session, "gpg_secret_session", session)

        assert verify_encrypted_secret._decrypt(secret_file) == DUMMY_VALUE
        assert opened == [(secret_file, "encrypted secret token.gpg",
                           verify_encrypted_secret.VERIFY_REASON, False)]

    def test_decrypt_hands_the_checks_the_text_as_gpg_wrote_it(self, tmp_path, monkeypatch):
        # Independent review, question e: check_pem's size and check_text's
        # non-empty measured gpg's raw output before #5115; stripping it would
        # change their verdict at the edges.
        secret_file = _secret(tmp_path)
        boundary = _Boundary(_completed(stdout="OK 7479706564\n"), _completed(stdout="value\n\n"))
        monkeypatch.setattr(_pat_session.subprocess, "run", boundary)

        assert verify_encrypted_secret._decrypt(secret_file) == "value\n\n"

    @pytest.mark.parametrize("secret_type, plaintext, checks", [
        pytest.param("text", "\n", ["  non_empty: True"], id="text-only-a-newline-is-non-empty"),
        # 28 + 16 + 22 * 65 + 26 = 1500 characters, the low edge of the range,
        # with the trailing newline; stripped it would be 1499 and fail.
        pytest.param("pem", "-----BEGIN PRIVATE KEY-----\n" + "A" * 15 + "\n" + ("A" * 64 + "\n") * 22
                     + "-----END PRIVATE KEY-----\n",
                     ["  size_in_typical_range: True", "  line_count_in_typical_range: True"],
                     id="pem-of-1500-with-its-newline"),
    ])
    def test_main_gives_the_verdict_it_gave_on_the_raw_text(
            self, tmp_path, monkeypatch, capsys, secret_type, plaintext, checks):
        secret_file = _secret(tmp_path)
        boundary = _Boundary(_completed(stdout="OK 7479706564\n"), _completed(stdout=plaintext))
        monkeypatch.setattr(_pat_session.subprocess, "run", boundary)

        assert verify_encrypted_secret.main([str(secret_file), "--type", secret_type]) == 0

        out = capsys.readouterr().out
        assert f"Total bytes:  {len(plaintext)}" in out
        for check in checks:
            assert check in out
        assert "VERDICT: VALID" in out

    @pytest.mark.parametrize("path, name", [
        (_pat_session.DEFAULT_PAT_PATH, _pat_session.SECRET_CLASSIC_PAT),
        (_pat_session.DEFAULT_CERBERUS_PEM_PATH, _pat_session.SECRET_CERBERUS_PEM),
        (_pat_session.DEFAULT_PR_SENTINEL_APP_PATH, _pat_session.SECRET_PR_SENTINEL_APP),
        (Path("/x/notes.gpg"), "encrypted secret notes.gpg"),
    ])
    def test_the_box_names_the_secret(self, path, name):
        # Names only: no file at these paths is opened.
        assert verify_encrypted_secret.secret_name(path) == name

    def test_gpg_runs_only_after_the_named_box_and_on_a_pipe(self, tmp_path, monkeypatch):
        secret_file = _secret(tmp_path)
        boundary = _Boundary(_completed(stdout="OK 7479706564\n"), _completed(stdout=DUMMY_VALUE))
        monkeypatch.setattr(_pat_session.subprocess, "run", boundary)

        assert verify_encrypted_secret._decrypt(secret_file) == DUMMY_VALUE

        (agent_cmd, agent_kwargs), (gpg_cmd, gpg_kwargs) = boundary.calls
        assert agent_cmd == ["gpg-connect-agent"]
        assert "GET_PASSPHRASE X X " in agent_kwargs["input"]
        assert _pat_session._assuan("encrypted secret token.gpg") in agent_kwargs["input"]
        assert gpg_cmd[:2] == ["gpg", "--batch"]
        assert gpg_cmd[gpg_cmd.index("--pinentry-mode") + 1] == "loopback"
        assert "--passphrase-fd" in gpg_cmd and "--no-symkey-cache" in gpg_cmd
        assert "typed" not in "\0".join(gpg_cmd)
        assert "input" not in gpg_kwargs and "env" not in gpg_kwargs

    def test_every_gpg_decrypt_follows_a_get_passphrase(self, tmp_path, monkeypatch, capsys):
        """A wrong passphrase, then the right one: two boxes, two decrypts,
        and no decrypt without a GET_PASSPHRASE just before it."""
        secret_file = _secret(tmp_path)
        boundary = _Boundary(
            _completed(stdout="OK 7479706564\n"),
            _completed(stderr="gpg: decryption failed: Bad session key", returncode=2),
            _completed(stdout="OK 7479706564\n"),
            _completed(stdout=DUMMY_VALUE),
        )
        monkeypatch.setattr(_pat_session.subprocess, "run", boundary)

        assert verify_encrypted_secret._decrypt(secret_file) == DUMMY_VALUE

        commands = [cmd[0] for cmd, _ in boundary.calls]
        assert commands == ["gpg-connect-agent", "gpg", "gpg-connect-agent", "gpg"]
        for index, (cmd, _) in enumerate(boundary.calls):
            if "--decrypt" in cmd:
                before_cmd, before_kwargs = boundary.calls[index - 1]
                assert before_cmd == ["gpg-connect-agent"]
                assert "GET_PASSPHRASE" in before_kwargs["input"]
        assert DUMMY_VALUE not in capsys.readouterr().err

    def test_the_box_gives_the_worksheet_number(self, tmp_path, monkeypatch, capsys):
        labels = tmp_path / "labels.json"
        labels.write_text(json.dumps({"token.gpg": {
            "num": 3, "label": "Invented paper label", "created": "2026-01-02"}}), encoding="utf-8")
        monkeypatch.setattr(_pat_session, "DEFAULT_LABELS_PATH", labels)
        secret_file = _secret(tmp_path)
        boundary = _Boundary(_completed(stdout="OK 7479706564\n"), _completed(stdout=DUMMY_VALUE))
        monkeypatch.setattr(_pat_session.subprocess, "run", boundary)

        verify_encrypted_secret._decrypt(secret_file)

        agent_input = boundary.calls[0][1]["input"]
        assert _pat_session._assuan("#03 Invented paper label\n") in agent_input
        assert _pat_session._assuan("Created 2026-01-02.") in agent_input
        assert "Unlocked #03 Invented paper label: encrypted secret token.gpg." \
            in capsys.readouterr().err


class TestStopsAtOnce:

    def test_cancel_in_the_box_exits_2_before_gpg(self, tmp_path, monkeypatch, capsys):
        secret_file = _secret(tmp_path)
        boundary = _Boundary(_completed(stdout="ERR 83886179 Operation cancelled <Pinentry>\n"))
        monkeypatch.setattr(_pat_session.subprocess, "run", boundary)

        with pytest.raises(SystemExit) as excinfo:
            verify_encrypted_secret._decrypt(secret_file)

        assert excinfo.value.code == 2
        assert [cmd[0] for cmd, _ in boundary.calls] == ["gpg-connect-agent"]
        assert "declined" in capsys.readouterr().err

    def test_no_box_to_show_exits_2_without_retrying(self, tmp_path, monkeypatch, capsys):
        secret_file = _secret(tmp_path)
        boundary = _Boundary(_completed(stdout="ERR 83918950 Inappropriate ioctl for device <Pinentry>\n"))
        monkeypatch.setattr(_pat_session.subprocess, "run", boundary)

        with pytest.raises(SystemExit) as excinfo:
            verify_encrypted_secret._decrypt(secret_file)

        assert excinfo.value.code == 2
        assert len(boundary.calls) == 1
        assert "nothing was asked of you" in capsys.readouterr().err

    def test_main_exits_2_and_prints_no_value_when_decrypt_fails(self, tmp_path, monkeypatch, capsys):
        secret_file = _secret(tmp_path, "classic-pat.gpg")
        monkeypatch.setattr(_pat_session, "_ask_passphrase", mock.Mock(return_value=b"typed"))
        # mock-ok: subprocess boundary; gpg refuses every passphrase.
        monkeypatch.setattr(_pat_session.subprocess, "run", mock.Mock(return_value=_completed(
            stderr="gpg: decryption failed: Bad session key", returncode=2)))

        with pytest.raises(SystemExit) as excinfo:
            verify_encrypted_secret.main([str(secret_file)])

        assert excinfo.value.code == 2
        captured = capsys.readouterr()
        assert "VERDICT" not in captured.out
        assert "typed" not in captured.out + captured.err
