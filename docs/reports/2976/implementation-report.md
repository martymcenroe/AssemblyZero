# Implementation report: batch D26 (issues 2976, 2978, 2981, 2984)

Four small faults in four files under `assemblyzero/workflows/requirements/nodes/`. Built from origin/main `44189374`; none of the four files changed between the work order's tip (`76678137`) and that commit, so the order's line numbers held.

## Issue 2976: the N0c gate says when the answer contradicts itself

Requirement 1 (clean needs both the boolean and an empty conflict list) was already met before this batch: `analyze_requirements.py` line 914 on origin/main reads `if parsed.get("is_consistent") is True and not conflicts:`, under the comment naming issue 4484 (PR 4499). It is guarded by the existing `test_t1_a_conflict_quoted_in_full_beats_a_model_saying_true` in `tests/unit/test_requirements_gate_unreadable_findings.py`. No change and no new test for it.

Requirement 2 (say so when the two disagree): added one print, between the notes loop and the clean test, fired only when `parsed.get("is_consistent") is True` and the parsed conflict list is non-empty (before articulation filtering):

    [N0c] the analysis on {answered_by} answered is_consistent=true while reporting {n} conflict(s); the conflicts are checked below, not the boolean (#2976).

Why this wording and not the issue's "treating the conflicts as the verdict": since issue 3747 a conflict halts only when it reproduces on a confirming ask, so a conflict that does not reproduce lets the run go on as consistent. The conflicts are what the gate checks; they are not always the verdict. That non-reproducing path was the silent one: it ended "Requirements internally consistent: no reported conflict reproduced on a second ask" (line 1005 on origin/main, not about 985 as the order estimated) with nothing said of the first contradictory answer. No handler and no `error_message` were added.

## Issue 2978: finalize no longer adds `docs/lld/lld-status.json`

Deleted the comment and the three lines at `finalize.py` 784-787 that appended `<write_root>/docs/lld/lld-status.json` to `created_files` when such a file existed. Nothing replaces them: the approval cache lives in the repo's gitignored `data/assemblyzero/lld-status.json` (`requirements/audit.py`, `LLD_STATUS_RELATIVE` and `lld_status_path`, issue 1970), written by `update_lld_status` and deliberately not version-controlled. The LLD itself is still appended (line 778), and no other line in the file read the removed local `lld_status_path` (the one remaining mention is a comment naming the audit function).

The guard was not always a no-op, as the issue supposed: a target repo whose base branch still carries the pre-1151 `docs/lld/lld-status.json` puts a real file in the LLD worktree, and finalize appended it, so the commit could carry a stale cache. The new test builds exactly that case with real git and saw it appended before the fix.

## Issue 2981: best-of-N counts every candidate's tokens

`generate_draft.py` `_generate_best_of_n`: two running totals, added to right after each `drafter.invoke(...)` and before the success check, so a failed candidate is counted for whatever its call carried. `accumulate_node_tokens` now receives the totals; `last_result` had no other use and is gone. The early exit on a clearing candidate is unchanged, so a round that clears on its first candidate counts that one call. The token figure now covers the same calls `node_cost_usd` (a delta on the cumulative cost counter) covers.

## Issue 2984: the review node reports the reviewer's real tokens

Design (b): `_invoke_reviewer_with_feedback_schema` keeps its return type (the parsed feedback mapping) and takes a keyword-only `usage: dict[str, int] | None = None`, into which a new `_add_usage` adds each call's `input_tokens` and `output_tokens` once `_require_success` has passed. A failed call raises `ReviewerCallError` before its counts are added; `review()` then halts with `error_message` and reports no tokens, so counting it would reach nothing. (The first full-suite run had `_add_usage` before `_require_success`; `test_requirements_nodes.py::TestReviewNodeCoverage::test_reviewer_failure_halts_with_the_providers_cause` feeds a bare `Mock` with `success=False`, whose fabricated `input_tokens` attribute broke the sum. Counting after the success check is what the work order specified, and that test passes unchanged.) Chosen because it leaves the five test files that call the helper by name unedited and hides no failure: the first call is counted even when its answer is then rejected and re-asked, the re-ask is counted, and when both are unreadable the helper still raises `StructuredContractError` with both calls already counted. `review()` passes a fresh `{"input": 0, "output": 0}` and hands its totals to `accumulate_node_tokens` in place of the literal `0, 0`. A stub that omits the counts reads as 0 (`getattr(..., 0) or 0`, as `generate_draft` does).

## Not changed

`tests/fixtures/fail_open_baseline.json` is untouched: no handler was added or removed. `requirements/audit.py` was read, not edited. No version bump (0.1.0).
