# Implementation report: #5142

Follow-up: #5101, per PR #5140.

Added `test_5142_the_5098_tests_fail_when_the_repository_file_loses_the_claude_session_role` to `tests/unit/test_fleet_models.py`.

- It copies `config/fleet-models.toml` into the test's temp folder with the single `claude-session = "claude-fable"` line removed, and asserts the copy differs from the repository file by that line only.
- It points `fleet_models.FILE` at the copy and shows that `test_5098_t2_...` raises `ModelSwitchError` naming `claude-session`, and that `test_5098_t3_...` fails with an assertion naming `claude-session`.
- `config/fleet-models.toml` and `assemblyzero/fleet_models.py` are unchanged.
