# Implementation report: batch D20 (issues 2959, 2960, 2961)

Three findings of the #2927 audit in `assemblyzero/workflows/parallel/`, each confirmed against the code on origin/main at 94f143f0 before any change. The package still has no caller in the product (see #2958); these repair the code that is there.

## #2959: the credential pool never writes a byte of a credential

`assemblyzero/workflows/parallel/credential_coordinator.py`, `release`.

On main there were two sites, not the one the issue quotes. The cooldown message printed `credential[:8]`, and the not-in-use error built a preview from the same prefix, or the whole credential when it was eight characters or fewer; that preview went to the log, to stderr and into the `ValueError`.

Both sites now take their name from a new `_credential_label`: a pooled credential is named `pool entry #<index>`; any other string `unpooled credential sha256:<12 hex digits>`, since an unknown string has no index. No truncation of the credential is used anywhere.

## #2960: the worker's error decides the cooldown

`assemblyzero/workflows/parallel/coordinator.py`, `_execute_item`.

On main the `finally` block read `ASSEMBLYZERO_SIMULATE_429` from the environment and never looked at what the worker raised: a real 429 returned the key straight to the pool, and the variable left set cooled every key for 60 seconds after every task, successful or not.

A new module function, `rate_limit_backoff(exc)`, reads the worker's exception: an `APIError` as raised, any other exception through `core/errors.py:classify_agy_error` (the issue names `classify_gemini_error`, which that function replaced). A status of 429 cools the credential for the error's `retry_after` when it gives one, else for `DEFAULT_RATE_LIMIT_BACKOFF_SECONDS` (60, the old fixed figure). Any other failure, and every success, returns the credential to the pool. The `except` block sets the backoff and the `finally` block releases with it; the environment is no longer read, and `import os` is gone.

The two tests that set the variable now have the worker raise `RateLimitError`: `test_parallel_module.py::test_rate_limit_from_worker_error` (renamed from `test_rate_limit_simulation`) and `tests/integration/test_issue_106.py::test_050`, which now also proves the other key is still served while the first cools.

## #2961: the constructor leaves signal state alone

`assemblyzero/workflows/parallel/coordinator.py`, `ParallelCoordinator.__init__`.

On main the constructor called `signal.signal` for SIGINT and SIGTERM, discarding the previous handlers and raising `ValueError` off the main thread. It now installs nothing.

The issue offers two shapes; this takes the second. `signal_handlers()` is a context manager: on the main thread it saves the previous handlers with `signal.getsignal`, installs the coordinator's handler, and restores the saved ones on exit however the block ends. Off the main thread, or when a previous handler was not installed from Python (`getsignal` returns None and it cannot be put back), it installs nothing, writes the reason to stderr and the log, yields False and does not raise. The shutdown handler itself is unchanged.

## Found, not fixed

Three integration tests in `tests/integration/test_issue_106.py` (`test_060`, `test_070`, `test_180_coordinator_credential_acquisition_failure`) fail with `RealAlertTransportReached` on main and on this branch alike, because the coordinator binds `alert_operator` at import, past the conftest recorder. This is tracked in #4898; no new issue was filed.

## Lint

`ruff check` on the two changed modules reports nothing on main or on the branch. `tests/integration/test_issue_106.py` reports the same six findings as on main (I001 and five RUF059); `import os`, which the change left unused, was removed. `tests/unit/test_parallel_module.py` and the three new test files are clean.

## Version

No distributable package's behaviour changes; the version stays 0.1.0.
