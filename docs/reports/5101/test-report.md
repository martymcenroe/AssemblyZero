# Test Report: #5101

- `poetry run pytest tests/unit/test_fleet_models.py`: 21 passed.
- Proof the regression fails on the old tests: the four `test_5098_*` tests from origin/main were run with `INSTALLED` pointed at a valid file lacking the #5098 entries. t1, t2 and t4 failed (the default path read that file). The throwaway files were removed afterwards.
- Full suite: `poetry run pytest`, result recorded in the PR body.
- `poetry run ruff check tests/unit/test_fleet_models.py`: all checks passed, as on origin/main's copy.
