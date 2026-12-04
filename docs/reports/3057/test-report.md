# Test report: issues 3057, 3058 and 3060 (batch D42)

New file: `tests/unit/test_n4_batch_prompt_request_cap_mock_path_3057_3058_3060.py`, 16 tests. The one seam is `orchestrator.call_claude_for_file`, replaced by a fake that records the prompt, `file_path`, seat and system prompt; the provider gate behind it refuses. Each `implement_code` test runs in a git-initialised `tmp_path` repository.

## Before the change (untouched code at `a56a961c`)

Log `new-tests-before.txt`: 11 failed, 5 passed.

| Test | Issue | Before | Why it failed |
|---|---|---|---|
| a batch prompt asks for several files | 3057 | failed | no `batch` keyword |
| b single-file prompt unchanged | 3057 | failed | passes `batch=False`, no such keyword |
| c stable body the same for both | 3057 | failed | no `batch` keyword |
| d batch call carries batch prompt, no file_path | 3057 | failed | single-file system prompt, `file_path` `src/pkg/a.py` |
| e per-file call keeps single-file prompt | 3057 | passed | pins the per-file path |
| f unparseable batch falls back | 3057 | passed | pins the fallback |
| g system prompt replaces the LLD term | 3058 | failed | third argument is a TypeError |
| g completed files add the same term | 3058 | failed | third argument is a TypeError |
| h large system prompt prunes the message | 3058 | failed | no `[PRUNE]`, full message sent |
| i message over the old cap still prunes | 3058 | passed | pins the old guard |
| j small request prunes nothing | 3058 | passed | pins no-prune |
| k token halt counts the test content | 3058 | failed | did not raise; the call went out |
| m request still over the cap warns | 3058 | failed | no `[WARN]` line |
| n completed_files names the written path | 3060 | failed | literal `issue_{issue_number}_impl.py` |
| o completed_files holds the written content | 3060 | passed | pins the pair |
| p absent issue number falls to 42 | 3060 | failed | literal `issue_{issue_number}_impl.py` |

Case (l) of the order is covered by existing tests, run unchanged: the 800,000-character LLD halt in `tests/unit/test_n4_halt_events_name_repo_and_reason_3055.py` and `test_946_context_over_the_limit` in `tests/unit/test_orchestrator_loud_failure.py`, whose `lambda *_a` patch still fits the positional third argument. Case (q) is `tests/unit/test_testing_workflow.py::TestImplementCodeAdditional::test_mock_implement_code`, run unchanged.

## After each step

- #3057 (log `after-3057.txt`): the new file's #3057 class with `test_stable_system_prompt.py`, `test_tdd_context_injection.py`, `test_batch_file_generation.py`, `test_batch_prompt_file_tags_3046.py`, `test_single_file_prompt_no_dead_params_3047.py`, `test_orchestrator_loud_failure.py`, `test_testing_execution_batch3_4299_4312.py`, `test_implement_code_routing.py`: 138 passed.
- #3058 (log `after-3058.txt`): the whole new file with `test_orchestrator_loud_failure.py`, `test_n4_halt_events_name_repo_and_reason_3055.py`, `test_n4_large_file_edit_script.py`, `test_implement_code_retry.py`, `test_implementation_edit_script_fix.py`, `test_freeze_tests_symmetry_break.py`, `test_edit_scoping_uses_repo_root_3053.py`, `test_implement_code_shim_exports.py`, `test_stable_system_prompt.py`, `test_testing_execution_batch3_4299_4312.py`: 188 passed, 2 failed (the two #3060 tests, n and p, whose fix is the next step).
- #3060 (log `after-3060.txt`): the whole new file with `test_testing_workflow.py::TestImplementCodeAdditional` (which holds `test_mock_implement_code`, unchanged) and `test_implement_code_shim_exports.py`: 23 passed.

- After the lint fix to the new file (log `new-tests-after.txt`): 16 passed, 0 failed.

## Audit tests and ruff

- `tests/unit/test_fail_open_audit.py`, `tests/unit/test_gate_registry.py`, `tests/unit/test_audit_gate_hygiene_4248.py` (log `audit.txt`): 108 passed. `assemblyzero/core/gate_registry.py` and `tests/fixtures/loud_failure_baseline.json` are unchanged.
- `ruff check` on `orchestrator.py`, `prompts.py`, `context.py` and the new test file (log `ruff-branch.txt`): 6 findings, the same six codes origin/main's copies of the three source files carry (log `ruff-main.txt`: SIM103 in `context.py`, I001, SIM102, RUF059 and BLE001 in `orchestrator.py`, I001 in `prompts.py`), at shifted lines. The new test file has none; it had one C408 before the fix.

## Full suite

17617 passed, 66 skipped, 7 deselected, 6 xfailed, 0 failed (682.00s)
