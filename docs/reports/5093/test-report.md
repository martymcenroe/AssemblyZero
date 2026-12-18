# Test report: #5093

## New test

`tests/unit/test_gate_stdlib_no_boto3_5093.py::test_refusal_without_boto3_exits_2_and_stays_loud` starts the real `/usr/bin/python3 -I -B` with its own `HOME`, a `PATH` of `/usr/bin:/bin`, no virtual environment on `sys.path` and no SES recorder. The child first checks `boto3` cannot be imported (exit 77, and the test skips with `SKIPPED_BOTO3_PRESENT`, so no mail can leave). It then feeds a wrong phrase to `require_confirmation`. Asserted: exit 2, no `Traceback`, stderr holds `NOT DELIVERED` and `boto3`, and the alerts log holds one record for the refusal. Before the fix the child exited 1 with a traceback.

## Existing tests, unchanged

`tests/unit/test_gate_tool.py`, `tests/unit/test_alert_loud_failure.py`, `tests/unit/test_gate_stdlib_python_5022.py` and the new test: 27 passed.

## Full suite

`poetry run pytest`: 18496 passed, 66 skipped, 107 deselected, 6 xfailed, 39 warnings in 753.37s (0:12:33), exit code 0.

## Ruff

`poetry run ruff check` on `tools/_gate.py` and the new test: all checks passed; origin/main's `tools/_gate.py` also passed.
