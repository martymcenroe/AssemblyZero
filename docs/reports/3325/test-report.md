# Test Report — Issues 3325, 3335, 3336, 3348, 3358, 3360

## Verification Commands and Results

1. **Probe: exit codes checked, nothing else changed**
   - Command:
     `poetry run pytest tests/unit/test_issue_161.py tests/unit/test_answer_key.py tests/unit/test_arc_doc_sync.py tests/unit/test_roll_blocker_preflight.py tests/unit/test_validate_mechanical.py -q`
   - Result: `1 failed, 137 passed`. The failure was `test_arc_doc_sync.py::test_a_claude_md_fix_reaches_the_arc`, and its message now carried git's own reason: `git -C .../work show origin/hardening-run-9:CLAUDE.md exited 128: fatal: path 'CLAUDE.md' exists on disk, but not in 'origin/hardening-run-9'`. The test's precondition had been passing on the empty stdout of that failed `git show`.

2. **The five touched files after the change**
   - Command: the same file list, `-q`.
   - Result: `138 passed, 1 warning`.

3. **Linter**
   - Command:
     `poetry run ruff check` on the same five files.
   - Result: 10 findings, every one present on `origin/main` at `f1ebef2e`, where the same five files report 19. The change adds none.

4. **Full unit suite**
   - Command:
     `PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q`
   - Result: `16630 passed, 66 skipped, 7 deselected, 6 xfailed, 37 warnings in 624.42s (0:10:24)`, exit 0. The count is one below the previous batch's 16631 because `test_issue_161.py::test_070` was removed.

No file under `assemblyzero/` changed, so the fail-open and gate-registry audits the order requires for production changes do not apply; they ran as part of the full unit suite.
