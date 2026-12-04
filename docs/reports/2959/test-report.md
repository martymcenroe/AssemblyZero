# Test report: batch D20 (issues 2959, 2960, 2961)

## New tests

Sixteen tests in three files under `tests/unit/`. Credentials are made-up strings, signals are real ones raised in the test process with `signal.raise_signal`, workers are real functions, and `alert_operator` is replaced with a recorder on the failure path. No test calls a model, starts a child agent or reaches GitHub.

| File | Tests | Covers |
|---|---|---|
| `test_credential_pool_redaction_2959.py` | 4 | cooldown message names the pool index; not-in-use error carries a sha256 prefix; a short credential is not printed whole; a double release names the index. Each checks stdout, stderr, the log and the exception for every prefix of four characters or more. |
| `test_coordinator_rate_limit_from_worker_2960.py` | 6 | `RateLimitError` cools the key for the default; `retry_after` sets the length; untyped text carrying a 429 is classified; `APIError` with status 429 counts; a non-rate-limit failure returns the key; the environment variable no longer cools a successful task. |
| `test_coordinator_signal_ownership_2961.py` | 6 | construction leaves a host handler in place; construction off the main thread does not raise; `signal_handlers()` installs and restores; a real SIGTERM inside the block sets the shutdown event; an exception inside the block still restores; off the main thread it declines without raising. |

## Against the code on main

Run before any code change, log `data/tests-before-fix-2959.txt` in the worktree: 15 failed, 1 passed. The one that passed, `test_other_worker_failure_returns_the_credential`, guards against the fix cooling every failure; main already returned the key on a non-429 failure, so it cannot fail there.

## After the change

New tests, the three parallel-package test files (`test_parallel_module.py`, `test_parallel_scout_loud_failure_4603.py`, `test_credential_backoff.py`), `tests/integration/test_issue_106.py` under the default markers, and the three audit tests (`test_fail_open_audit.py`, `test_gate_registry.py`, `test_audit_gate_hygiene_4248.py`): 213 passed, 18 deselected.

`tests/integration/test_issue_106.py` with `-m integration`: 15 passed, 3 failed, the same three on main (tracked in #4898); `test_050`, rewritten here, passes.

## Full unit suite

`PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q -p no:cacheprovider`, run once after the last code edit at commit 361bc30a: 17098 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed, in 581 seconds.
