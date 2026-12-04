# Test Report — Issues 3310, 3313, 3300, 3298, 3296, 3295, 3294, 3291, 3292

## Verification Commands and Results

1. **Targeted unit tests, fail-open audit, gate registry, and gate hygiene:**
   - Command:
     `poetry run pytest tests/unit/test_adversarial_dependabot_integrity_batch6_3310.py tests/unit/test_adversarial_gemini.py tests/unit/test_adversarial_node.py tests/unit/test_adversarial_review_halts.py tests/unit/test_adversarial_validator.py tests/unit/tools/test_dependabot_review.py tests/unit/test_dependabot_review.py tests/unit/tools/test_mine_quality_patterns.py tests/unit/tools/test_verify_encrypted_secret.py tests/unit/test_universal_claude_md_checkers.py tests/unit/test_orchestrator_graph.py tests/unit/test_fail_open_audit.py tests/unit/test_gate_registry.py tests/unit/test_audit_gate_hygiene_4248.py -q`
   - Result: `565 passed, 1 warning in 14.57s`

2. **Dependabot network guard and outcomes re-verification:**
   - Command:
     `poetry run pytest tests/unit/test_dependabot_network_guard.py tests/unit/test_dependabot_outcomes.py tests/unit/tools/test_dependabot_review.py tests/unit/test_adversarial_dependabot_integrity_batch6_3310.py -q`
   - Result: `209 passed, 1 warning in 3.45s`

3. **Integration tests for issues 3291 and 3292 (`tests/integration/test_issue_78.py`):**
   - Command:
     `poetry run pytest -m integration tests/integration/test_issue_78.py -v`
   - Result: `test_060 PASSED` and `test_110 PASSED` (no longer skipping).

4. **Linter (`ruff check`):**
   - Command:
     `poetry run ruff check tests/unit/test_adversarial_dependabot_integrity_batch6_3310.py tests/unit/test_dependabot_outcomes.py tests/unit/test_universal_claude_md_checkers.py tests/test_universal_claude_md.py assemblyzero/workflows/testing/nodes/adversarial_validator.py`
   - Result: `All checks passed!`

5. **Full uncontended unit suite:**
   - Command:
     `PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q`
   - Result: `16631 passed, 66 skipped, 7 deselected, 6 xfailed, 37 warnings in 567.49s (0:09:27)`
