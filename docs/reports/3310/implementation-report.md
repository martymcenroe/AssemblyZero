# Implementation Report — Issues 3310, 3313, 3300, 3298, 3296, 3295, 3294, 3291, 3292

## Summary

Resolved nine fail-open and test-integrity findings across adversarial testing, the Dependabot review gate, and the unit/integration test suites:

1. **Adversarial quota classification (issue 3310)**
   - `assemblyzero/workflows/testing/adversarial_gemini.py`: Restricted `AdversarialGeminiClient._is_quota_error` to structured response metadata (`status_code == 429` or `rate_limited is True`), removing the unanchored success-path substring scan that discarded valid adversarial JSON analyses mentioning `quota`, `rate limit`, or `429`. Only reports `HTTP 429` when `status_code == 429`. Added `is_quota_error_text()` exclusively for error paths (failed `LLMProvider` calls and unparsed responses).
   - `assemblyzero/workflows/testing/nodes/adversarial_node.py`: Invokes `is_quota_error_text(raw_response)` only inside the `_parse_gemini_response` `ValueError` handler so unparsed quota error text still halts as quota exhaustion without ever touching valid analysis JSON.

2. **Adversarial assertion checker scope (issue 3313)**
   - `assemblyzero/workflows/testing/nodes/adversarial_validator.py`: Added `_iter_function_own_nodes` so `_check_assertions` stops at nested `FunctionDef`, `AsyncFunctionDef`, and `ClassDef` boundaries instead of using `ast.walk(node)`. Assertions inside nested (potentially uncalled) helper functions no longer satisfy the enclosing test function. Extended support to `async def test_*` and `async with pytest.raises(...)`.
   - `tests/unit/test_adversarial_validator.py`: Updated `test_assert_in_nested_function_not_counted` to assert rejection and added `test_assert_in_uncalled_nested_function_not_counted`.

3. **Dependabot exit-5 baseline verification (issue 3300)**
   - `tools/dependabot_review.py`: Preserved `PYTEST_EXIT_NO_TESTS_COLLECTED` (exit 5) in `run_baseline_gate` instead of rewriting it to `0`. In `_process_pr_inside_worktree`, pytest exit 5 now runs `run_baseline_gate(pr, worktree, True, [])`: only when the base also exits 5 is it treated as pass; if the base collects tests or the baseline is unavailable, the PR is deferred with a reason naming the drop to 0 collected tests.
   - `tests/unit/tools/test_dependabot_review.py` and `tests/unit/test_dependabot_outcomes.py`: Updated exit-5 fixtures to model base behavior explicitly and added tests pinning deferral when base collects tests or baseline is unavailable, plus direct verification that `run_baseline_gate` preserves exit 5.

4. **Read-only telemetry DB verification (issue 3298)**
   - `tests/unit/tools/test_mine_quality_patterns.py`: Replaced standalone SQLite self-checks in `TestT100ReadOnly` with a `sqlite3.Connection` spy factory on `mine_quality_patterns.sqlite3.connect` that records SQL executed by `load_telemetry_events` and proves both `PRAGMA query_only = ON` and DDL/INSERT rejection (`sqlite3.OperationalError`) on the tool's own connection.

5. **Synthetic PAT fixture (issue 3296)**
   - `tests/unit/tools/test_verify_encrypted_secret.py`: Replaced the random-looking `INVALID_PAT_MULTILINE` fixture with the obviously synthetic `"ghp_" + "A" * 37 + "\nextra line"`.

6. **Universal CLAUDE.md `gh` availability handling (issue 3295)**
   - `tests/test_universal_claude_md.py`: Changed `_gh_issue_exists` to return `bool | None`, returning `None` on `(subprocess.TimeoutExpired, FileNotFoundError, OSError)` instead of `True`. Updated `test_issue_references_exist` to skip loudly when the probe or per-issue check returns `None` or the probe returns `False`.
   - `tests/unit/test_universal_claude_md_checkers.py`: Added unit-tier regression tests covering `FileNotFoundError`, `TimeoutExpired`, `OSError`, skip behavior when `gh` is missing, and failure on missing issue references.

7. **Orchestrator dry-run assertions (issue 3294)**
   - `tests/unit/test_orchestrator_graph.py`: Updated `test_dry_run_no_execution` to wire `mock_all_stages` with failing spy runners, assert `result["dry_run"] is True`, assert no stage reports `"passed"`, assert zero stage runners were invoked, and assert both `STATE_DIR` and `LOCK_DIR` stayed empty.

8. **Per-repo checkpoint integration tests (issues 3291, 3292)**
   - `tests/integration/test_issue_78.py`: Wired `mock_home` into `HOME`, `USERPROFILE`, `os.path.expanduser`, and `Path.home` in `test_060` so a leak into `~/.assemblyzero/issue_workflow.db` would fail the test. Fixed `test_110` to resolve the repository root `.gitignore` via `Path(__file__).resolve().parents[2] / ".gitignore"` and removed the self-fulfilling `skipif`.

## Files Modified

- `assemblyzero/workflows/testing/adversarial_gemini.py`
- `assemblyzero/workflows/testing/nodes/adversarial_node.py`
- `assemblyzero/workflows/testing/nodes/adversarial_validator.py`
- `tools/dependabot_review.py`
- `tests/test_universal_claude_md.py`
- `tests/integration/test_issue_78.py`
- `tests/unit/test_adversarial_dependabot_integrity_batch6_3310.py`
- `tests/unit/test_adversarial_gemini.py`
- `tests/unit/test_adversarial_validator.py`
- `tests/unit/test_dependabot_outcomes.py`
- `tests/unit/test_orchestrator_graph.py`
- `tests/unit/test_universal_claude_md_checkers.py`
- `tests/unit/tools/test_dependabot_review.py`
- `tests/unit/tools/test_mine_quality_patterns.py`
- `tests/unit/tools/test_verify_encrypted_secret.py`
