# Test report: #5142

- `poetry run pytest tests/unit/test_fleet_models.py -q`: 22 passed.
- Self-proof: `test_5098_t2` was edited to read the repository file by explicit path instead of `fleet_models.FILE`. The new test then failed with `Failed: DID NOT RAISE <class 'assemblyzero.fleet_models.ModelSwitchError'>` (1 failed, 21 passed). The edit was reverted and the file again shows 22 passed.
- `poetry run ruff check tests/unit/test_fleet_models.py`: All checks passed.
- Full suite: `poetry run pytest`, exit 0: 18526 passed, 66 skipped, 107 deselected, 6 xfailed, 39 warnings in 920.23s (0:15:20).
