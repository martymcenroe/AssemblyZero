# Test report: issues 4439, 4921 and 4924

Batch D15, branch `4439-issue-sweep-transcript-gate`, cut from `origin/main` at `b37e6861`.

Every fixture is made up in pytest's `tmp_path`: transcripts run through `tools/clean_transcript.py` as a child process, the test gate runs a real pytest child in an empty repo, and the issue tool runs as a child process against a real git repository with a stand-in `gh` first on `PATH`. No live GitHub call and no other repository is used.

## New tests

| Requirement | Test | Fails on `origin/main` code |
|---|---|---|
| 4921 R1: `❯ Two things` then `Wait`, `Proceed`, `Merged 3 PRs today`, `Running in the background is what you told me`: all four in `.user` and `.clean` | `tests/unit/test_transcript_continuation_4921.py::TestOperatorContinuationLines::test_all_four_continuation_lines_reach_the_user_record` | yes |
| 4921 R1: a continuation line of a later turn survives | `...::TestOperatorContinuationLines::test_a_continuation_line_survives_a_turn_that_follows_a_reply` | yes |
| 4921 R2: `Wait`, `✶ Pondering…` and `Running in the background` after a `●` line are not in `.clean` | `...::TestChromeOutsideAnOperatorTurn::test_chrome_after_a_reply_is_removed` | yes (its fixture holds R1's turn) |
| 4921: a blank line ends the turn; `Wait` after it is removed | `...::TestChromeOutsideAnOperatorTurn::test_a_blank_line_ends_the_turn` | yes (`Proceed` inside the turn) |
| 4921: a spinner-glyph line ends the turn and is removed, and so is `Wait` after it | `...::TestChromeOutsideAnOperatorTurn::test_a_spinner_glyph_line_ends_the_turn` | yes (`Proceed` inside the turn) |
| 4921: a `❯ 1. Yes` menu line opens no turn | `...::TestChromeOutsideAnOperatorTurn::test_a_menu_line_with_the_prompt_glyph_opens_no_turn` | no (regression guard) |
| 4924 T1, T2: Status `TODO`, then `VERIFED`: `main` returns 1, names the test and the refused word | `tests/unit/test_gate/test_audit_status_verdict_4924.py::TestNonVerdictStatusFailsACriticalSkip::test_gate_returns_1_and_names_the_test_and_the_word[TODO]` and `[VERIFED]` | yes, both |
| 4924: a blank Status parses as `''` (no `ValueError`), and `main` returns 1 naming `Status ''` | `...::TestNonVerdictStatusFailsACriticalSkip::test_a_blank_status_parses_and_fails_the_gate` | yes |
| 4924: `UNVERIFIED` still fails | `...::TestNonVerdictStatusFailsACriticalSkip::test_unverified_still_fails` | no (regression guard) |
| 4924 T3: `VERIFIED`, then `EXPECTED`, returns 0 | `...::TestVerdictsStillPass::test_verdict_passes[VERIFIED]` and `[EXPECTED]` | no (regression guard) |
| 4924 R3: a non-critical skip with Status `TODO` is not adjudicated | `...::TestVerdictsStillPass::test_non_critical_status_is_not_adjudicated` | no (regression guard) |
| 4439 T1: an issue quoting a line that exists, one quoting lines that do not, one naming a deleted file each land in their group | `tests/unit/tools/test_open_issues_vs_main_4439.py::TestGroups::test_each_issue_lands_in_its_group` | yes |
| 4439 R2: an issue naming no file, and one naming a file never in history, are counted as not judged | `...::TestGroups::test_issues_it_cannot_judge_are_counted_not_grouped` | yes |
| 4439 R1: one call, `gh issue list --repo owner/name --state open` | `...::TestGroups::test_it_asks_for_open_issues_only` | yes |
| 4439 R1: a list that reaches `--limit` is refused, not judged | `...::TestGroups::test_a_full_page_is_refused_not_truncated` | yes |
| 4439 T2: no mutating `gh` command runs (the stand-in records and refuses any) | `...::TestReadOnly::test_no_mutating_gh_command_is_run` | yes |
| 4439 T2: the stand-in does refuse `gh issue close` | `...::TestReadOnly::test_the_stand_in_does_refuse_a_mutating_command` | no (proves the stand-in) |
| 4439 T3: the report's first line carries `HEAD` | `...::TestProvenance::test_first_line_names_head` | yes |
| 4439 R3: the tool imports no regular-expression module | `...::TestNoRegex::test_tool_imports_no_regex_module` | yes |
| 4439 T4: the sweep's closing procedure names the tool | `...::TestSweepClosingStep::test_closing_procedure_names_the_tool` | yes |

22 new tests; 16 fail on `origin/main` code and 6 pass there (5 regression guards and the stand-in check).

"Fails on `origin/main` code": the tests were written before the code. The 21 tests that existed then were run with `tools/` and `docs/` identical to `origin/main` (`git diff --exit-code origin/main -- tools/ docs/` clean): 15 failed, 6 passed. The `clean_transcript.py` edit had been made before that run and was taken back out by exact-span edit first; the diff check proves the file was main's. The blank-Status test was added afterwards and run alone with `tools/test_gate/auditor.py` taken back to main's text the same way (`git diff --exit-code` clean): it failed with exit 0 from the gate. With the code in place, all 22 pass.

## Targeted runs

- The three new files, `tests/unit/test_gate/`, `tests/unit/test_transcript_filters_3265_3266.py`, `tests/unit/test_reporting_tools_loud_failure_4128.py`, `tests/unit/test_projects_roots_conversion_4774.py`, `tests/unit/test_helpers_loud_failure_4113.py` and the three audit tests (`tests/unit/test_fail_open_audit.py`, `tests/unit/test_gate_registry.py`, `tests/unit/test_audit_gate_hygiene_4248.py`): 290 passed.
- After the ruff fixes, the three new files again: 22 passed.

## Live read

The tool was run once, read-only, against this repository's open issues with the primary checkout at `b37e6861`: 425 open issues, 25 name a file that is gone, 128 quote code that has mostly changed, 194 quote code that still stands, 78 not judged. Nothing was closed.

## ruff

`ruff check` on the four changed tool files, the new tool and the three new test files: all checks passed. The four changed tool files on `origin/main`: all checks passed. The change adds no finding.

## Full unit suite

`PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q`, on commit `aab2af41`: exit 0. 17032 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed, 37 warnings, in 559.15s.
