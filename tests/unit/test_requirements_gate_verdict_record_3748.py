"""Every requirements-gate call is written down as it returns (#3748).

The requirements gate is model-judged. On one unedited issue body the same
model ruled the text consistent at 23:07 and found two conflicts at 01:10, and
nothing but two run logs read side by side showed that the content had not
changed. On ``gemini-3.1-pro-high`` three of five gate calls across two runs
came back unparseable, and nothing counted them.

Requirement 1 (AC1): every call writes one entry to the run's model record
carrying the fingerprint of the text judged, the model, and the verdict.
Requirement 2 (AC2): an answer that came back and gave no verdict is counted in
the prompt telemetry under the model that gave it; a parsed answer, and a call
that returned no answer, are not.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from assemblyzero.core import model_record
from assemblyzero.core.alert import AlertDeliveryError
from assemblyzero.core.llm_provider import LLMCallResult
from assemblyzero.core.seats import check_spec
from assemblyzero.speedrun.prompt_telemetry import aggregate, read_failures
from assemblyzero.workflows.requirements.nodes.analyze_requirements import (
    REQUIREMENTS_CONFLICT_MARKER,
    REQUIREMENTS_UNVERIFIED_MARKER,
    UNPARSEABLE_CHECK,
    analyze_requirements,
)

TITLE = "feat: telltale wiring"
BODY = (
    "- the four windows are short, medium, long and peak\n"
    "- the windows are identified by their palette colors\n"
)
OTHER_BODY = "- the needle is drawn at the value's angle\n"

A1, B1 = "the four windows are short, medium, long and peak", "the windows are identified by their palette colors"


def _result(success, response, error=None):
    return LLMCallResult(
        success=success, response=response, raw_response=response,
        error_message=error, provider="fake", model_used="fake-model",
        duration_ms=1, attempts=1,
    )


def _answer(payload):
    return _result(True, payload if isinstance(payload, str) else json.dumps(payload))


CONSISTENT = _answer({"is_consistent": True, "conflicts": []})
CONFLICT = _answer({"is_consistent": False, "conflicts": [{
    "criterion_a": A1, "criterion_b": B1,
    "diverging_situation": "when a palette color changes, one reading fails",
}]})
NOT_JSON = _answer("I think the requirements look mostly fine, but")
NOT_JSON_OTHER = _answer("Let me check each criterion in turn.")
NO_FINDINGS = _answer({"summary": "fine"})
TIMEOUT = _result(False, None, "claude -p timed out after 600s")


class _Provider:
    def __init__(self, *results):
        self._results = list(results)
        self.calls: list[dict] = []

    def invoke(self, **kwargs):
        self.calls.append(kwargs)
        return self._results[min(len(self.calls) - 1, len(self._results) - 1)]


class _Sink:
    """The run record's ``model`` method, collecting what it is handed."""

    def __init__(self):
        self.entries: list[dict] = []

    def model(self, fields):
        self.entries.append(fields)

    @property
    def verdicts(self) -> list[dict]:
        return [e for e in self.entries if "verdict" in e]


class _BrokenSink:
    def __init__(self, exc: BaseException):
        self.exc = exc

    def model(self, fields):
        raise self.exc


@pytest.fixture
def gate(monkeypatch, tmp_path):
    """Run the gate on scripted answers; record what it would have filed."""
    monkeypatch.setattr("assemblyzero.core.provider_storm.is_storm", lambda: False)
    filed: list[list[dict]] = []
    monkeypatch.setattr(
        "assemblyzero.speedrun.must_resolve.file_all_conflicts",
        lambda repo, issue, conflicts: filed.append(list(conflicts)),
    )

    def run(*results, body=BODY, repo=None, drafter="claude:sonnet"):
        provider = _Provider(*results)
        asked: list[str] = []

        def _factory(spec, *args, **kwargs):
            asked.append(spec)
            return provider

        monkeypatch.setattr("assemblyzero.core.llm_provider.get_provider", _factory)
        out = analyze_requirements({
            "issue_title": TITLE,
            "issue_body": body,
            "issue_number": 2,
            "target_repo": str(repo or tmp_path),
            "config_drafter": drafter,
        })
        return out, provider, asked

    return run


@pytest.fixture
def sink():
    recorder = _Sink()
    model_record.open_sink(recorder)
    yield recorder
    model_record.close_sink(recorder)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _unparseable(repo) -> list[dict]:
    return [r for r in read_failures(repo) if r["check"] == UNPARSEABLE_CHECK]


