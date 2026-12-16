# Test report: #5106, two-lane Dependabot grouping by visibility

All tests stub the network and the PAT session; none calls GitHub, and no tool ran with `--apply`. Test repository names are invented.

## New tests

`tests/unit/test_generate_dependabot_yml.py` (R2, R3):

- `test_rendered_yml_passes_the_v2_schema` (both lanes): the rendered file for pip, npm, docker and github-actions validates with `jsonschema` against the part of the Dependabot v2 schema these files use, written in the test from GitHub's options reference: `version: 2`, `updates`, and per update only the known keys, an interval of daily, weekly or monthly, `day` only on a weekly schedule, and groups holding `patterns` and `update-types`.
- `test_private_lane_is_grouped_monthly_with_limit_2`, `test_public_lane_is_ungrouped_weekly_with_limit_5`: the private file has `groups:` with one minor+patch group per ecosystem, monthly, limit 2; the public file has no `groups:` text at all, weekly on Monday, limit 5.
- `test_lanes_differ_only_in_schedule_limit_and_groups`: with the interval, `day`, limit and `groups` removed, the two lanes parse to the same document.
- `test_render_requires_a_lane`, `test_header_names_the_lane`.
- `test_get_repo_info_reads_branch_and_visibility` (both visibilities), `test_get_repo_info_without_visibility_fails_closed`.
- `test_process_repo_apply_writes_the_lane_for_the_visibility` (both): the file put on the branch and the PR body carry the repository's lane.
- `test_process_repo_read_back_mismatch_fails_the_repo` (absent file, different file): the merge succeeded but the read-back differs, so the result is not ok, starts `READ-BACK MISMATCH: PR #99 merged`, and stderr has the `ERROR:` line.
- `test_process_repo_dry_run_names_visibility_and_lane` (both).
- `test_process_repo_dry_run_makes_zero_write_calls_at_the_http_layer`: with `requests.get` answering by URL, a dry run calls GET only; `post`, `put`, `patch` and `delete` are never called.
- `test_security_only_leaves_a_private_repo_without_a_file`, `test_security_only_does_not_change_the_public_lane`.
- `test_main_security_only_flag_is_off_by_default` (with and without the flag): `main` passes `False` unless `--security-only` is given, and `apply` stays `False` without `--apply`.

`tests/unit/test_enable_dependabot.py` (R3):

- `test_apply_read_back_verifies_every_setting`: after the writes, three GETs in order (`/repos/owner/repo`, `/vulnerability-alerts`, `/automated-security-fixes`) and a `READ-BACK` line naming each setting as enabled.
- `test_apply_read_back_mismatch_fails_and_names_it`, five cases: security updates read back disabled, security updates absent, vulnerability alerts 404, automated fixes `enabled: false`, automated fixes HTTP 403. Each fails the repository with `FAILED READ-BACK:` and the setting, expected and observed state.

`tests/unit/test_new_repo.py` (R2): `test_private_repo_gets_grouped_monthly_limit_2`, `test_public_repo_gets_ungrouped_weekly_limit_5`, `test_create_requires_a_visibility`, `test_scaffold_step_passes_visibility_from_public_flag`.

## Changed tests

- `tests/unit/test_enable_dependabot.py`: `test_dry_run_makes_no_mutations` now also asserts one GET only and no POST or DELETE; `test_apply_makes_three_api_calls` and `test_apply_records_http_status_per_action` answer GETs by URL, and the first now expects four GETs (state plus three read-backs).
- `tests/unit/test_generate_dependabot_yml.py`: `test_render_reuses_scaffolder_format` runs for both lanes; the process-repo tests patch `get_repo_info` in place of the removed `get_default_branch`, use an invented repository name, and the full-flow test asserts the read-back call.
- `tests/unit/test_new_repo.py`: the existing dependabot tests pass `private=` and run for both lanes; the limit and grouping asserts moved to the lane tests.
- `tests/unit/test_fleet_ops_loud_failure_4051.py`: the two `process_repo` tests patch `get_repo_info` in place of `get_default_branch`.

## Targeted run

`poetry run pytest tests/unit/test_enable_dependabot.py tests/unit/test_generate_dependabot_yml.py tests/unit/test_new_repo.py tests/unit/test_new_repo_post_create_hooks.py tests/unit/test_fleet_ops_loud_failure_4051.py tests/unit/test_fail_open_audit.py`: 352 passed, 0 failed. Before the change, the first four files gave 196 passed.

## Lint

`ruff check` on the seven changed Python files gives the same findings as on main (19, all pre-existing), so the change adds none. `tools/audit_fail_open.py --check`: PASS.

## Full suite

`poetry run pytest -q -p no:cacheprovider` in the background, after the last code commit: 18195 passed, 0 failed, 66 skipped, 107 deselected, 6 xfailed, 39 warnings, in 708.72s (0:11:48), exit code 0.
