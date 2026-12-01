# Implementation report: issue 4824

`config/fleet-models.toml`: added live entry `gemini-neon-high` (agy, `gemini-4-neon-high`). Roles workflow, reviewer, judge, vision and listener now use it; role screen uses `gemini-hydrogen-low`. The three gemini-3.8-flash entries are `retired`. `gemini-pro-orchestrator-argon` joins the forbidden list, since agy 1.5.20 offers Argon only under that id.

Literal 3.8 ids that would now fail: `GeminiProvider.MODEL_MAP` 3.8-flash aliases (llm_provider.py) resolve through the switch; the probe prefix in `tools/agy_agent_probe.py` and `tools/agy_exit_probe.py` is now `gemini-4-neon-`; `tools/model_scorecard.py` gains the two new ids. The recorded `agy models` fixture is re-recorded, and the wiki page and tests that pinned the old ids follow.
