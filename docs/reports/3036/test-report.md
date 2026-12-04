# Test report: issue 3036 (batch D39)

## New tests

`tests/unit/test_call_claude_returns_retryable_3036.py`, 23 tests:

- 1a-1e: the real `call_claude_for_file`, with `get_provider` handing back a small transport whose `invoke` returns a real `LLMCallResult`: a permanent failure returns `False` and no marker, a transient one `True`, a success `(response, "", False)`, a bare model id `False` and no marker; every return has three members.
- 2a-2d: the real `generate_file_with_retry` with the model call replaced: a `False` verdict halts after one call; a `True` verdict is retried three times; marker text in a two-member reply is retried, not halted; no file under `assemblyzero/` or `tools/` holds the marker.
- 3a-3c: a spec the real gate refuses (`anthropic:opus`) returns `False` with one ERROR line; through the real retry loop with the coder seat set to it, one attempt and `Non-retryable API error`; a real `ForbiddenModelError` returns `Provider refused the model: ...`; a `RuntimeError` returns `Provider error: RuntimeError: ...`; `claude_client` imports `ForbiddenModelError` with no cycle in a fresh interpreter, in both import orders.
- 4a-4c: N4c's generation and repair calls, the batch path and the edit-script fix take a three-member reply.

## Runs (logs in the batch scratch folder)

- Before the fix, untouched code: `tests-before-fix.txt`, 23 failed.
- After the fix, the new file, the three audit tests, both baseline tests and every test file naming `call_claude_for_file`, `call_claude_headless`, `generate_file_with_retry` or `claude_client` (41 files): `tests-after-fix-targeted.txt`, 1020 passed.
- The new file again after its lint fixes: `tests-new-file-final.txt`.

## Edited existing tests

Unpacks of the real function changed to three members, and the marker assertions to `retryable is False`: `test_claude_client_loud_failure.py`, `test_implement_code_timeout.py`, `test_implement_code_routing.py`. Mock replies that pinned the marker: `test_orchestrator_loud_failure.py` (line 265) and `test_n4_halt_events_name_repo_and_reason_3055.py` (line 123). No other expectation changed.

## Lint

`ruff check` per touched file, branch against origin/main: `augment_tests.py` 9/9, `claude_client.py` 1/1, `orchestrator.py` 4/4, `deprecated.py` 0/0, `test_implement_code_timeout.py` 10/10, the other touched tests 0/0, the new test file 0.

Full suite: 17584 passed, 66 skipped, 7 deselected, 6 xfailed in 646.81s, exit 0
