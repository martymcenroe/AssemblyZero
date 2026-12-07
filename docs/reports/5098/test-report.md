# Test report: #5098, the model switch names the model for interactive Claude Code sessions

Logs are in `data/scratch-2026-12-07-5098/` of the primary checkout: `full-suite-5098.txt` for the full suite.

## New tests

Five tests in `tests/unit/test_fleet_models.py`, each reading the real `config/fleet-models.toml`, so removing or misconfiguring `claude-session` or `claude-fable` fails them:

- `test_5098_t1_the_real_file_has_a_live_claude_fable_entry_no_policy_refuses` (T1): `models["claude-fable"]` has provider `claude`, id `claude-fable-5-2`, status `live`; no `[policy].forbidden` family is contained in the id; `fault(table, "claude-session", "claude-fable")` is `None`.
- `test_5098_t2_the_claude_session_role_is_played_by_claude_fable` (T2): `model_for("claude-session") == Model(role="claude-session", name="claude-fable", provider="claude", id="claude-fable-5-2")`.
- `test_5098_t3_the_check_passes_and_the_cli_prints_the_session_model` (T3): `problems() == []`; the real script, started as a child by the test's interpreter, exits 0 for `--check` with no `NO LIVE MODEL` line, and prints exactly `claude claude-fable-5-2` for `claude-session`.
- `test_5098_t3_retiring_claude_fable_stops_the_session_role_with_no_fallback` (T3): a copy of the real file with `claude-fable` set to `retired` (the test first asserts the entry occurs exactly once) makes `model_for("claude-session", copy)` raise `ModelSwitchError` naming `claude-session`, `claude-fable-5-2` and `retired`.
- `test_5098_t4_the_subagent_and_headless_claude_roles_are_unchanged` (T4): `harness-test == "claude-haiku"`, `writer-deep == "claude-opus"`, `writer-fast == "claude-sonnet"`, `writer-light == "claude-haiku"`.

## Targeted run

`poetry run pytest tests/unit/test_fleet_models.py`: 20 passed, 0 failed (the 15 earlier tests and the 5 new ones).

## Lint

`ruff check tests/unit/test_fleet_models.py assemblyzero/fleet_models.py`: all checks passed. `ruff check .` over the repository: 1737 findings in this worktree and 1737 on the primary checkout's `main` at 15288b57, so the change adds none.

## Full suite

`poetry run pytest -q -p no:cacheprovider` in this worktree, one run in the background, after the last change to the test file: 18146 passed, 0 failed, 66 skipped, 107 deselected, 6 xfailed, 39 warnings, in 664.66s (0:11:04), exit code 0. The log holds no firing of the home-state guard or the drive-root guard.
