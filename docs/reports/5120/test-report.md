# Test report: #5120, a generated dependabot.yml edited by hand afterwards is never rewritten

All tests stub the network and the PAT session; none calls GitHub, and no tool ran with `--apply`. Test repository names are invented.

## New tests

`tests/unit/test_generate_dependabot_yml.py`:

- `test_header_file_with_one_changed_line_makes_zero_write_calls` (base: in-lane, other-lane, pre-lane a95c8413, pre-lane bea362b3; both visibilities; `--apply --convert-existing`, `--apply`, `--convert-existing` alone, neither): R1, the base rendering with one line changed and its header kept is `edited after generation`, says `never rewritten`, and none of `create_issue`, `create_branch`, `put_new_file_on_branch`, `put_updated_file_on_branch`, `create_pr`, `merge_pr` is called.
- `test_edited_file_under_apply_and_the_flag_makes_zero_writes_at_the_http_layer`: R1 at the HTTP layer, `--apply --convert-existing` over an edited file calls `requests.get` only; `post`, `put`, `patch` and `delete` are never called.
- `test_main_dry_run_counts_edited_files_on_their_own_line` (with and without `--convert-existing`): R2, a dry run through `main` and the real `process_repo` over five stubbed repositories (in lane, edited, custom, other lane, no file) prints the existing `1 in lane, 1 differ from their lane, 1 custom.` line and, on its own line, `Existing .github/dependabot.yml: 1 edited after generation (generator header, but no known rendering; never rewritten).`; no write call.
- `test_recovered_pre_lane_renderings_are_frozen_byte_for_byte`: `PRE_LANE_RENDERERS` names a95c8413 and bea362b3, and each frozen renderer's output for pip + github-actions equals the literal file written out from that commit's source.
- `test_each_unedited_pre_lane_rendering_classifies_as_differs` (each recovered rendering; five marker sets; both visibilities): unedited it is `differs`; with one line changed it is `edited after generation`.
- `test_known_rendering_without_its_header_is_custom` (both visibilities): a file without the header is still `custom`.

## Changed tests

- `PRE_LANE_FILE` was an invented, truncated file that held the old header. Under #5120 the header alone proves nothing, so it would now be `edited after generation`; it is replaced by the real a95c8413 rendering for pip + github-actions, written out byte for byte, and `PRE_LANE_FILE_1611` adds the bea362b3 rendering.
- `test_apply_with_the_flag_converts_a_generated_file` now runs for the other lane's rendering and each recovered pre-lane rendering, on both visibilities: each, unedited, still converts under the flag.

Unchanged and still passing: `test_in_lane_file_is_reported_in_lane_and_left_alone` (an in-lane file is left alone) and `test_hand_edited_file_is_custom_and_never_rewritten` (a file without the header is custom).

## Before the fix

With the tool change stashed and only the new tests in place, 56 tests failed. The R1 test failed on its first assertion, `Expected 'create_issue' to not have been called. Called 1 times.`; the R2 test failed because the edited file was counted as `differ`; the HTTP-layer test failed when the unfixed tool went on to create the branch.

## Runs

- `poetry run pytest tests/unit/test_generate_dependabot_yml.py tests/unit/test_fail_open_audit.py`: 188 passed.
- Full suite, `poetry run pytest` on head 17a5d943: 18466 passed, 0 failed, 66 skipped, 107 deselected, 6 xfailed, in 740.57s.
- Frozen-renderer check against `git show` at a95c8413, bea362b3 and e0a4dc5e^: 8/8 marker subsets byte-equal at each.
- `poetry run ruff check .`: 1737 findings on the branch and 1737 on main; the one finding in the two changed files (an unused `noqa` on the test's import) predates this change.
