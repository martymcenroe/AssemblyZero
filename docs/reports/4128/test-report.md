# Test Report — Reporting and Replay Tools Loud-Failure Batch (#4128, #4122, #4121, #4110, #4107, #4093, #4048, #4032, #4036)

## Targeted Tests

- Command: `poetry run pytest tests/unit/test_reporting_tools_loud_failure_4128.py tests/unit/test_factory_report.py tests/unit/test_github_writes_inert.py tests/unit/test_loud_failure_check.py -q`
- Result: All tests passed, including all 34 per-site regression tests in `tests/unit/test_reporting_tools_loud_failure_4128.py`, updated expectations in `tests/unit/test_factory_report.py` and `tests/unit/test_github_writes_inert.py`, and baseline enforcement at `BASELINE_CEILING = 109` in `tests/unit/test_loud_failure_check.py`.

## Full Unit Suite

- Command: `poetry run pytest tests/unit -q`
- Result: **`15612 passed, 67 skipped, 7 deselected, 7 xfailed`** (`exit 0`, 509.81s).

## Linting

- Command: `poetry run ruff check` on all touched tool and test files.
- Result: `All checks passed!` (`exit 0`).
