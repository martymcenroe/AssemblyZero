# Test report: batch D21 (issues 2975, 2985, 2993, 2995)

## New tests

Fifty-eight tests in four files under `tests/unit/`. Directory trees are real files in pytest's tmp_path, the review node runs for real with a scripted provider object in place of the reviewer, and the draft updater runs on real draft text. No test calls a model, starts a child agent or reaches GitHub.

| File | Tests | Covers |
|---|---|---|
| `test_issue_2975_search_for_file_ignores_vendored.py` | 16 | a name only under `data/`, a virtualenv, `node_modules`, `.git`, `__pycache__` or `site-packages` is not found (8); the first-party copy wins over vendored ones; the shallowest match wins; equal depth resolves by path order; a file under `tools/` is still found; a nested `data` package is first-party; a real mode-000 first-party directory raises; a mode-000 directory under `data/` is never entered; `_find_related_files` drops a vendored-only name. |
| `test_issue_2985_tier1_unparsed_is_not_zero.py` | 11 | a numbered, plain-bullet, prose, table or placeholders-then-numbered Tier 1 section counts as unknown (5); placeholders, headings and rules still count zero; a checkbox issue with an indented note counts one; the node blocks a REVISE with a numbered, plain-bullet or placeholders-then-numbered Tier 1 section and says why (3); a placeholder-only REVISE is still approved. |
| `test_issue_2993_scope_markers_match_whole_words.py` | 25 | `proper`, `upper`, `super`, `paper`, `wrapper`, `foresee`, `oversee` do not scope (7); the issue's own example; `anywhere`, `elsewhere`, `somewhere`, `nowhere`, `meanwhile`, `motif` do not scope (6); real exception markers still scope (6); real leading conditions, `whenever` among them, still scope (4); `per-key` does not scope. |
| `test_issue_2995_fuzzy_question_match_is_scored.py` | 6 | substrings and stopwords no longer pick the wrong question; a substring-only match raises; stopwords are not evidence; two equally good lines are refused; a paraphrase with every significant word still matches; a plural is the same word. |

## Against the code on main

Run before any code change, log `data/batch-2975-tests-before-fix.txt` in the worktree: 37 failed, 21 passed.

The 21 that passed guard against the fix going too far, so they cannot fail on main: real markers and conditions still scope (10), `per-key` does not scope, placeholder Tier 1 sections still count zero and still approve (3 with the indented note), a file outside the named source directories and a nested `data` package are still found (2), the paraphrase and plural matches still apply (2), and three #2975 ordering cases where main's filesystem order happened to give the same answer (first-party over vendored, shallowest, and the mode-000 directory under `data/`, which `rglob` also skipped by swallowing its error).

## After the change

New tests, the existing tests of the four modules (`test_analyze_codebase.py`, `test_analyze_codebase_loud_failure.py`, `test_review_loud_failure.py`, `test_requirements_nodes.py`, `test_lld_review_reads_template.py`, `test_ownership_check.py`, `test_ownership_check_loud_failure.py`, `test_issue_257.py`, `test_draft_updater_loud_failure.py`) and the three audit tests (`test_fail_open_audit.py`, `test_gate_registry.py`, `test_audit_gate_hygiene_4248.py`): 497 passed, 0 failed, log `data/batch-2975-tests-after-fix.txt`.

## Ruff

`ruff check` on the four changed modules, the changed test file and the four new test files: 20 findings, all in the five pre-existing files; the same five files on origin/main give the same 20. The change adds none.

## Full unit suite

`PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q`, log `data/batch-2975-full-suite.txt`, run once on commit 29fe7316: 17156 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed, in 599.25 s; exit code 0.
