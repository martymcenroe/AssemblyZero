# Test report: batch D23 (issues 2952, 2957, 2965, 2964)

## New tests

Eighteen tests in four files under `tests/unit/`. They use real files in pytest's `tmp_path` and real `git ls-files` in this checkout. `gh` and the summary model are faked where the triage helper calls them, so no test reaches GitHub or a model.

| File | Tests | Covers |
|---|---|---|
| `test_no_empty_modules_2952.py` (new) | 4 | no tracked `assemblyzero/*.py` other than an `__init__.py` is 0 bytes; `orchestrator/orchestrator.py` does not exist; no tracked file under `assemblyzero/`, `tools/` or `tests/` imports it, read with `ast`; that reader recognises the absolute, from-package, from-module and relative import forms in real files and ignores the name in a comment or string. |
| `test_orchestrator_stages.py`, `TestTriageBriefIsWrittenUnderTheTargetRepo2957` | 4 | with the module's temp redirect undone and `tempfile.mkstemp`, `NamedTemporaryFile` and `gettempdir` made to raise, the brief is written to `<target>/docs/lineage/2957/issue-brief.md` with no staging file left and nothing new in the system temp; a target whose `docs` is a regular file gives an error naming the canonical path and one alert; a rename that fails leaves the lineage folder empty and alerts once; `run_triage_stage` on that unwritable target returns `failed`, names the canonical path, alerts once, and records no artifact path in the system temp. |
| `test_lld_tracking.py`, `TestDetectGeminiReview` | 7 | False for the heading inside a backtick fence, inside a tilde fence (a backtick line in it does not close it), mid-line in prose, indented four spaces, and followed by more words; True for a real heading after a closed fence and for a real heading with CRLF line endings. T010 to T050 are unchanged. |
| `test_requirements_audit_loud_failure.py`, `TestApprovalCache` | 3 | after a save the cache folder holds only the cache, which parses; with `os.replace` made to raise, the `OSError` propagates and the live cache is byte-for-byte what it was, with no staging file; with the write made to stop halfway and raise, the `OSError` propagates and the live cache is unchanged, with no staging file. |

## Against the code on main

Run before any code change, log `data/scratch-2026-12-04-d23/red-run-untouched.txt` in the primary checkout: 12 failed, 17 passed. Each failure is the defect: the zero-byte file is listed and exists (2); the helper reached `tempfile.mkstemp` (3); the substring test returned True for the fenced, tilde-fenced, mid-line, indented and longer-heading cases (5); `save_lld_tracking` never called `os.replace` (`DID NOT RAISE`), and the half-written cache replaced the live one (2).

Six new tests passed on main, as expected. Three guard against the fix going too far: a real heading after a closed fence, a real heading with CRLF endings, and a clean save leaving no staging file. Two are true already: nothing imports the empty module, and the import reader works. The sixth pins the already-met half of 2957: `run_triage_stage` failed the stage and alerted when the brief could not be persisted. The remaining 11 passes were the existing `TestDetectGeminiReview` and `TestApprovalCache` tests.

## Existing tests changed to the new contract

The triage helper now writes the canonical brief itself and `run_triage_stage` no longer copies a temp file. Six existing tests set the old contract up, and each was changed in its set-up only. No assertion was removed or weakened.

- `test_orchestrator_stages.py::TestRunTriageStage::test_existing_issue_passes_without_authoring_workflow`: it mocked the helper to return a temp file elsewhere and relied on the stage to copy it. Now the real helper runs, with `gh` and the summary model faked. The same four assertions hold: passed, canonical file exists, `## Summary` in it, and it is the `artifact_path`.
- `test_orchestrator_stages.py::TestFetchIssueBriefWithSummary`, two tests: the target repo was `/fake/repo`, which the repo's fake-root guard (`tests/fake_root_guard.py`) refuses to write into. It is now `tmp_path`. The assertions are unchanged.
- `test_orchestrator_stages.py::TestTriageBriefStaysOutOfTheSystemTemp`: the assertion that the file name starts `orchestrator-issue-4709-` pinned the old temp naming. It is replaced by a stronger one: the path equals `tmp_path/docs/lineage/4709/issue-brief.md`. The docstring no longer says the test fails without the autouse redirect. The redirect fixture stays as a guard, with its docstring updated.
- `test_orchestrator_repo_targeting.py::test_triage_threads_target_repo`: the helper mock is now `wraps=` the real helper, so `mock_fetch.call_args` is still read, and `gh` and the summary model are faked. The assertions are unchanged.
- `test_orchestrator_loud_failure_4599.py::test_triage_persist_failure_fails_stage`: it made `shutil.copyfile` raise `OSError("read-only")`. The copy is gone, so `os.replace` raises it instead, with the real helper running and `gh` and the summary model faked. The assertions are unchanged: `failed`, `read-only` in the message, one alert.

## After the change

The new tests, the changed test files, `test_lld_cache_pruning.py`, `test_lld_cache_repo_isolation.py` and the three audit tests (`test_fail_open_audit.py`, `test_gate_registry.py`, `test_audit_gate_hygiene_4248.py`):

- Before the set-up changes: 6 failed, 175 passed (the six tests above; audit tests not in that run). Log `data/scratch-2026-12-04-d23/targeted-run-1.txt`.
- After them: 288 passed, 1 failed. The failure was `test_the_baseline_is_not_stale`, for the helper handler that now alerts, as described in the implementation report. Log `data/scratch-2026-12-04-d23/targeted-run-2.txt`.
- After `tools/audit_fail_open.py --write-baseline` removed that entry: 289 passed, 0 failed. Log `data/scratch-2026-12-04-d23/targeted-run-3.txt`.

## Ruff

`ruff check` on the two changed modules, the five changed test files and the new test file gives 8 findings, all in `audit.py`. The same file on origin/main gives the same 8 (I001, five UP017, PLW1510, DTZ005). The other seven files have none on either side. The change adds no finding.

## Full unit suite

`PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q`, log `data/scratch-2026-12-04-d23/full-suite.txt`: 17197 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed, in 565.65 s. It was started after the last code edit.
