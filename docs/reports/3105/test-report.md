# Test Report: batch D53, the harvest tool (#3105, #3106, #3107)

New test file: `tests/unit/test_harvest_report_3105_3106_3107.py`, 12 tests. Each builds a tmp AssemblyZero root that is its own git repository (one empty commit, empty `.claude/commands`, `.claude/tools`, `.claude/templates`) and a child project `widgetco`; `main()` runs in-process with the module's `ASSEMBLYZERO_ROOT`, `REGISTRY_PATH` and `sys.argv` patched, and asserts `operator_alerts == []`. The one child process is `--help`.

## Before the change (untouched code)

9 failed, 3 passed.

| Test | Issue | Before | After |
|------|-------|--------|-------|
| `test_a_lowercase_name_with_for_phrase_is_medium` | #3105 | fail (`high`) | pass |
| `test_b_file_naming_no_project_is_high` | #3105 guard | pass | pass |
| `test_b_mixed_case_name_with_for_phrase_is_medium` | #3105 guard | pass | pass |
| `test_c_main_ranks_project_specific_tool_medium` | #3105 | fail (exit 1) | pass |
| `test_d_helper_reads_head` | #3106 | fail (no helper) | pass |
| `test_d_helper_raises_outside_a_repository` | #3106 | fail (no helper) | pass |
| `test_e_markdown_stamps_commit` | #3106 | fail (exit 1) | pass |
| `test_e_json_stamps_commit` | #3106 | fail (exit 1) | pass |
| `test_f_scan_with_candidates_exits_0` | #3107 | fail (exit 1) | pass |
| `test_g_scan_without_candidates_exits_0` | #3107 guard | pass | pass |
| `test_h_docstring_states_exit_status` | #3107 | fail | pass |
| `test_h_help_states_exit_status` | #3107 | fail | pass |

## After the change

AFTER_COUNTS_PENDING

## Existing tests run unchanged

EXISTING_PENDING

## Audits and lint

AUDIT_PENDING

## Full unit suite

SUITE_PENDING
