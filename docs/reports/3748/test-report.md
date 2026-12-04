# Test Report — Issue 3748

## New tests

`tests/unit/test_requirements_gate_verdict_record_3748.py`, 19 tests. Each drives the real gate node with a scripted provider; nothing in the gate, the model record or the telemetry store is replaced. Telemetry rows are written to and read back from the test's own directory.

The model record, requirement 1 (AC1):

- One call writes one entry with `gate`, `spec`, `model` (the registry's resolved id, non-empty), `verdict` and a `fingerprint` equal to the sha256 of the content the provider was handed.
- The same text judged three times (consistent, then a conflict asked twice) carries one fingerprint; different text carries a different one.
- A conflict verdict names both criteria; an unusable answer is recorded as `no verdict` with its reason, once per call.
- A timed-out call on sonnet and its escalated retry on opus are each recorded under their own spec, with one fingerprint.
- Through a real `RunRecord`, the entry lands in the run's events log as a `model` line.
- No open record writes nothing; a verdict outside the three raises; a record that cannot take the line alerts the operator and the gate's outcome is unchanged; an undeliverable alert is raised.

The telemetry, requirement 2 (AC2):

- An unparseable answer followed by a consistent one writes exactly one `requirements-unparseable` row under `claude:sonnet`, with its stage, issue, duration and the fingerprint `lld:requirements-unparseable:the-answer-is-not-json`; parsed answers write none.
- Three unusable answers write three rows; two different non-JSON answers share one fingerprint.
- A call that returned no answer (a timeout) is not counted.
- When sonnet times out and the escalated opus call answers unparseably, the row is counted under `claude:opus`.
- An unparseable confirming ask is counted, and the conflict halt is unchanged.
- A row that cannot be written (the store's directory is a file) alerts the operator from the gate and from the store, and the gate proceeds on the retry's verdict as before.

## Verification Commands and Results

1. **The new tests fail without the change**
   - The two production files were stashed by name, the new test file run, and the stash applied back.
   - Command: `poetry run pytest tests/unit/test_requirements_gate_verdict_record_3748.py -q`
   - Result on origin/main's code: `1 error during collection` (the gate has no `UNPARSEABLE_CHECK`, the model record no `record_verdict`). With the change: `19 passed`.

2. **Audits and every related test file**
   - Command:
     `poetry run pytest tests/unit/test_fail_open_audit.py tests/unit/test_gate_registry.py tests/unit/test_audit_gate_hygiene_4248.py tests/unit/test_loud_failure_check.py tests/unit/test_requirements_gate_verdict_record_3748.py tests/unit/test_requirements_gate_reproduces.py tests/unit/test_requirements_gate_escalation.py tests/unit/test_requirements_gate_unreadable_findings.py tests/unit/test_requirements_gate_accepts_shapes.py tests/unit/test_requirements_gate_timeout.py tests/unit/test_analyze_requirements_loud_failure.py tests/unit/test_model_record.py tests/unit/test_model_record_loud_failure.py tests/unit/test_prompt_telemetry.py tests/unit/test_prompt_telemetry_loud_failure.py tests/unit/test_seat_attribution.py tests/unit/test_requirements_conflict.py tests/unit/test_n0c_excludes_revision_history.py -q`
   - Result: `354 passed, 1 warning`. The warning is the Pydantic V1 notice from `langchain_core` under Python 3.14.

3. **Lint**
   - Command: `poetry run ruff check assemblyzero/core/model_record.py assemblyzero/workflows/requirements/nodes/analyze_requirements.py tests/unit/test_requirements_gate_verdict_record_3748.py`
   - Result: one finding, `ISC004` in the gate's `_format_conflict_message`. The same finding is on origin/main (line 225 there, 231 here after the docstring grew by six lines). The change adds none; the new test file has none.

4. **Full unit suite**
   - Command: `PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q -p no:cacheprovider`, started after the last code edit.
   - Result: exit 0, `16809 passed, 66 skipped, 7 deselected, 15 xfailed, 37 warnings in 743.13s`. No failures and no errors.
