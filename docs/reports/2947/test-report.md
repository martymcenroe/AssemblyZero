# Test report: batch D29 (#2947, #2966, #2967, #2956, #2972)

Run logs: `data/scratch-2026-12-04-d29/` in the primary checkout (not
committed).

## Before the fix (`01-new-tests-before-fix.txt`)

The five new files against untouched code: 20 failed, 10 passed.

- #2947 (a) passed before the fix: under `poetry run`, PATH resolves bare
  `python` to the same venv interpreter pytest runs under. (b) is the failing
  test, as the order provides: with an empty PATH the bare `python` child
  could not start (`FileNotFoundError: 'python'`). (c) is a guard and passed.
