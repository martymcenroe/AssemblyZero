# Test report: #5090, a pytest child without the alert isolation cannot reach the real alerts log

New tests: `tests/unit/test_alert_isolation_child_env_5090.py`. Each runs a child pytest in a suite under `tmp_path`, whose conftest loads this repository's `pytest_sessionstart` and `pytest_sessionfinish`. No child imports the real alert module, and no child's home is the real one.

| Test | Requirement | Unchanged code | After |
|---|---|---|---|
| `test_a_python_child_whose_env_has_no_home_fails_the_test_that_starts_it` | 1 | fails: the child pytest passed (`assert 0 == 1`) | passes: the child pytest fails, naming the test, `HOME is missing` and #5090 |
| `test_a_python_child_with_a_temp_home_or_the_inherited_env_passes` | 2 | passes | passes: `2 passed` in the child |
| `test_a_nested_pytest_under_the_marker_without_the_isolation_installs_it_again` | 4 | fails: in the child, `Path.home()` was the recorded stand-in home | passes: the child installs the isolation again |
| `test_a_failed_patch_in_a_grandchild_fails_the_child_session` | 5 | fails: the child pytest passed and said nothing | passes: the grandchild exits 0, the child pytest fails naming `grandchild_5090.py`, `AttributeError` and #4948 |

Requirement 3 is the autouse fixture of that file: it takes the real alerts log's line count, byte size and SHA-256 before and after each test, and starts nothing when this process runs on the real home.

## Runs (Ubuntu, worktree `AssemblyZero-5090`, 2026-12-18 CST)

- Unchanged code, `data/tests-before-fix-5090.txt`: 3 failed, 1 passed.
- After, `data/tests-after-fix-5090.txt`: the new file with `test_pytest_alert_isolation_4948.py`, `test_batch_deploy_hooks_refuses_and_dry_run_3137.py` (unchanged), `test_home_state_guard.py`, `test_speedrun_and_isolation_4286.py` and `test_drive_root_guard.py`: 57 passed.
- Every test file that starts a Python child with an explicit `env` (33 files, `data/env-child-files-5090.txt`), `data/tests-env-children-5090.txt`: 543 passed, 1 skipped, 16 deselected. The guard refused none.
- Full suite, `poetry run pytest -p no:cacheprovider`, 01:16 to 01:30 CST, `data/full-suite-5090.txt`: exit 0, 18525 passed, 66 skipped, 107 deselected, 6 xfailed, 39 warnings in 778.86s. The log holds no `#5090` refusal, no alert-channel failure and no home-state guard failure.
- Ruff on each changed file: no findings, the same as origin/main's copies.

## The real alerts log

| `/home/mcwiz/.assemblyzero/alerts.jsonl` (Ubuntu) | Lines | Bytes | SHA-256 |
|---|---|---|---|
| 01:14 CST, before the targeted runs | 8743 | 3993552 | `acd9744d9ad3a3b3a0c01c4471f1156e80a401a5223c1fac244d0f791a00a9ea` |
| 01:16 CST, before the full suite | 8743 | 3993552 | `acd9744d9ad3a3b3a0c01c4471f1156e80a401a5223c1fac244d0f791a00a9ea` |
| 01:30 CST, after the full suite | 8743 | 3993552 | `acd9744d9ad3a3b3a0c01c4471f1156e80a401a5223c1fac244d0f791a00a9ea` |

Its modification time stayed 2026-12-17 19:50:16 CST, before the first run of this work, so the run of the new tests on the unchanged code did not write it either.
