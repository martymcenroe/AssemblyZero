# Test report: #5111, existing dependabot.yml lane report and conversion

All tests stub the network and the PAT session; none calls GitHub, and no tool ran with `--apply`. Test repository names are invented.

## New tests

`tests/unit/test_generate_dependabot_yml.py`:

- `test_in_lane_file_is_reported_in_lane_and_left_alone` (both visibilities; dry run, and `--apply --convert-existing`): R1, the file equal to the rendered lane reports `in lane` with the lane text; no write call.
- `test_other_lane_file_reports_differs_from_the_repos_lane` (both): R1, a public-lane file on a private repository reports `differs from the private lane` and names `--convert-existing`; no write call.
- `test_without_the_flag_apply_never_changes_a_differing_file`: R2, `--apply` alone makes no write call.
- `test_flag_without_apply_is_a_dry_run`: R4, `WOULD convert`, no write call.
- `test_apply_with_the_flag_converts_a_generated_file` (other-lane file; pre-lane file proved by its `new_repo_setup.py` header): R2, the private-lane rendering is put on branch `42-convert-dependabot-yml` with the existing sha `oldsha`, a PR titled `chore(deps): convert dependabot.yml ...` opens with exactly one `Closes #42`, merges, and the merged file is read back from `main`.
- `test_hand_edited_file_is_custom_and_never_rewritten` (dry run; `--apply`; `--apply --convert-existing`): R3 as narrowed by the pick, a headerless file with an extra `updates` entry is `custom` and gets no write call.
- `test_conversion_read_back_mismatch_fails_the_repo`: the merged file reads back as the old file; the repository fails with `READ-BACK MISMATCH: PR #99 merged` and an `ERROR:` line on stderr.
- `test_open_conversion_pr_skips_the_repo`, `test_security_only_leaves_an_existing_private_file_as_is`, `test_unreadable_existing_file_fails_the_repo`.
- `test_dry_run_on_an_out_of_lane_file_makes_only_get_calls` (with and without the flag): R4, with `requests.get` answering by URL, a dry run over an existing out-of-lane file calls GET only; `post`, `put`, `patch` and `delete` are never called.
- `test_put_updated_file_sends_the_existing_sha_and_normalizes_crlf`, `test_has_generator_header` (current header, pre-rename header, none).
- `test_main_convert_existing_flag_is_off_by_default` (with and without the flag), `test_main_summary_counts_each_existing_files_lane`.

## Changed test

`test_process_repo_skips_when_file_exists` became `test_process_repo_skips_an_in_lane_file_when_it_exists`: R1 replaces the bare `already has` skip line with the lane report.

## Runs

- `poetry run pytest tests/unit/test_generate_dependabot_yml.py tests/unit/test_fail_open_audit.py tests/unit/test_fleet_ops_loud_failure_4051.py`: 188 passed.
- Full suite, `poetry run pytest` on head 3d679034: 18318 passed, 0 failed, 66 skipped, 107 deselected, 6 xfailed, in 683.97s.
- `poetry run ruff check .`: 1737 findings on the branch and 1737 on main; the one finding in the two changed files (an unused `noqa` on the test's import) predates this change.
