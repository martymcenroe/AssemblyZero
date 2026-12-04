# Test Report — Issues 3289, 3290, 3293, 3315

## Verification Commands and Results

1. **The stale integration test fails on main (3289)**
   - Command, on origin/main `c509f064`:
     `poetry run pytest "tests/integration/test_smoke_test_integration.py::test_integration_smoke_test_no_entry_points" -m integration -q`
   - Result: `1 failed`. It asserted `smoke_test_passed is True`; the node has returned False there since #4615.

2. **The widened real-LLD class before the known three were marked (3293)**
   - Command: `poetry run pytest tests/unit/test_lld_parsing_chain.py -q`
   - Result: `9 failed, 171 passed`. The nine are the three tests on each of `LLD-190.md`, `LLD-825.md` and `LLD-1688.md`; the other 54 LLDs pass all three.

3. **Targeted unit tests for every touched unit file, plus the smoke node's unit tests**
   - Command:
     `poetry run pytest tests/unit/test_lld_parsing_chain.py tests/unit/test_adversarial_prompts.py tests/unit/test_testing_workflow.py tests/unit/test_check_type_renames.py tests/unit/test_smoke_test_node.py tests/unit/test_nodes_metrics_utils_loud_failure_4610.py -q`
   - Result: `535 passed, 3 deselected, 9 xfailed, 1 warning`. The nine xfails are the strict marks on the three non-conforming LLDs.

4. **Touched integration files**
   - Command:
     `poetry run pytest tests/integration/test_smoke_test_integration.py tests/integration/test_issue_78.py tests/integration/test_issue_106.py -m integration -q`
   - Result: `5 failed, 34 passed`. Every smoke-test integration test passes, including the two new ones. The five failures are `test_issue_78.py::test_040`, `test_issue_78.py::test_get_repo_root_git_not_installed`, `test_issue_106.py::test_060`, `test_issue_106.py::test_070` and `test_issue_106.py::test_180_coordinator_credential_acquisition_failure`, each raising `RealAlertTransportReached`. The same two files on origin/main give the same five failures (`5 failed, 29 passed`); this batch only removed an unused fixture from each. Tracked in #4898.

5. **Prompt text unchanged (3315)**
   - A one-off script loaded `adversarial_prompts.py` from origin/main and from this branch and compared the built prompts.
   - Result: system prompt identical, analysis prompt identical, analysis prompt with no existing tests identical.

6. **Fail-open and gate-registry audits**
   - Command:
     `poetry run pytest tests/unit/test_fail_open_audit.py tests/unit/test_gate_registry.py tests/unit/test_audit_gate_hygiene_4248.py -q`
   - Result: `108 passed, 1 warning`.

7. **Linter**
   - Command: `poetry run ruff check` on the nine touched files, on this branch and on origin/main.
   - Result: 112 findings on each side, and the per-file, per-rule counts are identical. The change adds none.

8. **Full unit suite**
   - Command:
     `PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q`
   - Result: `16790 passed, 66 skipped, 7 deselected, 15 xfailed, 37 warnings in 683.10s (0:11:23)`, exit 0. The xfail count is nine above the previous batch's six: the strict marks on the three non-conforming LLDs.
