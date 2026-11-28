# Implementation report: rewrite old roots to the new place (#4814)

Source: the coordinator's session of 2026-11-28.

AssemblyZero and the other repositories moved from `/mnt/c/Users/mcwiz/Projects/<name>` to `/home/mcwiz/Projects/<name>`. The rewrite tool changed each old root in tracked files to its new place and held for a person every line it could not judge.

## What changed

- First commit, the whole rewrite on origin/main: 143 lines in 28 files, 2 of them CLAUDE.md lines; 5419 lines kept; 34 held for a person (left as they were).
- `.agents/rules/repo-claude-md.md` regenerated from CLAUDE.md; the generator's check mode reports it clean.
- Second commit: the sixteen runbooks under `docs/runbooks/` that the kept branch `4780-runbook-paths` changes were put back to origin/main's text, left to that branch. Of the sixteen, eleven had rewritten lines (49 lines in total); five (0926, 0927, 0934, 0940, 0952) had none.
- Net change of the pull request: 94 lines in 17 files rewritten, plus the regenerated agy copy and these two reports (20 files in `git diff --stat origin/main`). The last dry run reads: `DRY RUN: 49 lines in 11 files would change; 5417 lines kept; 0 CLAUDE.md lines; 34 held for a person`; the 49 lines are the eleven runbooks left to the kept branch.

## What was restored, and why

- The sixteen runbooks, as above, by instruction: the kept branch changes them.
- Membrane: every changed line outside those sixteen was checked against the list of private repositories; none names one. No other line was restored.
- Windows spellings in code: no Python or other code file changed. `.assemblyzero/config.example.json` lines 5 and 6 carry the share spelling in its `windows` field by design.

## Tests

Not data-only: `.assemblyzero/config.example.json` and `.implement-status-608.json` are JSON that code may read, so the full suite runs; see the test report.

## Suite result

- This branch: 15 failed, 15417 passed, 83 skipped, 99 deselected, 7 xfailed.
- origin/main, same command: 16 failed, 15416 passed, 83 skipped, 99 deselected, 7 xfailed.
- The 15 failures of this branch all fail on main too (none is new):
  - `tests/unit/test_cascade_hook_integration.py::TestClaudeMdCascadeRule::test_forbids_numbered_options`, `test_open_ended_phrasing`, `test_rule_present`, `test_section_correct`
  - `tests/unit/test_cascade_hook_integration.py::TestHookExitCodes::test_hook_allows_clean_output`, `test_hook_allows_empty_output`, `test_hook_allows_permission_prompt`
  - `tests/unit/test_generate_spec_loud_failure.py::TestCompliantRows::test_425_a_drafter_that_cannot_be_built_halts`
  - `tests/unit/test_green_collection_failure_on_planned_module.py::TestContinueOnCollectionErrors::test_run_pytest_passes_the_flag_when_asked`
  - `tests/unit/test_green_loop_contract.py::TestCoverageScopeIsTheWholeFeature::test_one_cov_flag_per_target_in_order`, `test_a_single_string_is_a_one_entry_list`, `test_no_targets_means_no_cov_flags`
  - `tests/unit/test_projects_root.py::test_projects_is_the_checkouts_parent`, `test_the_default_is_the_projects_root`
  - `tests/unit/test_repo_drift_check.py::test_the_root_is_derived_not_spelled`
- Failing on main only: `tests/unit/test_issue_161.py::test_040`.
