# Test Report: Issue #4109 — Loud Failure for `tools/speedrun_roll.py`

## Verification Summary

| Suite | Command | Result |
|---|---|---|
| Ruff lint | `poetry --directory /home/mcwiz/Projects/AssemblyZero-4109 run ruff check ...` (all 19 modified/added Python files) | `All checks passed!` |
| Baseline & new loud-failure suite | `poetry --directory /home/mcwiz/Projects/AssemblyZero-4109 run pytest tests/unit/test_loud_failure_check.py tests/unit/test_speedrun_roll_loud_failure_4109.py -q` | `58 passed in 11.64s` |
| Targeted `speedrun_roll` test sweep | `poetry --directory /home/mcwiz/Projects/AssemblyZero-4109 run pytest ...` | All passing |
| Full unit test suite | `poetry --directory /home/mcwiz/Projects/AssemblyZero-4109 run pytest tests/unit -q` | `16240 passed, 67 skipped, 7 deselected, 7 xfailed in 638.14s` |

## Baseline Verification

- `tools/audit_loud_failure.py --write-baseline` reduced the baseline count from **80** to **63**, removing all 17 remaining `tools/speedrun_roll.py` baseline entries (11 `swallowed_handler` + 6 `fail_open_tag` entries).
- `BASELINE_CEILING` in `tests/unit/test_loud_failure_check.py` lowered from `80` to `63`.
- All 83 non-compliant ledger rows for `tools/speedrun_roll.py` in `docs/audits/0908-loud-failure-sweep-ledger.md` updated to `compliant` (preserving the 2 already-compliant rows `:1149` and `:2173`).
