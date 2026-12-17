"""The operator's passphrase wait has no time limit (#4204).

gpg waits inside pinentry for the operator. A 180-second timeout killed a
new_repo.py run under him at the classic-PAT prompt on 2026-10-22, after the
local scaffold and before the GitHub repository existed. A prompt that never
reaches him already fails at once (PinentryUnavailable, #4135).
"""

import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

TOOLS_DIR = Path(__file__).resolve().parents[2] / "tools"
sys.path.insert(0, str(TOOLS_DIR))

import _pat_session  # noqa: E402
import verify_encrypted_secret  # noqa: E402


@pytest.mark.parametrize("session", [
    _pat_session.classic_pat_session,
    _pat_session.cerberus_pem_session,
    _pat_session.pr_sentinel_app_session,
    lambda path: _pat_session.gpg_secret_session(path, "read-only CI token"),
])
def test_t1_every_session_waits_for_the_passphrase_without_a_limit(tmp_path, monkeypatch, session):
    secret_file = tmp_path / "secret.gpg"
    secret_file.write_bytes(b"fake gpg blob")
    # mock-ok: subprocess boundary. First the named box (#4701), answered by
    # gpg-agent with the passphrase in hex, then gpg itself.
    run_mock = mock.Mock(side_effect=[
        subprocess.CompletedProcess(args=[], returncode=0, stdout="OK 7479706564\n", stderr=""),
        subprocess.CompletedProcess(args=[], returncode=0, stdout="value", stderr=""),
    ])
    monkeypatch.setattr(_pat_session.subprocess, "run", run_mock)

    with session(secret_file):
        pass

    assert run_mock.call_count == 2
    for call in run_mock.call_args_list:
        assert call.kwargs["timeout"] is None


def test_t2_verify_encrypted_secret_waits_without_a_limit(tmp_path, monkeypatch):
    # #5115: the verification script decrypts through _pat_session now, so
    # its wait is the named box's (gpg-connect-agent) and then gpg's. Both
    # calls are made with no time limit.
    secret_file = tmp_path / "secret.gpg"
    secret_file.write_bytes(b"fake gpg blob")
    # mock-ok: subprocess boundary. The named box answered with the
    # passphrase in hex, then gpg itself.
    run_mock = mock.Mock(side_effect=[
        subprocess.CompletedProcess(args=[], returncode=0, stdout="OK 7479706564\n", stderr=""),
        subprocess.CompletedProcess(args=[], returncode=0, stdout="value", stderr=""),
    ])
    monkeypatch.setattr(_pat_session.subprocess, "run", run_mock)

    assert verify_encrypted_secret._decrypt(secret_file) == "value"
    assert [call.args[0][0] for call in run_mock.call_args_list] == ["gpg-connect-agent", "gpg"]
    for call in run_mock.call_args_list:
        assert call.kwargs["timeout"] is None
    assert verify_encrypted_secret.GPG_TIMEOUT_S is None


def test_t3_standard_0017_states_no_time_limit():
    # Independent review of #5115: the standard said "Times out after
    # GPG_TIMEOUT_S=180" long after the code's wait had no limit.
    standard = (Path(__file__).resolve().parents[2] / "docs" / "standards"
                / "0017-classic-pat-fleet-tooling-reference-architecture.md")
    text = standard.read_text(encoding="utf-8")

    assert _pat_session.GPG_TIMEOUT_S is None
    assert "GPG_TIMEOUT_S=180" not in text and "Times out after" not in text
    assert "without a time limit (`GPG_TIMEOUT_S = None`" in text
