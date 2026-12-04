# Test report: N9 cleanup helpers (batch D27)

Issues: #3018, #3019, #3020, #3022.

## New tests: `tests/unit/test_cleanup_helpers_3018_3022.py`

Real files and real git in `tmp_path`. Git runs with `GIT_CEILING_DIRECTORIES`
set to `tmp_path`, so no enclosing repository can answer for a test directory.
The only wrappers are recording spies that call through to the real function.

Run against the untouched code first: 10 failed, 36 passed across the three
files (log `data/scratch-2026-12-04-d27/01-failing-first.txt` in the primary
checkout). Each failure was for the reason the test names.

| Test | Requirement | Before the fix |
|------|-------------|----------------|
| `test_3020_summary_is_written_with_an_explicit_utf8_encoding` | #3020 R1 | fails: `[{}] != [{'encoding': 'utf-8'}]`. The bytes alone pass on Ubuntu's UTF-8 locale; the keyword is what fails. |
| `test_3020_no_write_text_under_workflows_leaves_its_encoding_to_the_locale` | #3020 R2 (sweep) | fails with one finding, `cleanup_helpers.py:611` |
| `test_3022_a_merged_branch_is_deleted` | #3022 | passes (kept behaviour) |
| `test_3022_an_absent_branch_is_false_and_no_delete_runs` | #3022 R1, R2 | fails: `branch -d` ran |
| `test_3022_an_unmerged_branch_raises_and_is_kept` | #3022 | passes (kept behaviour, now proven with real git) |
| `test_3022_guard_a_directory_that_is_not_a_repository_is_not_already_gone` | #3022 hazard | guard; passes before and after |
| `test_3018_an_artifact_without_a_figure_is_not_measured` | #3018 R1 | fails: `[0.0, 0.0]` |
| `test_3018_two_unmeasured_iterations_are_not_a_stall` | #3018 R2 | fails: `(True, 2)` |
| `test_3018_a_stall_is_only_between_adjacent_measurements` | #3018 R2 | guard; passes before and after |
| `test_3018_kept_two_equal_measurements_are_a_stall` | #3018 R2 | passes (kept behaviour) |
| `test_3018_an_unmeasured_row_renders_a_dash` | #3018 R3 | fails: no dash row |
| `test_3018_two_unmeasured_artifacts_end_with_no_stall_claimed` | #3018 | fails: stall claimed |
| `test_3019_artifacts_sort_by_their_numeric_prefix` | #3019 R2 | fails: `10-` first |
| `test_3019_a_prompt_and_response_about_a_coverage_file_are_not_iterations` | #3019 R1 (as decided) | fails: three snapshots |

## Existing tests rewritten

- `test_cleanup_helpers.py::test_delete_local_branch_success`: the stub is now
  called twice, because a read-only `rev-parse` asks whether the branch exists
  before the `-d` delete runs. The exact `branch -d` argv is still asserted
  (`assert_any_call`), the `rev-parse` argv is added, and the call count is
  pinned at 2.
- `test_cleanup_helpers.py::test_delete_local_branch_not_found`: was a stub
  raising git's English stderr; now a real empty repository.
- `test_cleanup_helpers_loud_failure.py`: the three ledger-193 stubs
  (`test_193_a_branch_delete_refused_for_another_reason_raises`,
  `test_193_kept_git_saying_not_found_is_false`,
  `test_193_another_branchs_not_found_is_not_this_ones`) pinned git's prose,
  and the first passed only because its stub raised on every call. Their cases
  now run against real git in the new file: absent, unmerged, and not a
  repository.

Unchanged and still green: the callers' tests (`test_cleanup_stage.py`,
`test_cleanup.py`, `test_cleanup_orchestrator_batch2_4296_4308.py`, including
its real-git delete), and `test_extract_iteration_data_parses_green_phase`,
which pins `iteration == 1` for `052-green-phase.txt`.

## After the fixes

- Batch and caller tests (the three cleanup-helper files plus
  `test_cleanup_stage.py`, `test_cleanup.py`,
  `test_cleanup_orchestrator_batch2_4296_4308.py`): 85 passed.
- Audit tests (`test_fail_open_audit.py`, `test_gate_registry.py`,
  `test_audit_gate_hygiene_4248.py`): 108 passed. No baseline file changed.
  The new `rev-parse` check raises outside any handler, and the one remaining
  handler reports and re-raises.
- `ruff check` on the four touched files: one finding, `I001` (import order)
  at `cleanup_helpers.py:10`, which origin/main carries unchanged. The change
  adds none.
- Full unit suite (`pytest tests/unit/ -q`): 17264 passed, 0 failed,
  66 skipped, 7 deselected, 6 xfailed, in 9 min 10 s.
