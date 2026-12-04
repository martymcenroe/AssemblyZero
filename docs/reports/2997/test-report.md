# Test report: batch D33 (issues 2997, 2998)

Logs are in the primary checkout, `data/scratch-2026-12-04-d33/`.

| Step | Run | Result | Log |
|---|---|---|---|
| Existing tests at the base | `test_scout_nodes.py`, `test_scout_templates.py`, `test_parallel_scout_loud_failure_4603.py`, `test_scout_security.py`, `test_scout_budget.py`, `test_alert_channel_at_start.py`, `test_utility_tools_loud_failure_4085.py`, `test_circular_imports.py` on origin/main | 234 passed | `00-existing-tests-main.txt` |
| Both new files before any fix | `test_scout_logging_default_2998.py`, `test_scout_prompt_wiring_2997.py` | 16 failed, 1 passed (the guard for the documented LangSmith non-change) | `01-new-tests-untouched-code.txt` |
| 2998 after the fix | the 2998 file, `test_scout_nodes.py`, `test_parallel_scout_loud_failure_4603.py` | 77 passed | `02-2998-after.txt` |
| 2997 after the fix | both new files and the eight existing files above | 251 passed (234 existing and 17 new) | `03-2997-after.txt` |
| Audits | `test_fail_open_audit.py`, `test_gate_registry.py`, `test_audit_gate_hygiene_4248.py` | 108 passed | `04-audits.txt` |
| Ruff | `nodes.py`, `prompts.py`, `instrumentation.py`, `test_scout_nodes.py` and the two new files | clean on the branch; the four existing files are clean on origin/main too | `05-ruff-branch.txt`, `05-ruff-main.txt` |
| Full unit suite | `tests/unit/` | 17429 passed, 66 skipped, 7 deselected, 6 xfailed (592.09s) | |

## New tests

- `test_scout_logging_default_2998.py` (8 tests). Every test points `HOME` at a `tmp_path` folder first, and a fixture removes and closes each handler a test attached. It covers the order's cases (a) to (f), with these additions: the root from `ASSEMBLYZERO_ROOT`; the package-location default, which is computed but not written, so no test writes into the repository's `data/`; and `file_handler` being None when file logging is off. Case (e) is the existing `TestSetupTracing`, run unchanged.
- `test_scout_prompt_wiring_2997.py` (9 tests). It patches only `assemblyzero.core.llm_provider.get_provider` and captures the prompt passed to `invoke`. It covers the order's cases (a) to (f), with these additions: the node prompt equals the builder's output exactly; the README is sanitized in the builder; `stars` goes through `int()` (a non-integer raises `ValueError`); and internal code stays unsanitized inside the fence. Case (f) asserts that the node's brief equals a `generate_innovation_brief` result computed just before or just after the node, which holds across midnight, and checks the template's markers.

## Existing tests rewritten

- `tests/unit/test_scout_nodes.py`, `TestScribeNode.test_generates_brief_without_repos`: `"Analyzed 0"` was the inline brief's text. It is replaced by four stricter assertions on the template's text: `**Repositories Analyzed:** 0`, the default summary's empty-repos sentence, `*No repositories analyzed.*`, and the analysis text itself.
- `tests/unit/test_scout_templates.py` lines 29-123 (the nine `build_gap_analysis_prompt` tests): none asserts raw output or the exact field set, so all nine pass unchanged.

## Named, not changed

- `TestSetupTracing.test_file_logging_default_directory` (`test_scout_nodes.py`) passes `log_dir=tmp_path`, so it does not test the default directory its name names. The class also leaves file handlers attached. Both are tracked in #4998. The default directory is tested in the new 2998 file.
