# Test report: issues 3226, 4916 and 3259

Batch D13, branch `3226-drift-bare-names-gpg-timeout`.

The drift tests build real git repositories in pytest's `tmp_path`: a seed repository, a bare origin cloned from it and a clone under a stand-in Projects root, plus a real `git worktree add`. `check_repo_drift` fetches from that local bare origin; no test reaches a network remote or another repository. The gpg tests put a stand-in `gpgconf` first on PATH: a real executable, run as a real child process, that sleeps on the call under test. It is the only `gpgconf` the tests can reach; nothing runs gpg, gpg-agent or pinentry. The runbook change (3259) is documentation and has no test of its own.

## New tests

| Requirement | Test | Fails on `origin/main` code |
|---|---|---|
| 3226: a repo named only repo-relative and in a table row is extracted | `tests/unit/test_repo_drift_bare_names_3226.py::TestBareNamesAreExtracted::test_repo_relative_and_table_names_are_extracted` | yes |
| 3226: CLAUDE, data, docs and main are rejected even as plain directories | `...::TestBareNamesAreExtracted::test_common_words_and_plain_directories_are_not_repos` | no (control) |
| 3226: a bare worktree name normalises to its repository | `...::TestBareNamesAreExtracted::test_a_bare_worktree_name_normalises_to_its_repo` | yes |
| 3226: the bare-named repository is fetched and reported in sync | `...::TestBareNamesAreExtracted::test_build_report_checks_the_bare_named_repo` | yes |
| 3226: `--json` counts the candidate names seen | `...::TestTheReportSaysWhatItLookedAt::test_json_counts_the_candidate_names_seen` | yes |
| 3226: a clean `--quiet` run names what it checked | `...::TestTheReportSaysWhatItLookedAt::test_quiet_clean_run_names_what_it_checked` | yes |
| 3226: a `--quiet` run that found no repository says so | `...::TestTheReportSaysWhatItLookedAt::test_quiet_run_that_found_no_repo_says_so` | yes |
| 4916 T1: a hung `gpgconf --list-dirs homedir` exits 2 within the timeout plus one second | `tests/unit/test_verify_gpg_agent_ttl_timeout_4916.py::TestHungGpgconfExits2::test_t1_hung_list_dirs_exits_2_within_the_bound` | yes |
| 4916 T2: a hung `gpgconf --list-options gpg-agent` exits 2 within the bound | `...::TestHungGpgconfExits2::test_t2_hung_list_options_exits_2_within_the_bound` | yes |
| 4916 T3: stderr names the command and the timeout, for each call | `...::TestHungGpgconfExits2::test_t3_message_names_the_command_and_the_timeout[homedir-...]` and `[options-...]` | yes |
| 4916 T4: a non-compliant TTL still exits 1 with remediation | `...::TestExitOneIsUnchanged::test_t4_non_compliant_ttl_still_exits_1` | no (control) |
| 4916 T4: a timeout inside `main` exits 2 and prints no remediation | `...::TestExitOneIsUnchanged::test_t4_a_timeout_in_main_exits_2_and_prints_no_remediation` | yes |

"Fails on `origin/main` code": both new test files were run in the worktree before any code was edited: `11 failed, 2 passed`. The drift failures were `assert [] == ['AZ']` and empty quiet stdout; the gpg failures were `DID NOT RAISE <class 'SystemExit'>` after the stand-in's 5-second sleep, the old code having no timeout. The two that passed are the controls marked "no". With the code changed, all 13 passed.

## Targeted runs

The two new test files with the existing tests that load these tools (`tests/unit/test_repo_drift_check.py`, `tests/unit/test_utility_tools_loud_failure_4085.py`, `tests/unit/test_projects_roots_conversion_4774.py`): 99 passed. The three audit tests (`tests/unit/test_fail_open_audit.py`, `tests/unit/test_gate_registry.py`, `tests/unit/test_audit_gate_hygiene_4248.py`): 108 passed.

## ruff

`ruff check` on the two tool files and the two new test files: all checks passed, so the change adds no finding.

## Full unit suite

`PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q`: exit 0; 16,980 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed in 624.03s.
