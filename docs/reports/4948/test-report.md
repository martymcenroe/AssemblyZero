# Test report: #4948, pytest runs send no operator alert and write no real alerts log

Logs are in `data/scratch-2026-12-05-p0-4948/` of the primary checkout. Around every pytest run the real `~/.assemblyzero/alerts.jsonl` was measured by `wc -l`, `wc -c` and `sha256sum` only, recorded in `alerts-figures.txt`.

New file: `tests/unit/test_pytest_alert_isolation_4948.py`, 6 tests.

## Before the fix, `tests-before-fix.txt`

PENDING

## After the fix

PENDING

## Full suite (R2)

SUITE_PENDING
