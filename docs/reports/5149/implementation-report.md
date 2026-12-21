# Implementation report: issue 5149

## What changed

`config/fleet-models.toml` gains four entries and loses none:

- `[models.agy-claude-opus-high]`: provider `agy`, id `claude-opus-5-5-high`, status `live`.
- `[models.agy-claude-sonnet-high]`: provider `agy`, id `claude-sonnet-5-5-high`, status `live`.
- `worker-3p = "agy-claude-opus-high"` under `[roles]`.
- `worker-3p-fast = "agy-claude-sonnet-high"` under `[roles]`.

Both ids were already in `tests/fixtures/agy_models.txt`, the recorded output of `agy models`. The 17 roles that stood before read exactly as they did: the diff of the file holds added lines only.

## Two side effects of the new entries, closed in the same change

The first Claude ids under provider `agy` broke two assumptions in code that reads the switch. Each is closed here so that nothing but the two new roles behaves differently.

1. `assemblyzero/core/config.py`: `AGY_GEMINI_MODELS` was every id the switch reaches through agy, which until now meant Gemini ids only. With the two Claude ids in it, the adversarial reply check (`verify_model_is_pro` in `assemblyzero/workflows/testing/adversarial_gemini.py`) would have accepted a reply that names a Claude model as "an allowed Gemini model". The set now keeps only ids that start with `gemini-`, the same prefix `GeminiClient` requires. For the ids on main today the set is unchanged.
2. `assemblyzero/fleet_models.py`: the `--check` report pads the model name to 22 characters with no space after it. `agy-claude-sonnet-high` is 22 characters, so its line read `agy-claude-sonnet-highagy`. The report now puts a space between its columns. Each line still splits on whitespace into the same five fields.

## What did not change

No role was re-pointed. `reviewer`, `workflow`, `judge` and `vision` stay on `gemini-neon-high`, `listener` on `gemini-hydrogen-low`, `claude-session` on `claude-fable`. No code in this repository reads `worker-3p` or `worker-3p-fast`; they exist for launchers that ask the switch which model a worker session runs.

## The installed copy

`fleet_models.py` reads the operator's installed switch at the Projects root before this checkout's copy. The new roles answer from the installed copy only after it is installed again from this file. Until then `fleet_models.py worker-3p` stops with `no role 'worker-3p'`, which is the switch working as designed.

## Version

`pyproject.toml` stays at 0.1.0. The repository runs its tools from a checkout and publishes no distributable package, as the report for issue 5099 records.

## Rollback

Revert the commit. To switch the two roles off without a revert, set both new entries to `status = "retired"`: each worker role then stops loud, naming the role and the model.
