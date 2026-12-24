# Test Report — Issue #5163

All runs on 2026-12-23, with the machine's load average between 45 and 65.

## Before the change

- Full repository suite (`poetry run pytest -q`) on a branch that touches neither the test file nor the tool: **5 failed, 18,586 passed, 65 skipped, 107 deselected, 6 xfailed** in 1852.24s. All five failures were in `tests/unit/test_protection_audit_rate_limit_3181.py`.
- The file alone on that branch: **4 failed, 12 passed**.
- The file alone on `main` at 117724cf: **3 failed, 13 passed**.

## The new test against the old fixture

- `poetry run pytest tests/unit/test_protection_audit_rate_limit_3181.py -q -k test_j`, with the fake `gh` and the new test added and the fixture as it stood at 117724cf: **1 failed**, `assert [0.001, 0.002, ...] == [60]`. This is the failure the loaded machine produced, made to happen on every run.

## After the change

- `poetry run pytest tests/unit/test_protection_audit_rate_limit_3181.py -q`, three runs in a row: **17 passed** each time (7.88s, 6.46s, 8.35s).
- `ruff check tests/unit/test_protection_audit_rate_limit_3181.py`: All checks passed!
- Full repository suite (`poetry run pytest -q`): **18,592 passed, 65 skipped, 107 deselected, 6 xfailed, 0 failed** in 1820.74s (exit 0).
