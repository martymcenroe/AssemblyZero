# Test Report: Loud Failure for Protection Audit & Governance Suite (4058, 4115)

## Verification Results

1. **Targeted regression & loud-failure check suite:**
   - Command: `poetry --directory /home/mcwiz/Projects/AssemblyZero-4058 run pytest tests/unit/test_protection_and_governance_loud_failure_4058.py tests/unit/test_loud_failure_check.py -q`
   - Result: `40 passed in 3.13s`
2. **Linter (Ruff):**
   - Command: `poetry --directory /home/mcwiz/Projects/AssemblyZero-4058 run ruff check tools/github_protection_audit.py tools/test_governance_system.py tests/unit/test_protection_and_governance_loud_failure_4058.py`
   - Result: `All checks passed!`
3. **Full unit test suite:**
   - Command: `poetry --directory /home/mcwiz/Projects/AssemblyZero-4058 run pytest tests/unit -q`
   - Result: `16123 passed, 67 skipped, 7 deselected, 7 xfailed, 0 failed in 553.71s`
4. **Loud-failure baseline:**
   - Unchanged at `84` (neither file held parser-visible baseline entries).
