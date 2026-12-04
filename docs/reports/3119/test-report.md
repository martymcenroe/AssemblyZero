# Test report: batch D18 (issues 3119, 4935, 4939, 4942)

## New tests: 11

| File | Tests | Issue |
|------|-------|-------|
| `tests/unit/test_readiness_closing_line_3119.py` | 4 | #3119 |
| `tests/unit/test_janitor/test_create_pr_commits_4935.py` | 3 | #4935 |
| `tests/unit/test_governance_canonical_strict_4939.py` | 2 | #4939 |
| `tests/unit/test_janitor/test_branch_name_utc_4942.py` | 2 | #4942 |

Changed: `tests/unit/test_branch_protection_strict_3222.py` loses `LITERAL_ALLOWED`, so `test_no_tool_writes_a_literal_strict_value` now scans `tools/test_governance_system.py` as well (#4939, requirement 1).

How the tests run, with nothing reaching GitHub:

- #3119: `main()` lists repositories through a stand-in `gh` on PATH, run as a real child process. The REST calls go to a real HTTP server on 127.0.0.1 that the module's `GH_API` points at; it answers branch protection per repository with a strict body, a 404 or a 5xx. The classic PAT session, which would decrypt a real token with gpg, is replaced by a placeholder token. The tests cover a mixed run (exit 2, closing line and alert cause with all three counts), an UNKNOWN-only failure (exit 2, the issue's exit-code requirement), a clean run (exit 0, closing line with counts) and the TSV verdicts.
- #4935 and #4942: `main(["--scope", "links", "--reporter", "local", "--apply", "--create-pr"])` runs inside a real git repository in tmp_path whose `origin` is a bare repository in tmp_path, with a stand-in `gh` that answers `pr create`. The tests read the pushed branch in the bare repository (one commit ahead of `main`, changing only `README.md`, with the fixed text), `git status --porcelain`, and the branch name's timestamp with `TZ` set fourteen hours ahead of UTC. A third #4935 test calls `n1_fixer` with nothing to fix and finds no branch pushed and no `gh` call. The #4942 lint test reads `graph.py`'s syntax tree for `datetime.now()` calls without a zone. ruff is not a project dependency, so CI has no ruff to run.
- #4939: the tests load `tools/test_governance_system.py` afresh. With a stand-in `_branch_protection` module holding a marker object, `CANONICAL["strict"]` is that marker. As shipped, it is the shared constant and `False`. The audit itself is never run.

## Against the code on origin/main

The new tests were run in the worktree before any code change (logs `old-code-new-tests.txt` and `old-code-new-tests-2.txt` in the batch scratch folder). 9 of the 11 new tests failed, and so did the changed 3222 test:

- #3119: 3 of 4 failed. The last line was the UNKNOWN list or the bare sentence, and the alert cause had no READY count. The TSV test passed, as a control.
- #4935: 3 of 3 failed. The pushed branch was 0 commits ahead, `README.md` was left modified, and `gh pr create` was called with nothing changed.
- #4939: 1 of 2 failed. The literal `False` is not the marker. Requirement 2 passed, as a guard on A07's expected value.
- #4942: 2 of 2 failed. The timestamp was fourteen hours ahead of UTC, and `graph.py:119` called `datetime.now()` with no zone.
- `test_no_tool_writes_a_literal_strict_value` failed on `tools/test_governance_system.py:68 strict=False`.

On the first run, both #4939 tests failed for a harness reason: the loaded module was not in `sys.modules`, and its dataclasses need it there. Once the helper registered the module, they were run again against the old code, with the result above. After the old-code runs, two lines changed for ruff: one naive `datetime.now()` setup assertion in the #4942 test became its aware form, and a `noqa` comment was dropped from the #3119 test. Neither change touches what the tests assert about the code.

## Targeted runs on the new code

The new and changed files, `tests/unit/test_janitor/`, `test_janitor_loud_failure_4583.py`, `test_janitor_workflow.py`, `test_remaining_audits_loud_failure_4650.py`, `test_fleet_readiness.py`, and the three audit tests (`test_fail_open_audit.py`, `test_gate_registry.py`, `test_audit_gate_hygiene_4248.py`) gave 373 passed and 0 failed (log `targeted-new-code.txt`).

`ruff check` on the nine touched Python files gives no findings. On origin/main, the same production files had one, the DTZ005 that #4942 fixes.

## Full unit suite

`PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q` in the worktree, run after the last code edit (log `full-suite.txt` in the batch scratch folder): 17066 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed, in 590.97s. Exit code 0.
