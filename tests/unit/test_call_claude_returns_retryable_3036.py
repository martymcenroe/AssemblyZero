"""#3036: ``call_claude_for_file`` returns the provider's verdict as a value.

What is now true:

1. ``call_claude_for_file`` returns ``(response, error, retryable)``. The
   provider's ``LLMCallResult.retryable`` boolean is the third member; no
   ``[NON-RETRYABLE]`` text is built, for a failed result or for a bare model
   id with no provider prefix.
2. ``generate_file_with_retry`` halts on the returned boolean. An error's text
   decides nothing: a reply that merely contains the old marker is retried
   through the gate like any other unclassified error.
3. An exception from the provider is not retryable: the gate's refusal of a
   spec stops N4 after one attempt instead of three, and a
   ``ForbiddenModelError`` is returned as "Provider refused the model".
4. The callers that ignore the verdict (the edit-script fix, the batch path,
   N4c's generation and repair calls) take the three-member reply without
   raising, and still take the two-member replies their older tests give.

The only seam on the real function is the one ``test_implement_code_timeout``
uses: ``get_provider`` hands back a small transport whose ``invoke`` returns a
real ``LLMCallResult`` (or raises a real exception). The verdict under test is
that result's own field.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from assemblyzero.core.llm_provider import LLMCallResult
from assemblyzero.core.seats import using_profile
from assemblyzero.workflows.testing.adversarial_gemini import ForbiddenModelError
from assemblyzero.workflows.testing.nodes import augment_tests
from assemblyzero.workflows.testing.nodes.implementation import (
    claude_client,
    orchestrator,
)
from assemblyzero.workflows.testing.nodes.implementation.claude_client import (
    ImplementationError,
)
from tests.unit.test_augment_tests_loud_failure import (
    NEW_TESTS,
    ONE_FAILS,
    REPAIRED,
    RUN_PYTEST,
    _pytest_says,
    _suite,
)
from tests.unit.test_augment_tests_loud_failure import _state as _augment_state
from tests.unit.test_orchestrator_loud_failure import SMALL, VALID
from tests.unit.test_orchestrator_loud_failure import _state as _n4_state

MARKER = "[NON-RETRYABLE]"
ROOT = Path(__file__).resolve().parents[2]
SONNET = {"name": "t3036", "defaults": {"spec": "claude:sonnet"}}
# `get_provider` raises ValueError("Unknown provider 'anthropic'") for this
# spec (#2864: there is no paid API provider), and the seat check passes it
# through to the gate on purpose (seats.check_spec's docstring).
REFUSED_SPEC = "anthropic:opus"
PROVIDER_ERROR_LINE = "ERROR [N4] provider call raised"


class _Transport:
    """A provider: one real LLMCallResult per call, or one real exception."""

    def __init__(self, result: LLMCallResult | None = None, raises: BaseException | None = None):
        self.result = result
        self.raises = raises
        self.calls = 0

    def invoke(self, system_prompt: str = "", content: str = "", timeout_seconds=None, **_kw):
        self.calls += 1
        if self.raises is not None:
            raise self.raises
        return self.result


def _result(success: bool, *, response: str | None = None, error: str | None = None,
            retryable: bool = True) -> LLMCallResult:
    return LLMCallResult(
        success=success,
        response=response,
        raw_response=response,
        error_message=error,
        provider="claude",
        model_used="sonnet",
        duration_ms=1,
        attempts=1,
        retryable=retryable,
    )


def _call(transport: _Transport | None = None, **kwargs):
    """The real function, with the transport handed back by the gate."""
    with using_profile(SONNET), patch.object(
        claude_client, "get_provider", return_value=transport,
    ):
        return claude_client.call_claude_for_file(
            "write it", file_path="src/pkg/widget.py", **kwargs,
        )


def _refuse_transport(*_a, **_k):
    raise AssertionError("the provider gate must not be reached")


def _bare_model_id_reply():
    with using_profile(SONNET), patch.object(claude_client, "get_provider", _refuse_transport):
        return claude_client.call_claude_for_file("write it", model="haiku")


# ---------------------------------------------------------------------------
# (1) the verdict is a value
# ---------------------------------------------------------------------------


class TestTheVerdictIsTheThirdMember:
    def test_1a_a_permanent_failure_returns_false_and_no_marker(self):
        reply = _call(_Transport(_result(False, error="invalid api key", retryable=False)))

        assert len(reply) == 3, reply
        response, error, retryable = reply
        assert response == ""
        assert error == "invalid api key"
        assert MARKER not in error
        assert retryable is False

    def test_1b_a_transient_failure_returns_true(self):
        reply = _call(_Transport(_result(False, error="HTTP 529 overloaded", retryable=True)))

        assert len(reply) == 3, reply
        response, error, retryable = reply
        assert response == ""
        assert error == "HTTP 529 overloaded"
        assert retryable is True

    def test_1c_a_success_returns_the_response_no_error_and_false(self):
        reply = _call(_Transport(_result(True, response=VALID)))

        assert reply == (VALID, "", False)

    def test_1d_a_bare_model_id_is_refused_without_the_marker(self):
        reply = _bare_model_id_reply()

        assert len(reply) == 3, reply
        response, error, retryable = reply
        assert response == ""
        assert "provider spec" in error
        assert MARKER not in error
        assert retryable is False

    @pytest.mark.parametrize("make_reply", [
        lambda: _call(_Transport(_result(False, error="invalid api key", retryable=False))),
        lambda: _call(_Transport(_result(False, error="HTTP 529 overloaded", retryable=True))),
        lambda: _call(_Transport(_result(True, response=VALID))),
        _bare_model_id_reply,
    ], ids=["permanent", "transient", "success", "bare-model-id"])
    def test_1e_every_return_has_three_members(self, make_reply):
        reply = make_reply()

        assert isinstance(reply, tuple) and len(reply) == 3, reply
        assert isinstance(reply[2], bool)


# ---------------------------------------------------------------------------
# (2) the retry loop tests the boolean, never the text
# ---------------------------------------------------------------------------


class _Replies:
    """Stands in for ``orchestrator.call_claude_for_file``: one reply, every call."""

    def __init__(self, reply):
        self.reply = reply
        self.calls = 0

    def __call__(self, *_a, **_k):
        self.calls += 1
        return self.reply


@pytest.fixture
def no_transport(monkeypatch):
    """No test here reaches a real model: the gate itself is refused."""
    monkeypatch.setattr(claude_client, "get_provider", _refuse_transport)


def _generate(monkeypatch, reply) -> _Replies:
    fake = _Replies(reply)
    monkeypatch.setattr(orchestrator, "call_claude_for_file", fake)
    return fake


class TestTheRetryLoopTestsTheBoolean:
    def test_2a_a_false_verdict_halts_on_the_first_attempt(self, monkeypatch, no_transport):
        fake = _generate(monkeypatch, ("", "invalid api key", False))

        with pytest.raises(ImplementationError, match="Non-retryable API error: invalid api key"):
            orchestrator.generate_file_with_retry(
                filepath="src/pkg/widget.py", base_prompt="write it", max_retries=3,
            )

        assert fake.calls == 1

    def test_2b_a_true_verdict_is_retried_through_the_gate(self, monkeypatch, no_transport):
        fake = _generate(monkeypatch, ("", "invalid api key", True))

        with pytest.raises(ImplementationError, match="API error after 3 attempts"):
            orchestrator.generate_file_with_retry(
                filepath="src/pkg/widget.py", base_prompt="write it", max_retries=3,
            )

        assert fake.calls == 3

    def test_2c_marker_text_in_a_two_member_reply_decides_nothing(self, monkeypatch, no_transport):
        text = f"{MARKER} looks like a marker but is only text"
        fake = _generate(monkeypatch, ("", text))

        with pytest.raises(ImplementationError, match="API error after 3 attempts"):
            orchestrator.generate_file_with_retry(
                filepath="src/pkg/widget.py", base_prompt="write it", max_retries=3,
            )

        assert fake.calls == 3

    def test_2d_no_source_file_carries_the_marker(self):
        """Fails fast if anyone reintroduces the substring channel."""
        carriers = [
            str(path.relative_to(ROOT))
            for tree in ("assemblyzero", "tools")
            for path in sorted((ROOT / tree).rglob("*.py"))
            if MARKER in path.read_text(encoding="utf-8")
        ]

        assert carriers == []


# ---------------------------------------------------------------------------
# (3) an exception from the provider is not retried
# ---------------------------------------------------------------------------


def _provider_error_lines(err: str) -> list[str]:
    return [line for line in err.splitlines() if line.startswith(PROVIDER_ERROR_LINE)]


class TestAnExceptionIsNotRetried:
    def test_3a_a_spec_the_real_gate_refuses_is_not_retryable(self, capsys):
        with using_profile(SONNET):
            reply = claude_client.call_claude_for_file(
                "write it", file_path="src/pkg/widget.py", model=REFUSED_SPEC,
            )

        assert len(reply) == 3, reply
        response, error, retryable = reply
        assert response == ""
        assert error.startswith("Provider error: ValueError:")
        assert "Unknown provider 'anthropic'" in error
        assert retryable is False
        lines = _provider_error_lines(capsys.readouterr().err)
        assert len(lines) == 1, lines
        assert "ValueError" in lines[0] and "src/pkg/widget.py" in lines[0]

    def test_3b_the_real_retry_loop_pays_for_one_attempt(self, capsys):
        """The coder's seat names the refused spec; nothing in N4 is replaced.

        The seat check refuses it first (``ProfileError``: the paid Anthropic
        API is removed), inside the same ``try`` -- the policy refusal the
        issue names. Before #3036 it was paid for three times.
        """
        refused = {"name": "refused-3036", "defaults": {"spec": REFUSED_SPEC}}

        with using_profile(refused), pytest.raises(ImplementationError) as raised:
            orchestrator.generate_file_with_retry(
                filepath="src/pkg/widget.py", base_prompt="write it", max_retries=3,
            )

        assert "Non-retryable API error: Provider error: ProfileError" in str(raised.value)
        assert "paid Anthropic API" in str(raised.value)
        lines = _provider_error_lines(capsys.readouterr().err)
        assert len(lines) == 1, lines

    def test_3c_a_forbidden_model_says_it_was_refused(self, capsys):
        reply = _call(_Transport(raises=ForbiddenModelError("gemini-4-argon is fenced")))

        assert len(reply) == 3, reply
        response, error, retryable = reply
        assert response == ""
        assert error == "Provider refused the model: gemini-4-argon is fenced"
        assert retryable is False
        lines = _provider_error_lines(capsys.readouterr().err)
        assert len(lines) == 1, lines
        assert "ForbiddenModelError" in lines[0] and "src/pkg/widget.py" in lines[0]

    def test_3c_any_other_exception_is_a_provider_error_and_not_retryable(self, capsys):
        reply = _call(_Transport(raises=RuntimeError("transport crashed")))

        assert len(reply) == 3, reply
        response, error, retryable = reply
        assert response == ""
        assert error == "Provider error: RuntimeError: transport crashed"
        assert retryable is False
        assert len(_provider_error_lines(capsys.readouterr().err)) == 1

    @pytest.mark.parametrize("first", [
        "assemblyzero.workflows.testing.nodes.implementation.claude_client",
        "assemblyzero.workflows.testing.adversarial_gemini",
    ])
    def test_3c_the_import_makes_no_cycle_in_a_fresh_interpreter(self, first):
        """Decision 4: claude_client imports ForbiddenModelError at module level."""
        program = (
            f"import {first}\n"
            "from assemblyzero.workflows.testing.nodes.implementation import claude_client\n"
            "from assemblyzero.workflows.testing import adversarial_gemini\n"
            "assert claude_client.ForbiddenModelError is adversarial_gemini.ForbiddenModelError\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", program],
            cwd=ROOT, capture_output=True, text=True, timeout=300, check=False,
        )

        assert proc.returncode == 0, proc.stderr[-2000:]


# ---------------------------------------------------------------------------
# (4) the callers that ignore the verdict take both shapes
# ---------------------------------------------------------------------------


@pytest.fixture
def worktree(tmp_path: Path) -> Path:
    """The tree ``test_augment_tests_loud_failure`` gives N4c, built the same way."""
    pkg = tmp_path / "src" / "boostgauge"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "collector.py").write_text(
        "class DataCollector:\n    pass\n" + "x = 1\n" * 70, encoding="utf-8",
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_x.py").write_text(
        "def test_existing():\n    assert True\n", encoding="utf-8",
    )
    (tmp_path / "audit").mkdir()
    return tmp_path


class TestTheOtherCallersTakeThreeMembers:
    def test_4a_n4c_generation_takes_a_three_member_reply(self, worktree):
        with patch.object(augment_tests, "call_claude_for_file", return_value=(NEW_TESTS, "", False)), \
             patch(RUN_PYTEST, return_value=_pytest_says("3 passed", 3, rc=0)):
            result = augment_tests.augment_tests_for_coverage(_augment_state(worktree))

        assert result["error_message"] == ""
        assert result["next_node"] == "N5_verify_green"
        assert "def test_covers_the_error_path" in _suite(worktree)

    def test_4a_n4c_repair_takes_a_three_member_reply(self, worktree):
        runs = iter([_pytest_says(ONE_FAILS, 1, 1), _pytest_says("2 passed", 2, rc=0)])
        with patch.object(augment_tests, "call_claude_for_file",
                          side_effect=[(NEW_TESTS, "", False), (REPAIRED, "", False)]) as call, \
             patch(RUN_PYTEST, side_effect=lambda *a, **k: next(runs)):
            result = augment_tests.augment_tests_for_coverage(_augment_state(worktree))

        assert call.call_count == 2
        assert result["error_message"] == ""

    def test_4a_n4c_still_halts_on_a_three_member_error(self, worktree, capsys):
        with patch.object(augment_tests, "call_claude_for_file",
                          return_value=("", "HTTP 529 overloaded", True)):
            result = augment_tests.augment_tests_for_coverage(_augment_state(worktree))

        assert result["next_node"] == "end"
        assert "HTTP 529 overloaded" in result["error_message"]

    def test_4b_the_batch_path_takes_a_three_member_reply(
        self, tmp_path, monkeypatch, no_transport, operator_alerts,
    ):
        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, capture_output=True)
        fake = _Replies(("=== FILE: src/pkg/small.py ===\n" + VALID + "\n", "", False))
        monkeypatch.setattr(orchestrator, "call_claude_for_file", fake)
        monkeypatch.setattr(orchestrator, "record_iteration_cost", lambda state: 0)

        result = orchestrator.implement_code(_n4_state(tmp_path, [dict(SMALL)]))

        assert result["error_message"] == ""
        assert operator_alerts == []
        assert fake.calls == 1
        assert (tmp_path / "src/pkg/small.py").read_text(encoding="utf-8").startswith("def value")

    def test_4c_the_edit_script_fix_takes_a_three_member_error(self, monkeypatch, no_transport):
        fake = _Replies(("", "rate limited by the provider", False))
        monkeypatch.setattr(orchestrator, "call_claude_for_file", fake)

        outcome = orchestrator.try_edit_script_fix(
            filepath="src/pkg/widget.py",
            existing_content="def value():\n    return 0\n",
            failure_context="",
        )

        assert outcome.code is None
        assert outcome.failures == ["API error: rate limited by the provider"]
        assert fake.calls == 1
