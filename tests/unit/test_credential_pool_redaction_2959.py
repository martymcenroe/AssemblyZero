"""Issue #2959: the credential pool never writes any byte of a credential.

``CredentialCoordinator.release`` printed ``credential[:8]`` when a key went
into cooldown, and built an error preview from the same prefix (the whole
credential when it was eight characters or fewer). A truncation is not a
redaction: the log must name a pool entry by an opaque identifier only.

The credentials here are made-up strings; nothing reads a real key.
"""

from __future__ import annotations

import hashlib
import logging

import pytest

from assemblyzero.workflows.parallel.credential_coordinator import CredentialCoordinator

FAKE_KEYS = ["fakekeyAAAA-0000-made-up", "fakekeyBBBB-1111-made-up"]


def _every_prefix(secret: str, shortest: int = 4) -> list[str]:
    return [secret[:n] for n in range(shortest, len(secret) + 1)]


def _assert_no_byte_run_of(secret: str, text: str) -> None:
    for prefix in _every_prefix(secret):
        assert prefix not in text, f"{prefix!r} of the credential reached the output"


def test_rate_limited_release_names_pool_index_not_key_prefix(capsys, caplog):
    """R1: the cooldown message names the pool entry, never the key's head."""
    pool = CredentialCoordinator(list(FAKE_KEYS))
    taken = pool.acquire(timeout=1.0)
    assert taken is not None
    index = FAKE_KEYS.index(taken)

    with caplog.at_level(logging.DEBUG):
        pool.release(taken, rate_limited=True, backoff_seconds=30)

    captured = capsys.readouterr()
    output = captured.out + captured.err + caplog.text
    _assert_no_byte_run_of(taken, output)
    assert f"pool entry #{index}" in captured.out
    assert "30" in captured.out
    assert taken in pool._cooldowns


def test_release_of_unknown_credential_names_sha256_not_prefix(capsys, caplog):
    """R2: the not-in-use error carries a sha256 prefix, never the key's head."""
    pool = CredentialCoordinator(list(FAKE_KEYS))
    stranger = "fakekeyZZZZ-9999-not-pooled"

    with caplog.at_level(logging.DEBUG), pytest.raises(ValueError) as raised:
        pool.release(stranger)

    captured = capsys.readouterr()
    output = captured.out + captured.err + caplog.text + str(raised.value)
    _assert_no_byte_run_of(stranger, output)
    digest = hashlib.sha256(stranger.encode("utf-8")).hexdigest()[:12]
    assert digest in str(raised.value)


def test_release_of_short_credential_does_not_print_it_whole(capsys, caplog):
    """R2: a credential of eight characters or fewer was printed in full."""
    pool = CredentialCoordinator(list(FAKE_KEYS))
    short = "fk-12345"

    with caplog.at_level(logging.DEBUG), pytest.raises(ValueError) as raised:
        pool.release(short)

    captured = capsys.readouterr()
    output = captured.out + captured.err + caplog.text + str(raised.value)
    _assert_no_byte_run_of(short, output)


def test_double_release_of_pooled_credential_names_its_index(capsys):
    """R2: a pooled key released twice is named by its index, not its bytes."""
    pool = CredentialCoordinator(list(FAKE_KEYS))
    taken = pool.acquire(timeout=1.0)
    assert taken is not None
    pool.release(taken)

    with pytest.raises(ValueError) as raised:
        pool.release(taken)

    captured = capsys.readouterr()
    _assert_no_byte_run_of(taken, captured.out + captured.err + str(raised.value))
    assert f"pool entry #{FAKE_KEYS.index(taken)}" in str(raised.value)
