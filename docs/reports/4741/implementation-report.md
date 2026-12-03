# Implementation Report: Issues #4741 and #4742

**Issues:** `martymcenroe/AssemblyZero#4741` (preserve full per-attempt failure causes in `GeminiClient`) and `martymcenroe/AssemblyZero#4742` (report timed-out attempts as `TIMEOUT` rather than `CAPACITY_EXHAUSTED`)
**Branch:** `4741-gemini-client-errors`
**Date:** 2026-12-03 (US Central)

## Changes

1. **`assemblyzero/core/gemini_client.py` (#4742 R1–R3):**
   - Added `GeminiErrorType.TIMEOUT = "timeout"`.
   - Mapped `TypedTimeoutError` in `_error_type_from_classified()` and `"timed out"` / `"timeout"` fallback messages on `UNKNOWN` to `GeminiErrorType.TIMEOUT` instead of `GeminiErrorType.CAPACITY_EXHAUSTED`.
   - Preserved the exact retry and exponential-backoff path for `TIMEOUT`, added a `TIMEOUT` branch to `failure_headline()`, and preserved `GeminiErrorType.TIMEOUT` in the returned `GeminiCallResult.error_type` when the final attempt timed out.
   - Kept `GeminiErrorType.CAPACITY_EXHAUSTED` exclusively for classified capacity errors.
2. **`assemblyzero/core/gemini_client.py` (#4741 R1–R2):**
   - Added `_fold_one_line()` (folding newlines to spaces) and `_format_failure_summary(errors, max_chars=MAX_FAILURE_SUMMARY_CHARS)` (`MAX_FAILURE_SUMMARY_CHARS = 4000`).
   - Replaced the 100-character per-attempt head slice (`error_str[:100]`) with the full one-line attempt failure text, applying the cap to the whole summary with an exact `... (<N> chars omitted)` suffix when exceeded.
3. **`tests/unit/test_gemini_error_reporting_4741_4742.py`:**
   - Added `#4741` T1–T2 (300+ char multi-line attempt reasons preserved whole on one line; whole-summary cap ending with exact omitted char count) and `#4742` T1–T3 (timeout reported as `TIMEOUT` with limit and never `CAPACITY_EXHAUSTED`, identical retry/backoff counts vs capacity, classified capacity errors still reported as `CAPACITY_EXHAUSTED`).
