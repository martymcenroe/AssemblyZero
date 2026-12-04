# Implementation Report — Issue 3748

Batch D of the 2026-12-04 queue, lead issue: record every requirements-gate verdict with the fingerprint of the text it judged, and count the gate's unparseable answers per model. Checked against origin/main at `83ca6fd3` before any edit.

## State on main

Neither requirement was met. The requirements gate (N0c, `assemblyzero/workflows/requirements/nodes/analyze_requirements.py`) printed each verdict to the run log and returned. The run's model record (`assemblyzero/core/model_record.py`) held one `model` event per call with the seat, spec, resolved model, duration and tokens, but nothing about what the call ruled or what text it judged. The prompt telemetry (`assemblyzero/speedrun/prompt_telemetry.py`) received a row only for a conflict that halted a roll; an answer the gate could not use was retried or halted on and counted nowhere.

## Requirement 1: one verdict entry per gate call

**`assemblyzero/core/model_record.py`.** Three additions:

- `content_fingerprint(text)`: the sha256 hex digest of the text as UTF-8.
- `verdict_fields(...)`: one gate call's entry, with `gate`, `spec`, `model` (the id the seat registry resolves the spec to, the same function the per-call fields use), `fingerprint`, `verdict`, `conflicts` (each conflict's two criteria) and, for no verdict, `reason`. The verdict must be one of `consistent`, `conflicts` or `no verdict`; anything else raises `ValueError`.
- `record_verdict(...)`: writes the entry to the open run record through the same sink method as the per-call fields, so it lands in the run's events log as a `model` line. With no record open it writes nothing and returns False, as `record_call` does. A record that cannot take the line alerts the operator with the cause, the verdict, the spec and the fingerprint, and returns False; the gate's verdict stands. An alert the record could not deliver is raised.

**`assemblyzero/workflows/requirements/nodes/analyze_requirements.py`.** The gate's `_invoke` now takes the spec it is asking and, after every call, passes the answer to a new `_record_answer`. That function classifies the answer exactly as the gate's own loop does (`_verdict_of`): no verdict, consistent (the model said consistent and named no conflict), or conflicts. Every call is recorded: the first ask, the timeout retry (on the escalated model where the escalation seat names one), each backoff retry, and the confirming ask. The fingerprint is taken over the exact text handed to the model, the issue title line and the judged requirements, so two calls on the same text carry the same fingerprint and a flip between verdicts shows on identical content.

## Requirement 2: unparseable answers counted per model

**`assemblyzero/workflows/requirements/nodes/analyze_requirements.py`.** When an answer came back and gave no verdict, `_count_unparseable` appends one prompt-telemetry row through the existing `record_failure`: stage `lld`, check `requirements-unparseable` (the new constant `UNPARSEABLE_CHECK`), `drafter_model` set to the spec that gave the answer, the issue, the run id and the call's duration in seconds. The existing `aggregate(rows, "model")` then gives the count per model.

- A call that failed (a timeout, a transport error, an empty response) returned no answer and is not counted as unparseable; its model-record entry says no verdict with the cause.
- The detail is the kind of unusable answer, the clause of the gate's own reason before its first colon: `the answer is not JSON`, `the answer is valid JSON the gate cannot use`, `the analysis reported a finding the gate cannot read`, or `the analysis said the requirements are inconsistent and named no conflict`. The quoted answer after the colon differs every time, and a fingerprint taken over it would never repeat or rank. The full reason, quote included, is in the model-record entry.
- A row that cannot be written alerts the operator, beside the alert the telemetry store sends itself, and the gate retries or halts exactly as before.

`assemblyzero/speedrun/prompt_telemetry.py` needed no change: its record already carries the model, and its aggregation already groups by it.

## Gate behavior

Unchanged. The gate reaches the same verdicts, retries the same calls and returns the same values; the new code only writes down what each call returned. The existing gate tests (reproduction, escalation, timeout, unreadable findings, accepted shapes, loud failure, revision history) pass unmodified.

## Registry and audits

No new halt site: `_record_answer` and `_count_unparseable` return nothing to the graph. Each new `except` block calls `alert_operator` directly, so `assemblyzero/core/gate_registry.py` was not changed. The fail-open audit, the gate-registry test and the gate-hygiene audit pass.

## Version

The package version is not bumped. The change adds run-record lines and telemetry rows; it does not alter what any workflow decides or returns.
