# Implementation report: #5098, the model switch names the model for interactive Claude Code sessions

## Change

`config/fleet-models.toml` had no role for interactive Claude Code sessions, so their model could not be changed by one word in the switch. It now has:

- a live `[models.claude-fable]` entry: provider `claude`, id `claude-fable-5-2`, status `live`, placed after `[models.claude-haiku]`;
- a `claude-session = "claude-fable"` role under `[roles]`, after `writer-light`, with the comment `# Interactive Claude Code sessions launched across the fleet.`

No other role or model entry is changed: `harness-test`, `writer-deep`, `writer-fast`, `writer-light` and every non-Claude role keep their models, so subagent and headless roles stay independently controlled. `assemblyzero/fleet_models.py` is unchanged: its schema already accepts provider `claude`, and no `[policy].forbidden` family is contained in `claude-fable-5-2`.

## The switch, read back

`poetry run python assemblyzero/fleet_models.py --check` exits 0, and its last line is `claude-session  claude-fable          claude      claude-fable-5-2  live`, with no `NO LIVE MODEL` line. `poetry run python assemblyzero/fleet_models.py claude-session` prints `claude claude-fable-5-2`.

## Readers of the switch

The other readers, `assemblyzero/core/config.py`, `assemblyzero/core/preflight.py`, `assemblyzero/core/llm_provider.py`, `tools/agy_exit_probe.py`, `tools/agy_agent_probe.py` and `tests/unit/test_agy_catalog.py`, read the `agy` provider or named non-Claude roles only, so the new entry changes nothing they read. No launcher is changed to read `claude-session` in this issue.

## Version

No distributable package's code changes; the version stays 0.1.0.

## Full suite

18146 passed, 0 failed, 66 skipped, 107 deselected, 6 xfailed, 39 warnings, in 664.66s (0:11:04), exit code 0. The test report gives the run.
