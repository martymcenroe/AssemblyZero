# Implementation Report: Issue #5168

## Changes

1. **`config/fleet-models.toml`**
   - It opens by saying it is the backup copy, read only where no switch is installed at the Projects root.
   - `judge = "gemini-neon-high"`, as in the live switch. No other role changes.
   - The comment above the agy Claude models names the roles that use them now.
2. **`docs/runbooks/0958-the-fleet-model-switch.md`** says which of the two copies is read, and that an edit to the backup changes nothing where a switch is installed.
3. **`tests/unit/test_fleet_models.py`**: `judge` returns to the table of roles on their earlier models and leaves the set of roles that name an agy Claude model.

## What this change reaches

Only a machine with no installed switch, as in CI or a standalone checkout. No tool in this repository asks for the `judge` role.

## Going back

One word: `judge = "agy-claude-opus-high"`. Both model entries stay `live`.
