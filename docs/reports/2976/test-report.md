# Test report: batch D26 (issues 2976, 2978, 2981, 2984)

All new tests use real files and, for finalize, real git in pytest's `tmp_path`. The drafter, reviewer and analysis provider are stubs returning real `LLMCallResult` values with explicit token counts, as the existing tests for these nodes do. Run logs are in the batch's scratch folder, `data/scratch-2026-12-04-d26/`, in the primary checkout.

## New tests: `tests/unit/test_requirements_nodes_accounting_2976.py`

| Issue | Test | Before the fix | After |
|---|---|---|---|
| 2976 R2 | `test_true_with_a_conflict_that_reproduces_is_said` | failed: `assert 0 == 1` (no disagreement line) | pass |
| 2976 R2 | `test_true_with_a_conflict_that_does_not_reproduce_is_said` | failed: `assert 0 == 1`; the run ended "internally consistent" with nothing said | pass |
| 2976 R2 | `test_a_clean_answer_says_no_disagreement` | pass (control) | pass |
| 2976 R2 | `test_false_with_a_conflict_says_no_disagreement` | pass (control) | pass |
| 2978 | `test_a_stale_docs_lld_status_file_is_not_in_created_files` (real repo, bare origin, base branch carrying `docs/lld/lld-status.json`) | failed: the worktree's `docs/lld/lld-status.json` was in `created_files` | pass |
| 2978 | `test_finalize_names_no_lld_status_path_segment` (`ast`, exact constant match) | failed: `[785]` | pass |
| 2981 | `test_a_failed_last_candidate_does_not_replace_the_total` | failed: `{'input': 7, 'output': 0}` (the failed candidate's own counts) | pass |
| 2981 | `test_three_successful_candidates_are_summed` | failed: `{'input': 1200, 'output': 400}` (the last candidate only) | pass |
| 2981 | `test_kept_an_early_clear_counts_only_the_call_made` | pass (guards the early exit) | pass |
| 2984 | `test_one_json_answer_is_counted` | failed: `{'input': 0, 'output': 0}` | pass |
| 2984 | `test_an_unreadable_answer_and_its_re_ask_are_summed` | failed: `{'input': 0, 'output': 0}` | pass |
| 2984 | `test_a_template_answer_counts_its_one_call` | failed: `{'input': 0, 'output': 0}` | pass |
| 2984 | `test_kept_the_helper_still_returns_the_feedback_mapping` | failed: `TypeError` (no `usage` keyword) | pass |
| 2984 | `test_kept_a_rejected_pair_still_counts_both_calls` | failed: `TypeError` (no `usage` keyword) | pass |

Before the fix: 11 failed, 3 passed (`red-before-fix.txt`). Issue 2976 requirement 1 is already met on origin/main and is guarded by the existing `test_t1_a_conflict_quoted_in_full_beats_a_model_saying_true`; no new test for it.

## Audit tests, with the new file

`tests/unit/test_fail_open_audit.py`, `tests/unit/test_gate_registry.py`, `tests/unit/test_audit_gate_hygiene_4248.py` and the new file: 122 passed (`green-new-and-audits.txt`). The fail-open baseline is unchanged.

## Existing tests, unchanged

`test_requirements_gate_unreadable_findings.py`, `test_analyze_requirements_loud_failure.py`, `test_finalize_loud_failure.py`, `test_lld_writes_only_worktree.py`, `test_generate_draft_loud_failure.py`, `test_best_of_n.py`, `test_best_of_n_loud_failure.py`, `test_review_convergence.py`, `test_review_structured_output.py`, `test_review_loud_failure.py`, `test_lld_review_reads_template.py`, `test_schema_reaches_the_transport.py`, `test_cost_tracker.py`, and the tests that name `docs/lld/lld-status.json` (`test_issue_162.py`, `test_cleanup_stage.py`, `test_requirements_audit.py`, `test_lld_tracking.py`, `test_path_constants_absolute.py`): 403 passed (`green-existing.txt`).

## Lint

`ruff check` on the four touched source files gives the same finding count per file on the branch as on origin/main (`analyze_requirements.py` 1, `finalize.py` 17, `generate_draft.py` 5, `review.py` 1), all pre-existing; the new test file has none.

## Full unit suite

First run (`full-suite.txt`): 1 failed, 17252 passed, 66 skipped, 7 deselected, 6 xfailed. The failure was `tests/unit/test_requirements_nodes.py::TestReviewNodeCoverage::test_reviewer_failure_halts_with_the_providers_cause`: its reviewer result is a bare `Mock` with `success=False`, and the token count was taken before the success check, so the Mock's fabricated `input_tokens` attribute was summed (`TypeError`). The count moved after `_require_success`, as the work order specified; that test passes unchanged, and it with the review tests, the new file and the audit tests gave 327 passed (`green-after-review-move.txt`).

Second run, after that last code edit, `PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q -p no:cacheprovider` (`full-suite-2.txt`): 17253 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed, in 538.35s. Exit code 0.
