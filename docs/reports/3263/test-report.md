# Test report: issues 3242, 3243, 3263 and 3264

Batch D12, branch `3263-test-gate-sentinel-migrate`.

The test-gate tests run the gate's own `main` against a real pytest child process in pytest's `tmp_path`. The sentinel tests run the tool against a real HTTP server on 127.0.0.1 that stands in for the GitHub branch-protection API and records every PUT; only the gpg-decrypted PAT session is replaced, with one that yields a dummy token. No test reaches GitHub or another repository.

## New tests

| Requirement | Test | Fails on `origin/main` code |
|---|---|---|
| 3263: bare `--strict` is forwarded to pytest | `tests/unit/test_gate/test_strict_and_audit_status_3263_3264.py::TestStrictIsPytests3263::test_parser_forwards_bare_strict` | yes |
| 3263: the usage text no longer offers a gate `--strict` | `...::TestStrictIsPytests3263::test_usage_no_longer_offers_a_gate_strict_flag` | yes |
| 3263: with `--strict`, the pytest child refuses an unregistered marker and the gate exits non-zero | `...::TestStrictIsPytests3263::test_strict_reaches_the_pytest_child` | yes |
| 3263 control: the same suite without `--strict` passes | `...::TestStrictIsPytests3263::test_without_strict_the_same_suite_passes` | no (control) |
| 3264: the block the gate prints marks no skip VERIFIED | `...::TestPrintedBlockIsNotAVerdict3264::test_printed_block_marks_no_skip_verified` | yes |
| 3264: the printed block, pasted into `.skip-audit.md`, fails the gate on the critical skip | `...::TestPrintedBlockIsNotAVerdict3264::test_pasted_block_fails_the_gate_on_the_critical_skip` | yes |
| 3264: the gate passes once a person writes VERIFIED, or EXPECTED | `...::TestPrintedBlockIsNotAVerdict3264::test_gate_passes_once_a_person_writes_the_verdict[VERIFIED]` and `[EXPECTED]` | yes (main prints no UNVERIFIED to replace) |
| 3242: other checks are carried through the payload | `tests/unit/tools/test_sentinel_migrate_3242_3243.py::TestPayloadSwapsOneEntry3242::test_other_checks_are_carried_through` | yes |
| 3242: the legacy `contexts` form is carried through | `...::TestPayloadSwapsOneEntry3242::test_legacy_contexts_form_is_carried_through` | yes |
| 3242: the new context is listed once | `...::TestPayloadSwapsOneEntry3242::test_new_context_is_not_listed_twice` | no (regression guard) |
| 3242: a repo that also requires CI is refused without the opt-in, with no PUT | `...::TestGuardAndVerificationSeeTheSet3242::test_repo_with_other_checks_is_refused_without_opt_in` | yes |
| 3242: with the opt-in, CI is still required after the PUT | `...::TestGuardAndVerificationSeeTheSet3242::test_opt_in_keeps_ci_required` | yes |
| 3242: the dry-run plan names the checks kept, removed and added | `...::TestGuardAndVerificationSeeTheSet3242::test_dry_run_names_what_is_kept_removed_and_added` | yes |
| 3242: a check missing after the PUT is an error, not a tick | `...::TestGuardAndVerificationSeeTheSet3242::test_a_check_missing_after_the_put_is_an_error` | yes |
| 3243: a bare run makes no PUT | `...::TestDryRunIsTheDefault3243::test_bare_run_never_puts` | yes |
| 3243: `--dry-run` is a no-op alias | `...::TestDryRunIsTheDefault3243::test_dry_run_flag_is_a_no_op_alias` | no (regression guard) |
| 3243: `--apply` makes the PUT and verifies it | `...::TestDryRunIsTheDefault3243::test_apply_puts_and_verifies` | yes |
| 3243: `--apply` with `--dry-run` is refused, with no PUT | `...::TestDryRunIsTheDefault3243::test_apply_with_dry_run_is_refused` | no (main also exits 2, on the unknown `--apply`) |
| 3242 and 3243: `--apply --allow-other-checks` keeps CI | `...::TestDryRunIsTheDefault3243::test_apply_with_opt_in_keeps_ci` | yes |
| 3242 and 3243: `--apply` alone on a repo that also requires CI refuses and exits 1 | `...::TestDryRunIsTheDefault3243::test_apply_without_opt_in_refuses_and_exits_1` | yes |
| 3243: the usage text says dry run is the default | `...::TestDryRunIsTheDefault3243::test_usage_text_says_dry_run_is_the_default` | yes |
| 3243, the half already fixed: a run where every repo fails exits 1 | `...::TestDryRunIsTheDefault3243::test_every_repo_failing_exits_1` | no (already fixed on main) |

"Fails on `origin/main` code": both new test files were run in the worktree before any code was edited. The test-gate file gave `7 failed, 1 passed`, and the sentinel file gave `11 failed, 4 passed`. Every test that passed is marked "no" above. With the code changed, all 23 passed.

## Targeted runs

The two new test files, the existing tests that load these modules (`tests/unit/tools/test_sentinel_migrate.py`, `tests/unit/test_ops_tools_loud_failure_4046.py`, `tests/unit/test_audit_default_arg_patches.py`, `tests/unit/test_fleet_ids.py`, `tests/unit/test_gate/`) and the three audit tests (`tests/unit/test_fail_open_audit.py`, `tests/unit/test_gate_registry.py`, `tests/unit/test_audit_gate_hygiene_4248.py`): 282 passed.

## ruff

`ruff check` on the two tool files, the two new test files and the changed test file: all checks passed, so the change adds no finding.

## Full unit suite

`PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q`: exit 0; 16,967 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed in 693.75s.
