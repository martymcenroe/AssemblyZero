# Implementation report: batch D54 (#3091, #3092, #3093, #4978)

Lead issue #3091. Base origin/main 65688c31. Batch issues: #3091, #3092, #3093, #4978.

## What changed

- `tools/_gate.py` (#3091): a new `_record_outcome` writes one record for both outcomes, with `"outcome": "approved"` or `"refused"`, before the gate returns or exits. Its `OSError` branch is the old refusal-log branch with outcome-neutral wording. Module docstring, the `GATE_REFUSAL_LOG` comment and the `require_confirmation` docstring say so.
- `docs/standards/0017-classic-pat-fleet-tooling-reference-architecture.md` line 129: a typed match appends an `approved` record to the same file before the tool goes on.
- `tools/_gh_retry.py` (#3092): a new `_retry_after_seconds` reads delta-seconds (ASCII digits only) or an HTTP-date (`parsedate_to_datetime`, a zone-less date read as UTC, rounded up, a past date giving 0). A value of neither form returns None and the 429 branch refuses it loudly as `requests.HTTPError`. `_MAX_SLEEP_S = 3600` caps the 429 wait and the 403 reset wait with `min`, and the printed line says when the cap applied.
- `tools/_pat_session.py` (#3093): the classic PAT and Cerberus PEM missing-file messages name the file and the runbook that creates it and give no command. The `Raises:` line of `classic_pat_session` says so.

## Callers of the gate (#3091 "not established")

Read ten lines either side of each call: `tools/batch_cleanup_quality_hooks.py` 353, `tools/batch_cleanup_security_hooks.py` 509, `tools/batch_deploy_hooks.py` 385, `tools/speedrun_reset.py` 1222. None writes any record of the approval; each goes straight on to the work (speedrun_reset turns the gate's exit into `False`). A fixed-string search of `tools/` and `assemblyzero/` for `GATE_REFUSAL_LOG` and `gate-refusals` finds `_gate.py` only. So the issue was as wide as stated, and the record now lives in the gate.

## Runbooks cited (default 7)

`docs/runbooks/0930-gpg-and-classic-pat-rotation.md` Section 3 (46-56) encrypts the PAT to `~/.secrets/classic-pat.gpg.new` and Section 4 (60-71) clears the clipboard. `docs/runbooks/0939-cerberus-key-rotation.md` Step 2 (53-61) encrypts the PEM saved outside Downloads to `~/.secrets/cerberus-pem.gpg` and removes the plaintext. Each covers creating its file, so each is cited.

## Departures from the order

1. Default 1: the log keeps the file name `gate-refusals.jsonl` and the constant `GATE_REFUSAL_LOG`, though it now holds approvals too; its comment says so.
2. Default 2: an approval that cannot be recorded is refused: ERROR on stderr, `No changes made`, one alert, exit 2. The alert's `where` stays `tools/_gate.py:require_confirmation`, the public entry, though the write moved into the `_record_outcome` helper.
3. Default 4: a `Retry-After` of neither form is refused loudly as `requests.HTTPError` (with an alert), not replaced by the issue's fallback to the default; the #4638 sweep chose the loud refusal and its test pins it. A negative value is not delta-seconds, so it is refused too, which closes the `time.sleep(-5)` `ValueError` escape past every caller's `except requests.RequestException`.
4. Default 5: one ceiling, `_MAX_SLEEP_S = 3600`, for the 429 and the 403 sleep; a longer wait is clamped, not refused.
5. Default 4 detail: only `UTC` is imported from `datetime` (ruff's UP017 prefers it to `timezone.utc`; the wait is computed against `time.time()`, the clock the 403 branch already uses), so `datetime` and `timezone` are not imported.
6. Default 7: the classic PAT message names `docs/runbooks/0930-gpg-and-classic-pat-rotation.md`; the Cerberus PEM message names `docs/runbooks/0939-cerberus-key-rotation.md` and the Save-As steps in `cerberus_pem_session`'s docstring.
7. Default 8: the pr-sentinel missing-file message and its stderr cancel check are not touched.
8. Existing test files edited: `tests/unit/test_gate_tool.py` (three approval assertions that pinned the defect, two `outcome == "refused"` additions, one test renamed to `test_multi_target_loop_records_the_approval_then_the_refusal` because it now asserts two records, one new test for the unrecordable approval); `tests/unit/test_helper_tools_loud_failure_4637.py` (the HTTP-date value now parses, so its loud-refusal case uses `"soon"`); `tests/unit/tools/test_pat_session.py` (the two tests that pinned the setup command now pin the runbook and the absence of any command; one new Cerberus test); `tests/unit/test_pat_session_named_prompt.py` (the cancel test parametrised over `SESSIONS`).
9. Not named in the order: `tests/unit/test_speedrun_reset_verify.py` `_main` types the right phrase through the gate with no log redirect, so after #3091 it would write into the real `~/.cache`. It now patches `_gate.GATE_REFUSAL_LOG` to the test's tmp directory.
10. #4978 mutation proof: each of the four `_decrypt_once(...)` calls was replaced by Edit with `_run_gpg(<that session's path>, b"")` on the untouched file; the four cancel cases failed (log `mutation-4978.txt`); the four lines were restored by Edit and `git diff --quiet -- tools/_pat_session.py` exited 0 before any #3093 edit.

## Follow-up for the lander

F1: `tools/_pat_session.py` 31-34 says creating the classic PAT file is deliberately not documented in this repository, while `docs/runbooks/0930-gpg-and-classic-pat-rotation.md` documents it and the missing-file message now points there. One of the two is wrong.

No version bump (0.1.0).
