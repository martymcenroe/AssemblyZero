# Test Report — Standard 0034 Medium Tools Batch (#4029, #4037, #4084, #4090, #4105, #4106, #4640)

## Targeted Regression & Legacy Verification

- Command: `poetry run pytest tests/unit/test_medium_tools_loud_failure_4029.py tests/unit/test_loud_failure_check.py tests/unit/test_form_gate.py tests/unit/test_new_repo_post_create_hooks.py tests/unit/test_no_console_windows.py tests/unit/test_resume_after_ceiling_halt.py tests/unit/test_speedrun_roll_attempts.py tests/unit/test_speedrun_roll_detach.py tests/unit/test_speedrun_roll_follow.py tests/unit/test_speedrun_roll_verdict.py -q`
- Result: **249 passed, 3 skipped, 0 failed** in 48.40s.
- Also verified `test_readonly_attribute_audit.py`, `test_orchestrator_lands_through_driver.py`, `test_alert_channel_at_start.py` (included in full unit suite below).

## Full Unit Suite

- Command: `poetry run pytest tests/unit -q`
- Result: **16072 passed, 67 skipped, 7 deselected, 7 xfailed, 0 failed** in 541.17s (9m 01s).

## Linter & Loud-Failure Baseline

- Command: `poetry run ruff check` on all modified and added Python files.
- Result: **All checks passed!**
- Loud-failure baseline: regenerated cleanly from **89 -> 85** (`4` broad handlers removed from `tools/claude-usage-scraper.py`); `BASELINE_CEILING = 85` enforced by `tests/unit/test_loud_failure_check.py`.
