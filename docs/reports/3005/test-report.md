# Test report: batch D24 (issues 3005, 3010)

## New tests

Twenty-two test cases in two files under `tests/unit/`. They call the real `detect_test_types` against the shipped `types.yaml`, and read the real `state.py` and the real default profile. Nothing is mocked.

| File | Cases | Covers |
|---|---|---|
| `test_testing_workflow.py`, `TestTestTypeDetection` | 19 | Issue 3005 R1: the plan "## Test Suite / The format of the report is checked. The client is a helper." returns exactly `["unit"]`; five single cases ("## Test Suite", "The format is fixed.", "The client is fixed.", "The note was authored.", "The change was rapid.") each return `["unit"]`, without browser, browser, terminal, security and integration. Issue 3005 R2: "web ui", "button", "forms", "cli", "apis", "tokens", "accesses", "user flow", "command line", "end-to-end", "react-native", and `input()` followed by a comma and at the end of the text, each still detect their type. |
| `test_testing_state_schema_3010.py` (new) | 3 | Issue 3010 R1: `ast` finds one `max_iterations` annotation in `TestingWorkflowState`. R2: `TestingWorkflowState.__doc__` is not empty, its `max_iterations` entry names `DEFAULT_MAX_ITERATIONS`, "default 10" is not in it, and any number it states (other than an issue reference or a node name such as N5) equals `DEFAULT_MAX_ITERATIONS`, or `GREEN_ITERATION_CEILING` where written as `GREEN_ITERATION_CEILING = n`. R3: the `config_reviewer: str` line does not hold `claude:opus` and does hold the default profile's `impl.test_plan.review` spec, read from the seat table. |

## Against the code on main

Run before any code change, in the worktree on origin/main `76678137`. Log `data/scratch-2026-12-04-d24/red-run.log` in the primary checkout: 9 failed, 19 passed.

- The six R1 cases of issue 3005 failed with the defect: the plan returned `['browser', 'terminal', 'unit']`, and the single cases returned browser, browser, terminal, security and integration beside unit.
- R1 of issue 3010 failed: `max_iterations is declared 2 times in TestingWorkflowState, at lines [200, 223]`.
- R2 of issue 3010 failed first as "no 'max_iterations' entry in the TestingWorkflowState docstring": `__doc__` was `None`, because `__test__ = False` stood above the docstring. The test was given an explicit first assertion naming that cause and rerun on the untouched code, log `data/scratch-2026-12-04-d24/red-run-3010-r2.log`: 3 failed, the R2 failure now reading "TestingWorkflowState.__doc__ is empty: a statement above the class's string literal keeps it from being the docstring".
- R3 of issue 3010 failed: the line held `(e.g., "claude:opus")`.

The 13 R2 cases of issue 3005 passed on main, as expected: substring matching finds every whole word. They are there so the whole-word rule cannot lose a real mention, including the plural `es` ending ("accesses") and a pattern ending in `)`. The other 6 passes were the existing `TestTestTypeDetection` tests.

## After the change

`test_testing_workflow.py`, `test_testing_state_schema_3010.py`, `test_knowledge_patterns_loud_failure.py` (including `test_detection_reads_it`, "argparse" still detects `terminal`) and `test_impl_invoke_payload_is_declared.py` (reads `TestingWorkflowState.__annotations__`): 326 passed, 0 failed. Log `data/scratch-2026-12-04-d24/green-run.log`. The existing `TestTestTypeDetection` tests and `TestPatternsMoreGaps` are unchanged and pass.

The three audit tests (`test_fail_open_audit.py`, `test_gate_registry.py`, `test_audit_gate_hygiene_4248.py`): 108 passed. Log `data/scratch-2026-12-04-d24/audit-tests.log`. `tests/fixtures/fail_open_baseline.json` is unchanged.

## Full unit suite

`PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q`, started after the last code edit, exit code 0: 17219 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed, in 574.54 s. Log `data/scratch-2026-12-04-d24/full-suite.log`.

## Ruff

`ruff check` on each touched file, against the same file on origin/main read through `--stdin-filename`: `patterns.py` 3 findings on both sides, the same ones (two C414 and one PLR1730, in lines this batch did not touch); `test_testing_workflow.py` 92 on both sides (88 I001, 3 RUF015, 1 RUF059), none in the added tests; `state.py` 1 finding on main (PIE794, `max_iterations` defined twice) and none after; the new `test_testing_state_schema_3010.py` none. The change adds no finding and removes one.
