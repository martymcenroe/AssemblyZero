# Implementation Report: Tooling & Testing Ownership/Extraction Batch

Issues addressed: `#4188`, `#4220`, `#4267`, `#4270`.

## Summary of Changes

1. **Distinguish `gpg-agent` timeout from missing pinentry (issue `#4188`)**
   - `tools/_pat_session.py`: Added `GpgAgentTimeout(RuntimeError)` and `_is_agent_timeout(stderr)` checked before `GPG_NO_PROMPT_PHRASES` in `_stop_if_no_prompt`.
   - On `gpg: problem with the agent: Timeout` or `ERR ... Timeout <Pinentry>`, `_stop_if_no_prompt` alerts the operator and raises `GpgAgentTimeout` naming the timeout, showing gpg's message verbatim, advising `"Run this step again."`, and never claiming `"nothing was asked of you"` or mentioning `pinentry-program`.

2. **Issue and date filters + scope reporting in `compare_profiles.py` (issue `#4220`)**
   - `tools/compare_profiles.py`: Added repeatable `--issue N` and `--since DATE` (`YYYY-MM-DD`, `YYYY-MM-DDTHH:MM:SSZ`, or `YYYY-MM-DDTHH:MM:SS`) CLI flags, `_parse_since`, `_call_issue`, timestamp tracking on `ProfileStats`, and `format_scope`.
   - `collect(repo, issues=..., since=...)` filters both `run-records.jsonl` runs and `calls.jsonl` rows by matching issue and timestamp/run-tag cutoff.
   - `main()` writes and prints the counted issues and observed date range in the report header.

3. **Framework-owned scenario denominator for Playwright coverage (issue `#4267`)**
   - `assemblyzero/workflows/testing/framework_ownership.py`: Added `scenarios_for_framework(scenarios, run, frameworks, root)` assigning each scenario via `owner_of` when a test file path is present, else explicit `framework`, else separating `e2e` scenarios from line-measuring frameworks when a run mixes scenario-coverage (Playwright) and line-coverage frameworks.
   - `assemblyzero/workflows/implementation_spec/typescript_bodies.py` and `assemblyzero/workflows/testing/nodes/load_lld.py`: Preserved Section 10 TypeScript fence file paths (`test_file`) and tagged Python Section 10 scenarios (`framework: "pytest"`).
   - `assemblyzero/workflows/testing/nodes/verify_phases.py`: `_leg_state` and `_verify_green_non_pytest` now compute Playwright's scenario coverage strictly over Playwright's own scenarios under `_owned_scenarios_for_leg`.

4. **Parse implementation spec files table and raise loudly when absent (issue `#4270`)**
   - `assemblyzero/utils/lld_path_enforcer.py`: Added `FilesTableNotFoundError(ValueError)` and `_find_files_section` matching both LLD Section 2.1 (`## 2.1` / `### 2.1`) and Implementation Spec Section 2 (`## 2. Files to Implement` / `### 2. Files to Implement`) outside fenced code blocks.
   - Updated `parse_files_changed_table` to detect column indices from header rows so both 3-column LLD tables (`| File | Change Type | Description |`) and 4-column Spec tables (`| Order | File | Change Type | Description |`) parse accurately.
   - `extract_paths_from_lld` raises `FilesTableNotFoundError` naming the headings it looked for when neither section exists.
   - `assemblyzero/speedrun/answer_key.py`: `audit_feature` catches `FilesTableNotFoundError`, logs error, alerts the operator, and records `impl.path_enforcement` as `NOT RUN`.
   - Updated legacy test fixtures in `tests/unit/test_lld_path_enforcer.py`, `tests/unit/test_lld_path_enforcer_loud_failure.py`, `tests/unit/test_edit_script_reaches_the_mid_arc_fix.py`, `tests/unit/test_implement_code_timeout.py`, `tests/unit/test_n4_large_file_edit_script.py`, and `tests/unit/test_testing_workflow.py`; added regression tests in `tests/unit/test_tooling_and_testing_batch4_4188_4270.py`.
