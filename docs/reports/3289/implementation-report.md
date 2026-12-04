# Implementation Report — Issues 3289, 3290, 3293, 3315

Batch C of the 2026-12-04 queue: core testing, scaffolder and prompt integrity. Each issue was checked against origin/main at `c509f064` before any edit.

## 3289: the smoke-test gate's vacuous pass on zero entry points

**State on main.** The production half is already fixed. #4615 (PR #4867, commit `b572eb03`) changed `assemblyzero/nodes/smoke_test_node.py` so that a missing `tools/` raises `FileNotFoundError` and zero discovered entry points return `smoke_test_passed: False` with an `error_message` and an operator alert. That PR also updated the unit-tier copy of the no-entry-points test in `tests/unit/test_smoke_test_node.py`.

**What was still live.** The integration-tier copy, `tests/integration/test_smoke_test_integration.py::test_integration_smoke_test_no_entry_points`, still asserted `smoke_test_passed is True` with an empty result list. On main it fails (`1 failed`), so the pinned vacuous pass the issue describes survived as a red integration test.

**Change.** That test is replaced by two:

- `test_integration_smoke_test_no_tools_dir_halts`: a project root with no `tools/` returns `smoke_test_passed` False, an `error_message` naming the missing directory, no results, and one operator alert.
- `test_integration_smoke_test_no_entry_points_halts`: a `tools/` holding one script that does not match `run_*.py`, the shape the issue measured on the speedrun target, returns `smoke_test_passed` False, an `error_message` naming the project root, no results, and one operator alert.

No production code changed for this issue.

**Deferred.** Widening discovery to entry points declared in `pyproject.toml`, which the issue calls "a separate decision", is tracked in #4899.

## 3290: the scaffolder's no-op `mock_external_service`

**Change in `assemblyzero/workflows/testing/nodes/scaffold_tests.py`.** The emitted fixture no longer yields `None`. It raises `NotImplementedError` with a message held in a new module constant, `MOCK_STUB_MESSAGE`, and its docstring says it is a scaffold stub. A scaffolded test that requests it now errors at setup with that message until someone writes the mock or drops the fixture from the signature. The RED-phase check in `verify_phases.py` counts failed and errored tests together, so the scaffold's RED phase is unaffected.

**Live copies.** The three test files that carried the old stub were changed:

- `tests/unit/test_check_type_renames.py`: the stub is removed and dropped from `test_060` and `test_110`. Both tests already patch `subprocess.run`, which is the isolation they rely on.
- `tests/integration/test_issue_78.py` and `tests/integration/test_issue_106.py`: each defined the stub and no test requested it; the unused definitions are removed.

**Test.** `test_generate_test_file_content_with_mock` in `tests/unit/test_testing_workflow.py` no longer checks that the name appears. It writes the generated file to a temporary directory, runs a real pytest on it, and asserts `1 error`, `NotImplementedError` and the stub's message in the output, and that the emitted fixture holds no `yield None`.

**Uncovered.** The same generator emits a `test_client` fixture with the same `yield None` shape for integration and e2e scenarios; tracked in #4900.

## 3293: the real-LLD parsing test sampled 2 of 57 files

**State on main.** The path was already anchored to the repository root (`Path(__file__).resolve().parents[2]`) and the file had moved to `tests/unit/test_lld_parsing_chain.py`. The two hardcoded parameters and the `pytest.skip` on a missing file were still there.

**Change.** `TestRealLLDParsing` now parametrizes over every `docs/lld/active/LLD-*.md`, sorted, with the file name as the test id and no skip. A new test, `test_active_lld_directory_is_not_empty`, fails if the directory holds no LLD, since an empty parameter list would otherwise run nothing.

**Measurement.** Of 57 active LLDs, 54 pass all three tests. Three fail all three, and in each case the document, not a parser, departs from the template:

- `LLD-190.md`: a 352-byte mock draft titled `# Mock Issue Title`, committed by `7ac8d9d5`.
- `LLD-825.md`: hand-written, with no Section 3 and no Section 10.
- `LLD-1688.md`: no Section 3, and its Section 10 holds prose lists rather than a scenario table.

These three are named in `NONCONFORMING_LLDS` and marked `xfail(strict=True)`, so each shows as xfailed, and one brought into shape turns the run red until its entry is removed. `test_nonconforming_llds_are_all_present` fails if an entry names a file no longer in the directory. Bringing the three into shape or out of the directory is tracked in #4897.

## 3315: the adversarial prompt tests pinned vocabulary

**Change in `assemblyzero/workflows/testing/adversarial_prompts.py`.** Three module constants now hold the rule and the cap: `NO_MOCK_RULES` (the two imperative no-mock bullets of the system prompt's CRITICAL CONSTRAINTS), `NO_MOCK_REMINDER` (the analysis prompt's no-mock reminder) and `MAX_ADVERSARIAL_TEST_CASES` (15). Both prompts are built from them. The prompt text is byte-identical to main: a one-off comparison loaded both module versions and compared the system prompt and the analysis prompt, with and without existing tests; all three were identical.

**Tests in `tests/unit/test_adversarial_prompts.py`.**

- `test_no_mock_rules_say_never` pins the wording of both rules, so a rewrite that permits mocks fails.
- `test_no_mock_enforcement` asserts each rule is its own bullet under `CRITICAL CONSTRAINTS:`, not merely that the words appear somewhere.
- `test_max_test_cases_stated_from_cap` (was `test_max_test_cases_mentioned`) finds the one line that states the limit, reads the number from it, and asserts it equals the cap and the cap is 15.
- `test_no_mock_reminder` loses its unreachable `or "NO mock" in prompt` branch and asserts the pinned reminder is a bullet under `IMPORTANT REMINDERS:`.
- `test_max_test_cases_reminder_states_cap` is new: the analysis prompt's limit bullet states the same cap.

## Audits and version

No new `except` block and no new `error_message` halt site was added under `assemblyzero/`, so `gate_registry.py` is unchanged; the three audit tests pass (see the test report). The package version stays at `0.1.0`: it has not moved since the initial configuration commit `fc4125b3`, and the one behaviour change, the scaffolded stub now raising, reaches users through the workflow tools run from this checkout, not through a released package.
