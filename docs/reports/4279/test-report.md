# Test Report: Working-Directory Independence for Unit Tests

Issue verified: `#4279`.

## Linter Checks

- `poetry run ruff check tests/unit/test_cwd_independence_4279.py`: `All checks passed!`

## T1: All 13 Named Files + 5 T2-Fixed Files From an Empty External Directory

- Command: `poetry run pytest tests/unit/test_cwd_independence_4279.py -q`
- Result: `1 passed in 5.49s` (runs all 18 files in a subprocess with `cwd=tmp_path/empty_outside_cwd`, confirming exit 0 and zero skips).
- Before fixes: the 13 named files dropped from `340 passed, 1 skipped` (inside checkout) to `333 passed, 8 skipped` (outside checkout), and the full unit tier outside checkout produced `15 failed` and `16` additional silent skips.

## T2: Full Unit Tier Parity (Empty External Directory vs Checkout)

- **Empty external directory** (with worktree virtualenv active):
  - Result: `16617 passed, 66 skipped, 7 deselected, 6 xfailed, 37 warnings in 502.04s (0:08:22)`
- **Checkout root** (`poetry run pytest tests/unit/ -q`):
  - Result: `16617 passed, 66 skipped, 7 deselected, 6 xfailed, 37 warnings in 509.07s (0:08:29)`
- Exact 1-to-1 parity across passed, skipped, deselected, xfailed, and zero failures in both environments.
