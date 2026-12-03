# Test Report: Issue #4083 — Loud Failure for `tools/new_repo.py`

## Verification Summary

| Suite | Command | Result |
|---|---|---|
| Ruff lint | `poetry --directory /home/mcwiz/Projects/AssemblyZero-4083 run ruff check tools/new_repo.py tests/unit/test_new_repo_loud_failure_4083.py tests/unit/test_loud_failure_check.py` | `All checks passed!` |
| Targeted loud-failure & baseline checks | `poetry --directory /home/mcwiz/Projects/AssemblyZero-4083 run pytest tests/unit/test_loud_failure_check.py tests/unit/test_new_repo_loud_failure_4083.py -q` | `46 passed in 2.59s` |
| Existing `new_repo` test suite | `poetry --directory /home/mcwiz/Projects/AssemblyZero-4083 run pytest tests/unit/test_new_repo*.py ... -q` | `395 passed` |
| Full unit test suite | `poetry --directory /home/mcwiz/Projects/AssemblyZero-4083 run pytest tests/unit -q` | `16199 passed, 67 skipped, 7 deselected, 7 xfailed in 648.99s` |

## Baseline Verification

- `tools/audit_loud_failure.py --write-baseline` reduced the baseline count from **83** to **80**, removing all 3 remaining `tools/new_repo.py` baseline entries (`_create_repo::swallowed_handler::1`, `_create_repo::swallowed_handler::2`, `run_post_create_hooks::swallowed_handler::1`).
- `BASELINE_CEILING` in `tests/unit/test_loud_failure_check.py` lowered from `83` to `80`.
- All 68 non-compliant ledger rows for `tools/new_repo.py` in `docs/audits/0908-loud-failure-sweep-ledger.md` updated to `compliant` (preserving the 5 already-compliant rows).
