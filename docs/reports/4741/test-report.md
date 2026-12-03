# Test Report: Issues #4741 and #4742

**Issues:** `martymcenroe/AssemblyZero#4741`, `martymcenroe/AssemblyZero#4742`
**Branch:** `4741-gemini-client-errors`
**Date:** 2026-12-03 (US Central)

## Verification Results

1. **Targeted Gemini unit tests (`tests/unit/test_gemini_error_reporting_4741_4742.py` and existing Gemini tests):**
   - Command: `poetry --directory /home/mcwiz/Projects/AssemblyZero-4741 run pytest tests/unit/test_gemini_error_reporting_4741_4742.py tests/unit/test_gemini_client.py tests/unit/test_gemini_cli_timeout.py -q`
   - Result: `128 passed in 2.23s`
   - Coverage:
     - `#4741` T1 (`test_4741_t1_full_attempt_reasons_preserved_on_one_line`): two 300+ character multi-line attempt errors preserved in full on single lines.
     - `#4741` T2 (`test_4741_t2_whole_summary_capped_with_exact_omitted_count`): whole summary capped at `MAX_FAILURE_SUMMARY_CHARS` ending with exact `... (<N> chars omitted)`.
     - `#4742` T1 (`test_4742_t1_timeout_reported_as_timeout_not_capacity`): timed-out call reports `GeminiErrorType.TIMEOUT`, includes timeout limit, and never reports `CAPACITY_EXHAUSTED`.
     - `#4742` T2 (`test_4742_t2_timeout_keeps_same_retry_and_backoff_as_capacity`): timeout and capacity paths perform identical retry counts and backoff durations.
     - `#4742` T3 (`test_4742_t3_capacity_error_still_reported_as_capacity_exhausted`): classified capacity errors still report `GeminiErrorType.CAPACITY_EXHAUSTED`.
2. **Full unit test suite:**
   - Command: `poetry --directory /home/mcwiz/Projects/AssemblyZero-4741 run pytest tests/unit -q`
   - Result: `15455 passed, 67 skipped, 7 deselected, 7 xfailed, 34 warnings in 461.12s (0:07:41)`
3. **Linter:**
   - Command: `poetry --directory /home/mcwiz/Projects/AssemblyZero-4741 run ruff check --config pyproject.toml assemblyzero/core/gemini_client.py tests/unit/test_gemini_error_reporting_4741_4742.py`
   - Result: `All checks passed!`