# ---------------------------------------------------------------------------
# AC1: the model record of an N0c call carries fingerprint, model and verdict
# ---------------------------------------------------------------------------


class TestEveryCallRecordsItsVerdict:
    def test_one_call_writes_one_entry_with_fingerprint_model_and_verdict(self, gate, sink):
        out, provider, _ = gate(CONSISTENT)

        assert out == {}
        assert len(provider.calls) == 1
        assert len(sink.verdicts) == 1
        entry = sink.verdicts[0]
        assert entry["gate"] == "N0c"
        assert entry["verdict"] == "consistent"
        assert entry["spec"] == "claude:sonnet"
        assert entry["model"] == check_spec("claude:sonnet", "record")[1]
        assert entry["model"], "a verdict attributed to no model is the thing #3565 forbids"
        assert entry["fingerprint"] == _sha(provider.calls[0]["content"])
        assert entry["conflicts"] == []

    def test_two_calls_on_the_same_text_carry_the_same_fingerprint(self, gate, sink):
        gate(CONSISTENT)
        gate(CONFLICT, CONFLICT)

        assert [e["verdict"] for e in sink.verdicts] == ["consistent", "conflicts", "conflicts"]
        assert len({e["fingerprint"] for e in sink.verdicts}) == 1, (
            "the same text judged three times must carry one fingerprint, so a "
            "flip between consistent and conflicts shows on identical content"
        )

    def test_different_text_carries_a_different_fingerprint(self, gate, sink):
        gate(CONSISTENT)
        gate(CONSISTENT, body=OTHER_BODY)

        first, second = sink.verdicts
        assert first["fingerprint"] != second["fingerprint"]

    def test_a_conflict_verdict_names_its_criteria(self, gate, sink):
        out, _, _ = gate(CONFLICT, CONSISTENT)

        assert out == {}, "the conflict did not reproduce, so the gate proceeds as before"
        first, second = sink.verdicts
        assert first["verdict"] == "conflicts"
        assert first["conflicts"] == [{"criterion_a": A1, "criterion_b": B1}]
        assert second["verdict"] == "consistent"

    def test_an_answer_with_no_verdict_is_recorded_as_no_verdict_with_its_reason(self, gate, sink):
        out, provider, _ = gate(NOT_JSON)

        assert out["error_message"].startswith(REQUIREMENTS_UNVERIFIED_MARKER)
        assert len(provider.calls) == 3
        assert [e["verdict"] for e in sink.verdicts] == ["no verdict"] * 3
        assert all(e["reason"].startswith("the answer is not JSON") for e in sink.verdicts)

    def test_a_timed_out_call_and_its_escalated_retry_are_each_recorded_on_their_model(self, gate, sink):
        out, _, asked = gate(TIMEOUT, CONSISTENT)

        assert out == {}
        assert asked == ["claude:sonnet", "claude:opus"]
        first, second = sink.verdicts
        assert (first["spec"], first["verdict"]) == ("claude:sonnet", "no verdict")
        assert "timed out" in first["reason"]
        assert (second["spec"], second["verdict"]) == ("claude:opus", "consistent")
        assert first["fingerprint"] == second["fingerprint"]

    def test_the_entry_lands_in_the_run_records_events_log(self, gate, tmp_path):
        from assemblyzero.core.run_record import RunRecord

        record = RunRecord.start("lld", tmp_path, 2, argv=["test"])
        try:
            gate(CONSISTENT)
        finally:
            record.finish("success")

        lines = record.events_path.read_text(encoding="utf-8").splitlines()
        events = [json.loads(line.split(" model ", 1)[1]) for line in lines if " model {" in line]
        verdicts = [e for e in events if "verdict" in e]
        assert len(verdicts) == 1
        assert verdicts[0]["verdict"] == "consistent"
        assert len(verdicts[0]["fingerprint"]) == 64

    def test_no_open_record_writes_nothing_and_the_gate_is_unchanged(self, gate):
        assert not model_record.model_record_is_armed()
        assert model_record.record_verdict(
            gate="N0c", spec="claude:sonnet", content="x", verdict="consistent",
        ) is False
        out, _, _ = gate(CONSISTENT)
        assert out == {}


