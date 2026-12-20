# Implementation report: issue 5144

The `listener` role in `config/fleet-models.toml` now names `gemini-hydrogen-low` instead of `gemini-neon-high`. That is the only change: one line in one file.

`gemini-hydrogen-low` was already defined and live, and `preflight` and `screen` already use it. No code in this repository names the `listener` role, so no code or test changed. The package version is not bumped, matching the last commits that changed a role in this file (issues 4822 and 4824), which did not bump it.

Rollback: set the line back to `listener = "gemini-neon-high"`.
