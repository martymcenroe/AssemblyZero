# Test Report — Issue #5162

All runs on 2026-12-23.

## Automated checks

- `poetry run pytest tests/unit/test_fleet_models.py -q`: **32 passed**.
- `ruff check tests/unit/test_fleet_models.py assemblyzero/fleet_models.py`: All checks passed!
- Full repository suite (`poetry run pytest -q`), on `main` at 53839b61 with this change: **18,592 passed, 65 skipped, 107 deselected, 6 xfailed, 0 failed** in 1444.92s (exit 0).
- An earlier full run, on `main` at 117724cf with this change, showed 5 failed and 18,586 passed. All five were in `tests/unit/test_protection_audit_rate_limit_3181.py`, which also failed on a clean `main`; that was #5163, landed first.

## The switch itself

- This checkout's copy, read through `fleet_models.report(fleet_models.FILE)`:
  - `judge            agy-claude-opus-high   agy          claude-opus-5-5-high  live`
  - `second-eye       codex-sol              codex        gpt-6.1-sol  live`
  - `fleet_models.problems(fleet_models.FILE)` is `[]`.
- `git diff -U0 config/fleet-models.toml` shows two changed lines: the `judge` word and the comment above the agy Claude models.

## Not met on this machine

The issue's first test asks that `poetry run python assemblyzero/fleet_models.py --check` report `judge` on `agy-claude-opus-high`. On a machine with an installed switch, `--check` reads the installed copy, and here it still printed `judge            gemini-neon-high       agy          gemini-4-neon-high  live`. That line changes when the installed switch does, which this change cannot do.
