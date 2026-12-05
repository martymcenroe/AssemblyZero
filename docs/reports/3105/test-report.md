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

12 passed, 0 failed in the new file. Step by step, run with the 4643 and 4774 files: after the #3105 change 8 failed, 63 passed (only `test_c` of the #3105 tests still failing, on the exit code); after the #3106 change 6 failed, 65 passed (both `test_d` passing; `test_c`, both `test_e` and `test_f` failing only on the exit code); after the #3107 change all pass.

## Existing tests run unchanged

Run together with the new file after the last change: 128 passed, 0 failed.

- `tests/unit/test_az_tools_loud_failure_4643.py` (its `test_446_empty_registry_children_alerts_and_exits_1` pins that a scan that could not run still exits 1)
- `tests/unit/test_projects_roots_conversion_4774.py`
- `tests/unit/test_janitor/test_probes.py`
- `tests/unit/test_janitor_loud_failure_4583.py`
- `tests/unit/test_harvest_interpreter_2947.py`

No existing test was edited.

## Audits and lint

- `tests/unit/test_fail_open_audit.py`, `tests/unit/test_gate_registry.py`, `tests/unit/test_audit_gate_hygiene_4248.py`: 108 passed, 0 failed. No new `except` and no new `error_message` site; no baseline edited.
- `ruff check` on `tools/assemblyzero-harvest.py` and the new test file: all checks passed. origin/main's copy of the tool: all checks passed. The change adds no finding.

## Full unit suite

Run once by the lander on the branch rebased onto origin/main `07910eae`, rootdir `/home/mcwiz/Projects/AssemblyZero-3105`: 17825 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed, 39 warnings in 967.14s (0:16:07). Exit code 0.
