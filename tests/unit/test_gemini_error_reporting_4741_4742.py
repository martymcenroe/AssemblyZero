"""Tests for #4741 (full failure summary causes) and #4742 (TIMEOUT vs CAPACITY_EXHAUSTED)."""

from __future__ import annotations

from unittest.mock import patch

from assemblyzero.core import gemini_client as gc
from assemblyzero.core.errors import CapacityError, TimeoutError_


def _make_client() -> gc.GeminiClient:
    client = gc.GeminiClient.__new__(gc.GeminiClient)
    client._agy_cli = "agy"
    client.model = "3.1-pro"
    return client


# ---------------------------------------------------------------------------
# #4741: Failure summary preserves full cause on one line with whole-summary cap
# ---------------------------------------------------------------------------


def test_4741_t1_failure_summary_preserves_300_char_causes_whole_on_one_line():
    """T1 (R1): each attempt's 300-char cause (with newlines) survives whole on one line."""
    reason1 = (
        "agy cut the answer at its output token limit and had the model continue\n"
        "in another turn; the answer was incomplete because the thinking budget "
        + "X" * 180
        + " END_REASON_1"
    )
    reason2 = (
        "transport stderr line one\nline two: diagnostic tail explaining the exact "
        + "Y" * 240
        + " END_REASON_2"
    )
    assert len(reason1) >= 300 and len(reason2) >= 300

    client = _make_client()
    responses = [
        (False, "", reason1),
        (False, "", reason2),
    ]
    call_idx = 0

    def fake_invoke(_sys, _content, timeout_seconds=300.0):
        nonlocal call_idx
        resp = responses[min(call_idx, len(responses) - 1)]
        call_idx += 1
        return resp

    with (
        patch.object(client, "_invoke_via_cli", side_effect=fake_invoke),
        patch.object(gc, "MAX_RETRIES_PER_CREDENTIAL", 2),
        patch.object(gc.time, "sleep"),
    ):
        result = client.invoke("sys", "prompt")

    assert result.success is False
    assert result.error_message is not None
    assert "\n" not in result.error_message
    assert "END_REASON_1" in result.error_message
    assert "END_REASON_2" in result.error_message
    assert " ".join(reason1.splitlines()).strip() in result.error_message
    assert " ".join(reason2.splitlines()).strip() in result.error_message


def test_4741_t2_summary_over_cap_names_exact_omitted_character_count():
    """T2 (R2): when the whole summary exceeds the cap, it ends naming how many chars were omitted."""
    entries = [f"Attempt {i} failed (UNKNOWN): " + ("Z" * 120) for i in range(1, 6)]
    full = "; ".join(entries)
    cap = 250
    summary = gc._format_failure_summary(entries, max_chars=cap)

    assert len(summary) <= cap
    assert summary.endswith(" chars omitted)")
    # Verify the reported omitted count matches len(full) - kept_prefix_len exactly.
    marker_idx = summary.rfind(" ... (")
    assert marker_idx > 0
    kept_prefix = summary[:marker_idx]
    omitted_str = summary[marker_idx + len(" ... (") : -len(" chars omitted)")]
    assert int(omitted_str) == len(full) - len(kept_prefix)
    assert full.startswith(kept_prefix)


# ---------------------------------------------------------------------------
# #4742: Timeout reported as TIMEOUT, retried identically, capacity stays CAPACITY_EXHAUSTED
# ---------------------------------------------------------------------------


def test_4742_t1_timeout_attempt_reported_as_timeout_not_capacity(capsys):
    """T1 (R1): timed-out attempt reports TIMEOUT with its limit in loud line and summary."""
    client = _make_client()
    timeout_msg = "agy CLI timeout (300s, stdin path)"

    with (
        patch.object(client, "_invoke_via_cli", return_value=(False, "", timeout_msg)),
        patch.object(gc, "MAX_RETRIES_PER_CREDENTIAL", 2),
        patch.object(gc.time, "sleep"),
    ):
        result = client.invoke("sys", "prompt")

    stderr = capsys.readouterr().err
    assert result.success is False
    assert result.error_type == gc.GeminiErrorType.TIMEOUT
    assert result.error_message is not None
    assert "(TIMEOUT):" in result.error_message
    assert "300s" in result.error_message
    assert "CAPACITY_EXHAUSTED" not in result.error_message
    assert "(TIMEOUT):" in stderr
    assert "CAPACITY_EXHAUSTED" not in stderr
    assert gc.GeminiClient._error_type_from_classified(TimeoutError_("timed out")) == gc.GeminiErrorType.TIMEOUT


def test_4742_t2_timeout_retries_with_same_attempt_count_and_backoff_as_capacity():
    """T2 (R2): timeout retries with the exact same attempt count and backoff delays as capacity."""
    client = _make_client()
    timeout_sleeps: list[float] = []
    capacity_sleeps: list[float] = []

    with (
        patch.object(client, "_invoke_via_cli", return_value=(False, "", "agy CLI timeout (300s, stdin path)")),
        patch.object(gc, "MAX_RETRIES_PER_CREDENTIAL", 3),
        patch.object(gc.time, "sleep", side_effect=timeout_sleeps.append),
    ):
        timeout_res = client.invoke("sys", "prompt")

    with (
        patch.object(client, "_invoke_via_cli", return_value=(False, "", "503 MODEL_CAPACITY_EXHAUSTED")),
        patch.object(gc, "MAX_RETRIES_PER_CREDENTIAL", 3),
        patch.object(gc.time, "sleep", side_effect=capacity_sleeps.append),
    ):
        capacity_res = client.invoke("sys", "prompt")

    assert timeout_res.attempts == capacity_res.attempts == 3
    assert timeout_sleeps == capacity_sleeps
    assert len(timeout_sleeps) == 3


def test_4742_t3_capacity_error_still_reported_as_capacity_exhausted(capsys):
    """T3 (R3): a classified capacity error is still reported as CAPACITY_EXHAUSTED."""
    client = _make_client()
    assert (
        gc.GeminiClient._error_type_from_classified(CapacityError("503 overloaded"))
        == gc.GeminiErrorType.CAPACITY_EXHAUSTED
    )

    with (
        patch.object(client, "_invoke_via_cli", return_value=(False, "", "503 MODEL_CAPACITY_EXHAUSTED")),
        patch.object(gc, "MAX_RETRIES_PER_CREDENTIAL", 2),
        patch.object(gc.time, "sleep"),
    ):
        result = client.invoke("sys", "prompt")

    stderr = capsys.readouterr().err
    assert result.success is False
    assert result.error_message is not None
    assert "(CAPACITY_EXHAUSTED):" in result.error_message
    assert "(CAPACITY_EXHAUSTED):" in stderr
    assert "(TIMEOUT):" not in result.error_message
