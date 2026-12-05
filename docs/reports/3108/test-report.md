# Test report: batch D56 (#3108, #3110)

Logs are in `data/scratch-2026-12-04-d56/` of the primary checkout. Every test builds its own Projects folder, master file and Projects-level file under pytest's `tmp_path` and points `get_projects_roots` and `get_master_settings_path` at them; the real permission files are never read or written. The real `main()` runs in process with nothing else patched.

New file: `tests/unit/test_assemblyzero_permissions_apply_3108_3110.py`, 13 tests.

## Before the fix (untouched code), `test-3108-3110-before.txt`

11 failed, 2 passed. The failures, each for the reason the change addresses:
- #3108: (a) `--clean` with no flag removed the vend and wrote a backup; (b), (d) and the `--apply` runs exit 2 (`--apply` unknown); (c) `--merge-up` with no flag rewrote master and the Projects-level file; (g) `--repair` with no flag deleted the broken Projects-level file; (h) `--restore` with no flag copied the backup; (j) `--dry-run --apply` was refused as an unknown argument, not as a pair.
- #3110: (e) and (f2) exit 2 on `--apply`; (f) `merged_allow` was 3, not 1, and no `held_unclear` key; (f3) no `held_unclear` key.
- The two (i) cases (`--audit` or `--quick-check` with `--apply` exit 2 and write nothing) passed on the untouched code, as the order expected.

## After #3108, `test-3108-3110-after-3108.txt`

9 passed, 4 failed: the four #3110 tests (e, f, f2, f3).

## After #3110, `test-3108-3110-after.txt`

13 passed, 0 failed.

## Existing tests, `test-existing-after-3108.txt` and `test-existing-after.txt`

`tests/unit/test_az_tools_loud_failure_4643.py`, `tests/unit/test_projects_roots_conversion_4774.py` and `tests/unit/test_assemblyzero_generate.py`, unchanged: 94 passed after #3108 and 94 passed after #3110.

## Audits and ruff

`audits.txt`: `test_fail_open_audit.py`, `test_gate_registry.py`, `test_audit_gate_hygiene_4248.py`: 108 passed.

`ruff-after.txt`: `tools/assemblyzero-permissions.py` and the new test file: all checks passed. `ruff-origin.txt`: origin/main's copy of the tool: all checks passed. The change adds no finding.

## Full unit suite

`full-suite.txt`, run by the lander on the branch rebased onto origin/main `443ecb27`, rootdir `/home/mcwiz/Projects/AssemblyZero-3108`: 17874 passed, 66 skipped, 7 deselected, 6 xfailed, 39 warnings in 996.77s (0:16:36), exit code 0.
