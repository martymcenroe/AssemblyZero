# Test report: wiki mirror drift

Documentation only. The targeted tests that read wiki/ paths are named in the PR body: 118 passed. The driver's --docs-only covers only paths under docs/, so the full unit suite ran from the worktree with `poetry run pytest tests/unit/ -q`: 17287 passed, 66 skipped, 7 deselected, 6 xfailed, 0 failed.
