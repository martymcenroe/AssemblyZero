# Test report: batch D49 (issues 3163, 3164, 3165)

Every new test drives the real functions of `tools/fix_branch_protections.py`
against fakes installed by one autouse fixture: a fake `gh` executable (a real
child process the tool starts through `subprocess.run`) on a `PATH` that holds
only the fake's folder, a local `ThreadingHTTPServer` on `127.0.0.1` in place
of `GH_API` that records each PUT, a fake `classic_pat_session` yielding a
dummy token, a recorder in place of `write_report`, `HOME` pointed at an empty
folder, and the two repo lists set to invented names. The read-back fixture is
written by hand in the shape of GitHub's documented protection response, not
built from the tool's payload. No test reaches live GitHub, the network, a
real repository, the real home folder or any credential. The tool itself was
never run. Logs are in the batch's scratch folder
(`data/scratch-2026-12-04-d49/` in the primary checkout).

Full unit suite: 17756 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed, in 14m 54s (`full-suite.txt`), run by the lander in this worktree after rebasing the branch onto origin/main 3af69954.

## New test file

`tests/unit/test_fix_branch_protections_3163_3164_3165.py`

| Section | Tests | Before its fix (failed / passed) | After (passed) |
|---------|------:|----------------------------------|---------------:|
| harness | 1 | 0 / 1 (`tests-before-3164.txt`) | 1 |
| 3164 | 4 | 3 / 1 (`tests-before-3164.txt`; the passing one pins the failed lookup that aborts the run) | 4 |
| 3163 | 4 | 3 / 1 (`tests-before-3163.txt`; the passing one pins standard 0016's count of 1) | 4 |
| 3165 | 13 | 11 / 2 (`tests-before-3165.txt`; the passing two are the order's pinned cases, the read-back as written and `enforce_admins` off) | 13 |
| total | 22 | | 22 |

## Existing tests run with them

| File | Tests | After (passed) | Change |
|------|------:|---------------:|--------|
| `tests/unit/test_branch_protection_strict_3222.py` | 8 | 8 | setup of line 164 only |
| `tests/unit/test_utility_tools_loud_failure_4085.py` | 38 | 38 | setup of lines 585, 602 and the with-blocks of sites 4 and 6 only |

## After each step

| Step | Log | Result |
|------|-----|--------|
| 1, issue 3164 | `tests-after-3164.txt` | 51 passed |
| 2, issue 3163 | `tests-after-3163.txt` | 55 passed |
| 3, issue 3165 | `tests-after-3165.txt` | 68 passed (the 22 new and the 46 existing) |

## Audit tests and ruff

- `tests/unit/test_fail_open_audit.py`, `tests/unit/test_gate_registry.py`,
  `tests/unit/test_audit_gate_hygiene_4248.py`: 108 passed (`audit-tests.txt`).
  No baseline changed.
- `ruff check` on `tools/fix_branch_protections.py`, the new test file and the
  two edited test files: 0 findings (`ruff-after.txt`); origin/main's copies
  of the three existing files: 0 findings (`ruff-base.txt`).

## Not tested

GitHub's live response to the protection read: the read-back fixture follows
GitHub's documented shape for a personal repository and was not compared
with a live response, which needs the classic PAT.
