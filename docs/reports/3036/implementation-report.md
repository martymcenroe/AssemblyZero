# Implementation report: issue 3036 (batch D39)

## What changed

- `assemblyzero/workflows/testing/nodes/implementation/claude_client.py`: `call_claude_for_file` returns `(response, error, retryable)`. Success returns `(response, "", False)`; a failed provider result returns its `error_message` with its own `retryable`; a bare model id with no provider prefix returns `False` with the marker words removed; any exception returns `False` after the existing `ERROR [N4]` line (#3585). A `ForbiddenModelError` (imported from `workflows/testing/adversarial_gemini.py`, no import cycle: tested in a fresh interpreter in both import orders) returns `Provider refused the model: ...`. The `[NON-RETRYABLE]` text is built nowhere.
- `orchestrator.py`: `generate_file_with_retry` reads a three-member reply and halts on `not retryable` (same `workflow.halt_and_plan` emit with reason `non_retryable_api_error`, same `ImplementationError` text `Non-retryable API error: ...`). A two-member reply is still read, and its error is treated as retryable (the old behaviour for an error with no marker). `try_edit_script_fix` reads `result[0]` and `result[1]`; the batch path unpacks with a starred catch-all.
- `augment_tests.py` (two calls) unpacks with a starred catch-all; `deprecated.py` `call_claude_headless` returns the first two members.
- The marker string is in no file under `assemblyzero/` or `tools/` (pinned by test 2d).

## Departures from the order

1. Decision 4 asked for a separate `except ForbiddenModelError` before `except Exception`. Built that way, the fail-open audit (`test_fail_open_audit.py`) flagged the new handler as a new fail-open site (`except_handler/substitutes`), and the order forbids adding a baseline row to hide it. The refusal is therefore a branch inside the one existing `except Exception` handler (`isinstance(e, ForbiddenModelError)`). Behaviour is as ordered; the fail-open baseline is unchanged.
2. `tests/fixtures/loud_failure_baseline.json`: the handler's `line` moved from 286 to 288; the key is unchanged.
3. `tests/unit/test_n4_halt_events_name_repo_and_reason_3055.py` line 123 (landed with D38 after the order was written) pinned the marker in a mock reply; it now gives `("", "invalid api key", False)`, the same edit the order made at `test_orchestrator_loud_failure.py` 265. Its expectation (the halt and its reason) is unchanged.
4. Test 3b: the coder seat set to `anthropic:opus` is refused by the seat check (`ProfileError`: the paid Anthropic API is removed) inside the same `try`, before `get_provider`; the test pins that refusal. Test 3a reaches `get_provider`'s own refusal (`ValueError: Unknown provider 'anthropic'`) through `model=`.
5. Test 2b fails on the untouched code as well (the old orchestrator cannot read a three-member reply); the order expected it to pass before and after.
6. orchestrator.py line numbers at origin/main `cfaaf159` were the order's `orch@D38` numbers; no difference.

## Deferred, for the lander to file

- About 60 test mocks still return the old two-member reply, and the callers stay two-member tolerant (decision 2). Rewriting the mocks and then dropping the two-member branches is the follow-up.

## Set apart for the operator

- An unclassified provider exception is no longer retried (the issue's own default): a transient exception, if any provider raises one, now stops N4 on the first failure instead of the third. No provider is known to raise for a transient fault; that was not established.
- The issue's cost claim was not measured.

## Version

No version bump (0.1.0).

Full suite: 17584 passed, 66 skipped, 7 deselected, 6 xfailed in 646.81s, exit 0
