# Test report: #5105, private repositories behind a 2,500-minute monthly Actions ceiling

Every test stubs `gh` at the `run` boundary, with an invented owner `o` and invented repositories `o/public`, `o/private`, `o/private-two` and `o/gone`; the merge driver tests use an invented file under `tmp_path`. None calls GitHub, none starts the external merge driver, and `tools/dependabot_review.py` was never run against real repositories.

## Harness change

`tests/unit/test_dependabot_public_only.py`, `_fleet`: answers `gh api` with a billing usage report in the shape the real API returned (one `Actions Linux` entry per repository per day, plus an `Actions storage` entry of 99,999 per repository that would cross the ceiling if it counted). Unless a test passes its own, the answer is `OVER_CEILING` (2,500 private minutes), so the #4750 tests still see the private repository skipped, now for the ceiling. The harness also fixes the owner to `o`, the month to 2026-12, and the merge driver to ready unless `driver_ready=False`.

## New tests

In `tests/unit/test_dependabot_public_only.py`:

- R1 (a) `test_r1_under_the_ceiling_private_and_public_both_run`: 300 + 25 private minutes and 1,402 public ones print `325 / 2500`; the one billing call is `users/o/settings/billing/usage?year=2026&month=12`; both repositories are tested, approved and merged.
- R1 `test_r1_public_minutes_never_count_against_the_ceiling`: 2,499 private and 100,000 public minutes print `2499 / 2500` and the private repository runs.
- R1 (b) `test_r1_at_or_over_the_ceiling_skips_private_keeps_public`: 2,500 on one day, 2,499.5 + 0.5, and 3,000.25, each through the worker pool and through the pre-pass with `--limit`: the private repository is untouched, the reason line says the ceiling was reached, exactly once, and the public repository merges.
- R2 `test_r2_an_unreadable_billing_report_fails_closed_to_public_only`, eight cases: HTTP 403, `gh` missing (`FileNotFoundError`), malformed JSON, no `usageItems` list, an entry without a quantity, a negative quantity, a billed repository the listing lacks whose `gh repo view` fails, and a listed repository with no visibility whose `gh repo view` fails. Each prints `unknown / 2500`, prints `failing closed` exactly once with the reason, makes one billing call, skips the private repository and merges the public one.
- R3 `test_r3_every_fleet_run_starts_with_the_budget_line`: with no flag, `--public-only`, `--limit 5` and `--private-minutes-ceiling 100`, the budget line appears exactly once, before any repository is acted on.
- R3 `test_r3_public_only_overrides_private_even_under_budget`: 325 minutes with `--public-only` skips the private repository with the reason `--public-only was passed`.
- R3 `test_r3_the_ceiling_flag_overrides_the_ruling`: ceiling 300 with 325 minutes skips; ceiling 4,000 with 2,600 runs; ceiling 0 skips.
- R3 `test_r3_switch_off_makes_the_fleet_public_only`: `INCLUDE_PRIVATE_REPOS = False` under the ceiling skips the private repository and says the switch is off.
- `test_the_switch_defaults_on_behind_the_ruled_ceiling` (was `test_the_switch_defaults_off`): the switch is `True` and the ceiling 2500.
- `test_contradictory_or_negative_flags_stop_before_anything_runs`: `--private-minutes-ceiling -1`, and `--public-only --include-private`, exit non-zero with no `gh` call and no action.
- `test_repo_mode_with_include_private_reads_no_billing`: `--repo o/private --include-private` acts on the private repository with no billing call and no budget line, even with the month over the ceiling.
- `test_a_merge_driver_that_cannot_merge_skips_private`: under the ceiling, an unready merge driver skips the private repository with the reason logged once.
- `merge_driver_unready`: unset (`not_configured`); names a missing file (`not_configured`, the path absent from the reason); a file without the Dependabot flag (`no_dependabot_mode`); a read raising `PermissionError` (`driver_unreadable`, the path absent); a file with the flag (ready, `None`).

## Changed tests

- `test_repo_mode_skips_a_private_repo` also asserts no billing call and no budget line.
- `test_switch_on_processes_the_private_repo` runs under the ceiling; its `flag` case turns the switch off and passes `--include-private`.
- `test_fleet_listing_visibility_needs_no_second_call`: its second run bills only the listed public repository.
- `tests/unit/test_dependabot_review_loud_failure_4038.py::test_sites_2302_2402_worker_exception_alerts_and_main_exits_nonzero` stubs `read_private_minutes` with a failure, so its fleet sweep starts no `gh`.

## Runs

- Targeted: `poetry run pytest tests/unit/test_dependabot_public_only.py tests/unit/test_dependabot_review_loud_failure_4038.py tests/unit/test_fail_open_audit.py tests/unit/test_audit_gate_hygiene_4248.py`: 156 passed.
- `poetry run ruff check` on the three changed Python files: 5 findings, the same 5 DTZ005 the file has on main. On the whole tree: 1737 findings on the branch and 1737 on main.
- Fresh full suite, `poetry run pytest` at fcd41644, exit 0: 18292 passed, 0 failed, 66 skipped, 107 deselected, 6 xfailed, in 766.67 s.