class TestTheVerdictEntry:
    def test_a_verdict_outside_the_three_raises(self):
        with pytest.raises(ValueError, match="not one of"):
            model_record.verdict_fields(
                gate="N0c", spec="claude:sonnet", content="x", verdict="clean",
            )

    def test_the_fingerprint_is_the_sha256_of_the_text(self):
        assert model_record.content_fingerprint("abc") == _sha("abc")
        assert model_record.content_fingerprint("abc") != model_record.content_fingerprint("abd")

    def test_a_record_that_cannot_take_the_line_alerts_and_the_gate_goes_on(
        self, gate, operator_alerts,
    ):
        model_record.open_sink(_BrokenSink(OSError("No space left on device")))

        out, _, _ = gate(CONSISTENT)

        assert out == {}
        alerts = [a for a in operator_alerts if a["where"].endswith("record_verdict")]
        assert len(alerts) == 1
        assert "OSError: No space left on device" in alerts[0]["cause"]
        assert "consistent" in alerts[0]["consequence"]

    def test_an_alert_the_record_could_not_deliver_is_raised(self, gate):
        model_record.open_sink(_BrokenSink(AlertDeliveryError("email: no sender configured")))

        with pytest.raises(AlertDeliveryError):
            gate(CONSISTENT)


# ---------------------------------------------------------------------------
# AC2: an unparseable gate answer is counted in the prompt telemetry, per model
# ---------------------------------------------------------------------------


class TestUnparseableAnswersAreCountedPerModel:
    def test_an_unparseable_answer_is_counted_and_a_parsed_one_is_not(self, gate, tmp_path):
        out, _, _ = gate(NOT_JSON, CONSISTENT)

        assert out == {}, "the retry reached a verdict, so the gate proceeds as before"
        rows = _unparseable(tmp_path)
        assert len(rows) == 1
        assert rows[0]["drafter_model"] == "claude:sonnet"
        assert rows[0]["stage"] == "lld"
        assert rows[0]["issue"] == 2
        assert rows[0]["fingerprint"] == "lld:requirements-unparseable:the-answer-is-not-json"
        assert isinstance(rows[0]["duration_seconds"], float)
        assert aggregate(rows, "model") == [("claude:sonnet", 1)]

    def test_a_parsed_answer_alone_counts_nothing(self, gate, tmp_path):
        gate(CONSISTENT)
        gate(CONFLICT, CONFLICT)

        assert _unparseable(tmp_path) == []

    def test_each_unparseable_answer_is_one_row(self, gate, tmp_path):
        out, _, _ = gate(NOT_JSON, NO_FINDINGS, NOT_JSON_OTHER)

        assert out["error_message"].startswith(REQUIREMENTS_UNVERIFIED_MARKER)
        rows = _unparseable(tmp_path)
        assert len(rows) == 3
        assert aggregate(rows, "model") == [("claude:sonnet", 3)]
        assert aggregate(rows) == [
            ("lld:requirements-unparseable:the-answer-is-not-json", 2),
            ("lld:requirements-unparseable:the-answer-is-valid-json-the-gate-cannot-use", 1),
        ], "two different non-JSON answers share one fingerprint, so the kind can be ranked"

    def test_a_call_that_returned_no_answer_is_not_counted_as_unparseable(self, gate, tmp_path):
        gate(TIMEOUT, CONSISTENT)

        assert _unparseable(tmp_path) == []

    def test_the_count_goes_to_the_model_that_gave_the_answer(self, gate, tmp_path):
        """Sonnet timed out; the escalated retry on opus answered unparseably."""
        out, _, asked = gate(TIMEOUT, NOT_JSON, CONSISTENT)

        assert out == {}
        assert asked == ["claude:sonnet", "claude:opus"]
        assert aggregate(_unparseable(tmp_path), "model") == [("claude:opus", 1)]

    def test_an_unparseable_confirming_ask_is_counted(self, gate, tmp_path):
        out, _, _ = gate(CONFLICT, NOT_JSON)

        assert out["error_message"].startswith(REQUIREMENTS_CONFLICT_MARKER)
        assert len(_unparseable(tmp_path)) == 1

    def test_a_count_that_cannot_be_written_alerts_and_the_gate_goes_on(
        self, gate, tmp_path, operator_alerts,
    ):
        repo = tmp_path / "repo"
        repo.mkdir()
        (repo / "data").write_text("a file where the telemetry directory goes", encoding="utf-8")

        out, _, _ = gate(NOT_JSON, CONSISTENT, repo=repo)

        assert out == {}, "the gate reached a verdict on the retry, exactly as before"
        mine = [a for a in operator_alerts if "_count_unparseable" in a["where"]]
        assert len(mine) == 1
        assert "claude:sonnet" in mine[0]["consequence"]
        store = [a for a in operator_alerts if "prompt_telemetry" in a["where"]]
        assert len(store) == 1, "the store itself alerted on the failed write too"
