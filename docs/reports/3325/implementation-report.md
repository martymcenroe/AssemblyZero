# Implementation Report — Issues 3325, 3335, 3336, 3348, 3358, 3360

## Summary

Eight Check 10 test-integrity issues were checked against `origin/main` at `f1ebef2e`. Six were still present and are fixed here, in five unit-test files. Two had already gone from `main` and are not part of this change:

- **Issue 3326** (`test_missing_env_file` in `tests/unit/test_llm_provider.py`): the test was deleted, with the `.env` loader it exercised, by commit `4722b1cc` (PR 4447, which removed the paid Anthropic API path).
- **Issue 3334** (`test_deploy_returns_2_when_put_fails` in `tests/unit/test_fleet_readiness.py`): the test was deleted, with `tools/deploy_auto_reviewer_workflow.py`, by commit `dbf64ebd` (PR 4722, which retired the Auto Review caller).

## What a fix uncovered

- **`test_arc_doc_sync.py::test_a_claude_md_fix_reaches_the_arc` had a vacuous precondition.** It asserted `"planned" not in arc_claude_md(repo)`, which reads `CLAUDE.md` from the arc with `git show`. The arc has no `CLAUDE.md` before the sync, so `git show` failed (`fatal: path 'CLAUDE.md' exists on disk, but not in 'origin/hardening-run-9'`), its empty stdout was returned, and the precondition passed on nothing. Once the helper checked git's exit code, this was the one test that failed. The precondition now lists the arc's tree and asserts `CLAUDE.md` is not in it.
- **`test_issue_161.py::test_060` never decoded a malformed byte.** Its docstring says "Handle malformed UTF-8 gracefully | Invalid byte sequence", but the child process printed plain ASCII.

## Changes

1. **Tautological test removed (issue 3325)**
   - `tests/unit/test_issue_161.py`: removed `test_070`, which asserted `test_client is not None or test_client is None` and `True`, and its `test_client` fixture, which yielded `None` and had no other user. A comment in its place says why and points to `tests/unit/test_lld_mock_is_offline.py`, which runs `tools/run_requirements_workflow.py --mock` for real.

2. **Subprocess failures now carry stderr (issues 3335, 3336, 3348, 3358)**
   - `tests/unit/test_answer_key.py` (issue 3335): `_git` no longer uses `check=True`, whose `CalledProcessError` names only the exit status. It asserts the exit code is 0, with git's stderr in the message.
   - `tests/unit/test_arc_doc_sync.py` (issue 3336): a new `_run_git` runs every git call in the file: the `git` helper, the `origin` and `repo` fixtures, `_commit_dated` and `move_arc_on_origin`. These captured output and never read the exit code. A failure now fails the test with the command, exit code and stderr; no caller in the file expects git to fail. The precondition described above was corrected.
   - `tests/unit/test_issue_161.py` (issue 3348): `test_060`'s exit-code assertion includes the child's stderr. The child now writes the byte `0xff`, which is never valid UTF-8, and the test asserts `errors="replace"` turned it into U+FFFD, so the test checks what its docstring names.
   - `tests/unit/test_roll_blocker_preflight.py` (issue 3358): the `target_repo` fixture ran each git step with `check=False` and captured output. Each step now asserts its exit code, with git's stderr in the message.

3. **Swallowed `ImportError` removed (issue 3360)**
   - `tests/unit/test_validate_mechanical.py`: the import of `assemblyzero.workflows.requirements.nodes.validate_mechanical` was wrapped in `try/except ImportError: pass` for test-first work before the module existed. All 13 imported names exist now, so the import is plain and a broken import inside the module fails collection with the real error instead of a `NameError` in every test. The import block was sorted, and the module docstring's "should initially fail (RED)" line replaced with the reason for the change.

4. **Lint**
   - Each new `subprocess.run` call passes `check=False` explicitly (ruff `PLW1510`). `ruff check` on the five files reports 10 findings, all present on `origin/main` before this change, where the same files report 19; the change adds none.

No production code under `assemblyzero/` changed.
