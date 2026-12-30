# Test Report: Issue #5168

All runs on 2026-12-30.

- `poetry run pytest tests/unit/test_fleet_models.py tests/unit/test_fleet_models_installed_root.py tests/unit/test_gemini_verification_page.py -q`: 63 passed.
- Full suite, `poetry run pytest -q`, on `main` at 796026a4 with this change: 18,596 passed, 65 skipped, 107 deselected, 6 xfailed, 0 failed, in 1311.15s (exit 0).
- `ruff check tests/unit/test_fleet_models.py`: all checks passed. Over the whole repository ruff reports 1,596 errors; the one Python file changed here holds none of them.
- The assignments under `[roles]` were compared with the live switch's: no difference.
