# Test report: batch D66 (#3214, #3224)

Logs are in `data/scratch-2026-12-04-d66/` of the primary checkout. The #3214 tests run `tools/orchestrate.py` as its own process with nothing patched, as `tests/unit/test_alert_channel_at_start.py` does: `HOME` and `USERPROFILE` are pytest's `tmp_path` and `AZ_OPERATOR_EMAIL_FROM` is removed, so no run gets past the alert-channel check. The #3224 tests run the remediator's real GET and PUT paths through `requests` against a local HTTP server on 127.0.0.1 (the proxy variables cleared), which answers each GET from a table the test fills (an unknown path is 404) and records each GET and PUT. Only `GH_API`, `TARGET_REPOS` (`repo-a`, `repo-b`, `repo-c`) and `classic_pat_session` (a context manager yielding `not-a-token`) are patched. Nothing reaches GitHub. The autouse `operator_alerts` fixture records alerts.

New files:
- `tests/unit/test_orchestrate_flag_pairs_3214.py`, 7 tests: (a) parametrized `lld`, `spec`, `gate-pr`: both flags of the pair exit 2, stderr holds `not allowed with argument` and not `ERROR [preflight]`, and no `.assemblyzero/alerts.jsonl` is written; (b) `--no-gate-pr --gate-pr` exits 2 with `not allowed with argument`; (c) parametrized `skip-lld`, `no-skip-spec`, `no-gate-pr`: one flag alone exits 1 with `ERROR [preflight] tools/orchestrate.py`.
- `tests/unit/test_remediate_required_check_3224.py`, 8 tests: (e) `summarize_protection` gives `required_contexts` `["build"]` (with `has_status_checks` true) for a `build`-only blob, `["pr-sentinel / issue-reference"]` for the canonical check under `checks` alone, and `[]` for `None`; (f) parametrized `wrong-check`, `fleet-form`, `bare-form`, `key-missing` over a summary otherwise at target: one delta beginning `required_status_checks: ['build'] -> [pr-sentinel / issue-reference]` and holding `'issue-reference'`, then `[]`, `[]`, then one delta beginning `required_status_checks: None ->`; (g) `main(["--apply", "--confirm-yes"])` with repo-a requiring only `build`, repo-b at target and repo-c's protection read answering 403: exit 2, exactly one PUT, to repo-a's protection path, repo-a's block names `required_status_checks: ['build'] ->`, `no-op (already strict): repo-b`, `FAILURES: repo-c`, `HTTP 403` on stderr, an alert with `repo` `repo-c`; the same fleet without flags exits 2 with no PUT; (h) `ast` finds `CANONICAL["context_must_contain"]` in `tools/test_governance_system.py` is the name `REQUIRED_CHECK_CONTEXT_FRAGMENT` and the remediator imports that name from `_branch_protection`, and the imported audit's value is `issue-reference`.

Changed: `tests/unit/test_remediate_fleet_branch_protection.py`, one added line in `test_diff_strict_repo_returns_empty`: `"required_contexts": ["pr-sentinel / issue-reference"],`.

## Before the fix (untouched code), `tests-before-fix.txt`

The two new files: 9 failed, 6 passed. (a) and (b) each returned 1 for 2: the pair parsed and the run stopped at the alert-channel check. (e) failed with `KeyError: 'required_contexts'`. (f) `wrong-check` and `key-missing` got `[]`. (g) with `--apply` recorded no PUT (`assert [] == [...]`): repo-a printed `no changes needed`. (h) found the literal `Constant(value='issue-reference')`. The passes were the controls: (c), (f) `fleet-form` and `bare-form`, and (g) without flags.

## After #3214, `tests-3214-after-fix.txt`

`test_orchestrate_flag_pairs_3214.py` with every existing test file a fixed-string grep for `orchestrate.py` finds under `tests/` (`test_orchestrator_lands_through_driver.py`, `test_child_process_encoding.py`, `test_headless_tools_widen_stdout.py`, `test_medium_tools_loud_failure_4029.py`, `test_emergency_stop_windows_paths.py`, `test_profile_bench.py`, `test_resume_commands_resolve.py`, `test_resume_after_failure.py`, `test_alert_channel_at_start.py`, `test_rehearsal_pair.py`, `test_clean_check_declared_base.py`, `test_no_console_global.py`) and `test_orchestrator_graph.py` (which names `tools.orchestrate`): 241 passed, 0 failed, 16 skipped.

## After #3224, `tests-3224-after-fix.txt`

RESULT_3224_PENDING

## Audits and ruff

AUDIT_RUFF_PENDING

## Full unit suite

SUITE_PENDING
