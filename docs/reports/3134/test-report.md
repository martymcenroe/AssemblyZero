# Test report: batch D45 (issues 3134, 3136, 3137; serves 3135)

Every new test drives the tools' real functions against real files and real
`git` repositories in pytest's `tmp_path`. The only seams are the ones the
order allows: the module's `run` (the `gh` calls and `git pull` / `git push`
are answered without any remote; every other `git` call runs for real),
`PROJECTS_ROOT`, the security tool's `CLAUDE_HOME` (a fake home under
`tmp_path`), `sys.stdin` (an `io.StringIO`) and `_gate.GATE_REFUSAL_LOG` (a
`tmp_path` file). The 3137 script-entry test runs the tool as a real child
process with `PATH` holding only fake `git` and `gh` that leave a marker. No
test reads the real home, a real repository or the network. No batch tool was
run, not even as a dry run. Logs are in the batch's scratch folder
(`data/scratch-2026-12-04-d45/` in the primary checkout).

Full unit suite: 17715 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed (994.08s), on the branch rebased onto origin/main 199d6f34, rootdir the worktree (`full-suite.txt`)

## New test files

| File | Tests | Before the change (failed / passed) | After (passed) |
|------|------:|-------------------------------------|---------------:|
| `tests/unit/test_batch_hook_tools_stage_named_paths_3134.py` | 9 | 8 / 1 (`tests-before.txt`) | 9 |
| `tests/unit/test_batch_deploy_hooks_refuses_and_dry_run_3137.py` | 4 | 2 / 2 (`tests-before.txt`; the two passing pin the cloned-repo dry run and the absent `/c/Users` path) | 4 |
| `tests/unit/test_security_hooks_cleanup_verifies_global_3136.py` | 12 | 12 / 0 (`tests-before.txt`) | 12 |
| `tests/unit/test_batch_hook_tools_dry_run_default_3135.py` | 21 | 15 / 6 (`tests-before-3135-rerun.txt`; the six passing pin the `--dry-run` alias and the rejected `--apply`) | 21 |

The first log, `tests-before.txt`, holds 28 failed and 18 passed over all four
files; the 3135 file was corrected after it and rerun alone
(`tests-before-3135-rerun.txt`), which is its before figure above.

## Existing tests run with them

| File | Tests | After (passed) | Change |
|------|------:|---------------:|--------|
| `tests/unit/test_hooks_usage_loud_failure_4022.py` | 39 | 39 | setup of test 289 only (a fake Claude home) |
| `tests/unit/test_projects_roots_conversion_4774.py` | 19 | 19 | none |

## After each step

| Step | Log | Result |
|------|-----|--------|
| 1, issue 3134 | `tests-after-3134.txt` | 67 passed |
| 2, issue 3137 | `tests-after-3137.txt` | 71 passed |
| 3, issue 3136 | `tests-after-3136.txt` | 82 passed, 1 failed (the 3136 `--execute` case, which needs step 4) |
| 4, serves 3135 | `tests-after-3135.txt` | 104 passed |
| 5, ruff | `tests-after-all.txt` | 212 passed (the 104 above and the 108 audit tests) |

## Audit tests and ruff

- `tests/unit/test_fail_open_audit.py`, `tests/unit/test_gate_registry.py`,
  `tests/unit/test_audit_gate_hygiene_4248.py`: 108 passed
  (`audit-tests.txt`, and again in `tests-after-all.txt`). No baseline
  changed.
- `ruff check` on the three tools, the edited 4022 test and the four new
  test files: 0 findings (`ruff-after.txt`); origin/main's copies of the four
  existing files: 0 findings (`ruff-base.txt`).
