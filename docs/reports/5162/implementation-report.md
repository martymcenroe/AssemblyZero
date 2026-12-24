# Implementation Report — Issue #5162

## Summary

The `judge` role in this checkout's `config/fleet-models.toml` moves from `gemini-neon-high` to `agy-claude-opus-high` (`claude-opus-5-5-high`, reached through agy). No other role changes, and `second-eye` stays on `codex-sol`.

## Changes

1. **`config/fleet-models.toml`**, two lines:
   - `[roles]`: `judge = "agy-claude-opus-high"`.
   - The comment above `[models.agy-claude-opus-high]` said only the worker roles name the agy Claude models. It now names the judge too.
2. **`tests/unit/test_fleet_models.py`**:
   - `judge` leaves `ROLES_BEFORE_5149`, the table of roles that keep their earlier models.
   - `AGY_CLAUDE_ROLES` names the roles that may name an agy Claude model: `worker-3p`, `worker-3p-fast` and `judge`.
   - `test_5149_t3_no_named_role_changes_and_only_expected_roles_name_the_agy_claude_models` asserts `judge` names `agy-claude-opus-high` and that exactly those three roles name an agy Claude model.

## What this change reaches

- `assemblyzero/fleet_models.py` reads this checkout's copy only where no switch is installed, as in CI or a standalone checkout. Where a switch is installed at the Projects root, that copy is the one read, and this change does not alter it.
- No tool in this repository asks for the `judge` role: the only use of the word in `assemblyzero/` and `tools/` is the example in the reader's own docstring.

## Going back

One word: `judge = "gemini-neon-high"`. Both model entries stay `live`.
