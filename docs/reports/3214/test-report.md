# Test report: batch D66 (#3214, #3224)

Logs are in `data/scratch-2026-12-04-d66/` of the primary checkout. The #3214 tests run `tools/orchestrate.py` as its own process with nothing patched, as `tests/unit/test_alert_channel_at_start.py` does: `HOME` and `USERPROFILE` are pytest's `tmp_path` and `AZ_OPERATOR_EMAIL_FROM` is removed, so no run gets past the alert-channel check. The #3224 tests run the remediator's real GET and PUT paths through `requests` against a local HTTP server on 127.0.0.1 (the proxy variables cleared), which answers each GET from a table the test fills (an unknown path is 404) and records each GET and PUT. Only `GH_API`, `TARGET_REPOS` (`repo-a`, `repo-b`, `repo-c`) and `classic_pat_session` (a context manager yielding `not-a-token`) are patched. Nothing reaches GitHub. The autouse `operator_alerts` fixture records alerts.

New files:
- `tests/unit/test_orchestrate_flag_pairs_3214.py`, 7 tests: (a) parametrized `lld`, `spec`, `gate-pr`: both flags of the pair exit 2, stderr holds `not allowed with argument` and not `ERROR [preflight]`, and no `.assemblyzero/alerts.jsonl` is written; (b) `--no-gate-pr --gate-pr` exits 2 with `not allowed with argument`; (c) parametrized `skip-lld`, `no-skip-spec`, `no-gate-pr`: one flag alone exits 1 with `ERROR [preflight] tools/orchestrate.py`.
- `tests/unit/test_remediate_required_check_3224.py`, 8 tests: (e) `summarize_protection` gives `required_contexts` `["build"]` (with `has_status_checks` true) for a `build`-only blob, `["pr-sentinel / issue-reference"]` for the canonical check under `checks` alone, and `[]` for `None`; (f) parametrized `wrong-check`, `fleet-form`, `bare-form`, `key-missing` over a summary otherwise at target: one delta beginning `required_status_checks: ['build'] -> [pr-sentinel / issue-reference]` and holding `'issue-reference'`, then `[]`, `[]`, then one delta beginning `required_status_checks: None ->`; (g) `main(["--apply", "--confirm-yes"])` with repo-a requiring only `build`, repo-b at target and repo-c's protection read answering 403: exit 2, exactly one PUT, to repo-a's protection path, repo-a's block names `required_status_checks: ['build'] ->`, `no-op (already strict): repo-b`, `FAILURES: repo-c`, `HTTP 403` on stderr, an alert with `repo` `repo-c`; the same fleet without flags exits 2 with no PUT; (h) `ast` finds `CANONICAL["context_must_contain"]` in `tools/test_governance_system.py` is the name `REQUIRED_CHECK_CONTEXT_FRAGMENT` and the remediator imports that name from `_branch_protection`, and the imported audit's value is `issue-reference`.

Changed: `tests/unit/test_remediate_fleet_branch_protection.py`, one added line in `test_diff_strict_repo_returns_empty`: `"required_contexts": ["pr-sentinel / issue-reference"],`. `tests/unit/test_governance_canonical_strict_4939.py`, one added line allowed by the coordinator (implementation report, departure 9): `stand_in.REQUIRED_CHECK_CONTEXT_FRAGMENT = "issue-reference"` on the stand-in module of `test_requirement_1_canonical_strict_follows_the_shared_module`; no assertion changed.

## Before the fix (untouched code), `tests-before-fix.txt`

The two new files: 9 failed, 6 passed. (a) and (b) each returned 1 for 2: the pair parsed and the run stopped at the alert-channel check. (e) failed with `KeyError: 'required_contexts'`. (f) `wrong-check` and `key-missing` got `[]`. (g) with `--apply` recorded no PUT (`assert [] == [...]`): repo-a printed `no changes needed`. (h) found the literal `Constant(value='issue-reference')`. The passes were the controls: (c), (f) `fleet-form` and `bare-form`, and (g) without flags.

## After #3214, `tests-3214-after-fix.txt`

`test_orchestrate_flag_pairs_3214.py` with every existing test file a fixed-string grep for `orchestrate.py` finds under `tests/` (`test_orchestrator_lands_through_driver.py`, `test_child_process_encoding.py`, `test_headless_tools_widen_stdout.py`, `test_medium_tools_loud_failure_4029.py`, `test_emergency_stop_windows_paths.py`, `test_profile_bench.py`, `test_resume_commands_resolve.py`, `test_resume_after_failure.py`, `test_alert_channel_at_start.py`, `test_rehearsal_pair.py`, `test_clean_check_declared_base.py`, `test_no_console_global.py`) and `test_orchestrator_graph.py` (which names `tools.orchestrate`): 241 passed, 0 failed, 16 skipped.

## After #3224, `tests-3224-after-fix.txt`

`test_remediate_required_check_3224.py` with every existing test file a fixed-string grep for `_branch_protection`, `remediate_fleet_branch_protection` or `test_governance_system` finds under `tests/` (18 files): 518 passed, 1 failed. The failure is `tests/unit/test_governance_canonical_strict_4939.py::test_requirement_1_canonical_strict_follows_the_shared_module`: it puts a stand-in `_branch_protection` module holding only `REQUIRED_STATUS_CHECKS_STRICT` in `sys.modules` (40-42) and loads the audit (44), whose import now also names `REQUIRED_CHECK_CONTEXT_FRAGMENT`, so the load raises before its assertion (46) runs. The order makes a failing existing test a stop, so the first builder left the #3224 change staged, not committed, and handed back. The test's own line 46 still holds for the change; what it lacks is the new name on its stand-in.

## After the stand-in line, `tests-3224-final.txt`

With the one line the coordinator allowed added to that test's stand-in (implementation report, departure 9), the same command over `test_remediate_required_check_3224.py` and the 18 existing files: 519 passed, 0 failed.

## Audits and ruff

`ruff-after-fix.txt`: the four tools, the changed remediator test and the two new test files: all checks passed. The first run, `ruff-after.txt`, found 2 findings, both I001 on the one-line import of both constants at 52 of the audit and the remediator; each became a parenthesized import. `ruff-origin.txt`: origin/main's copies of the five existing files: all checks passed. The change adds no finding.

`ruff-final.txt`: the same seven files and `tests/unit/test_governance_canonical_strict_4939.py`: all checks passed. `ruff-origin-4939.txt`: origin/main's copy of that test: all checks passed.

The three audit tests (`test_fail_open_audit.py`, `test_gate_registry.py`, `test_audit_gate_hygiene_4248.py`), `audits.txt`: 108 passed, 0 failed.

## Full unit suite

After the rebase on `1dfdb956`, `full-suite.txt` (rootdir `/home/mcwiz/Projects/AssemblyZero-3214`): 18124 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed, 39 warnings in 753.18s (0:12:33); exit code 0.
