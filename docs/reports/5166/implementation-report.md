# Implementation Report — #5166

## Summary
Splits automated bulk content roles off interactive `gemini-neon-high` in `config/fleet-models.toml`:
- Added `prose-judge = "agy-claude-sonnet-high"`, `translate = "agy-claude-sonnet-high"`, and `boundary-judge = "agy-claude-sonnet-high"` on the third-party pool.
- Routed `vision = "gemini-hydrogen-low"` (Flash-class, off interactive `gemini-neon-high`).
- Preserved `reviewer` and `workflow` on `gemini-neon-high`, `judge` on `agy-claude-opus-high`, and `second-eye` on `codex-sol`.

## Files Changed
- `config/fleet-models.toml`
- `tests/unit/test_fleet_models.py`
