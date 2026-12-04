# Test report: issues 3265, 3266, 3268 and 3269

Batch D11, branch `3265-transcript-and-docrefs`.

Every transcript in these tests is made-up text in pytest's `tmp_path`; no real transcript folder is read, moved or written. Every markdown fixture for `update-doc-refs.py` is likewise in `tmp_path`.

## New tests

| Requirement | Test | Fails on `origin/main` code |
|---|---|---|
| 3265: `❯ Proceed`, `❯ Approved`, `❯ Confirmed` and `❯ Proceeding with the plan…` survive; 3266: `❯`-prefixed sentences containing "Waiting for task", "Running in the background" and "Do you want to proceed?" survive | `tests/unit/test_transcript_filters_3265_3266.py::TestIsGarbage::test_operator_answers_and_sentences_survive` | yes |
| 3266: a sentence that mentions each of the three phrases mid-line survives | `...::TestIsGarbage::test_a_sentence_that_mentions_a_chrome_phrase_survives` | yes |
| 3265 and 3266: real spinner lines and the bare chrome lines (with and without a `⎿` or `│` prefix, with the "(↓ to manage)" hint) are still removed | `...::TestIsGarbage::test_chrome_lines_are_still_removed` | no (regression guard) |
| 3265: a glyph-less continuation line `Approved` or `Confirmed` survives; `Thinking…` is still removed | `...::TestIsGarbage::test_a_bare_participle_continuation_line_survives` | yes |
| 3265: the prompt glyph is in no chrome character class (the docstring rule) | `...::TestIsGarbage::test_prompt_glyph_is_in_no_pattern_character_class` | yes |
| 3266: the unanchored patterns are exactly the reviewed distinctive set (the docstring rule; a new unanchored pattern fails here) | `...::TestIsGarbage::test_unanchored_patterns_are_the_reviewed_distinctive_set` | yes |
| 3265 and 3266 end to end: operator words reach `.user`, chrome is gone from `.clean` | `...::TestCleanTranscriptChildProcess::test_operator_words_reach_the_user_record` (runs `tools/clean_transcript.py` as a child process) | yes |
| 3268: two `--apply` runs on the issue's fixture; the first gives the migrated text with 3 found and 3 replaced, the second changes nothing | `tests/unit/test_update_doc_refs_3268_3269.py::TestApplyIsIdempotent::test_two_apply_runs_on_the_issue_fixture` (CLI as a child process) | yes |
| 3268: every destination path in `REFERENCE_MAP`, in a code span, a link, with `.md` and under a path, is left alone (covers the three self-referential keys and the `0800-common-audits` cascade) | `...::TestApplyIsIdempotent::test_every_destination_is_left_alone_in_every_form` | yes |
| 3268: one reference is one replacement | `...::TestApplyIsIdempotent::test_one_reference_is_one_replacement` | yes |
| 3269: the scan reports exactly the lines `apply_fixes` changes, the counts match, and a rescan finds nothing; covers link, code span, `docs/` path, parenthetical, bare `KEY.md`, key mid-span, and the four lines left alone (bare key in prose, 10xxx, a longer file name, already migrated) | `...::TestScanIsTheApply::test_scan_reports_exactly_what_apply_rewrites` | yes |
| 3269: the CLI's "Found N" equals its "with N replacements" | `...::TestScanIsTheApply::test_cli_found_count_equals_replacement_count` | yes |
| 3269: the bare `KEY.md` form is fixed, not only reported | `...::TestScanIsTheApply::test_bare_dot_md_reference_is_fixed_not_just_reported` | yes |
| 3269: a file only the old apply could see is now scanned, opened and fixed | `...::TestScanIsTheApply::test_a_file_only_apply_could_see_is_now_scanned_and_fixed` | yes |
| 3269: the scan-only default still writes nothing | `...::TestScanIsTheApply::test_scan_only_leaves_the_file_untouched` | no (regression guard) |

"Fails on `origin/main` code": the two tool files were stashed by name and the two test files run. The result was `13 failed, 2 passed`, and the 2 that passed were the two regression guards above. With the code restored, all 15 passed.

## Targeted runs

- The two new test files, the existing tests that load these modules (`tests/unit/test_helpers_loud_failure_4113.py`, `tests/unit/test_projects_roots_conversion_4774.py`) and the three audit tests (`tests/unit/test_fail_open_audit.py`, `tests/unit/test_gate_registry.py`, `tests/unit/test_audit_gate_hygiene_4248.py`): 165 passed.

## ruff

`ruff check` on the two tool files and the two new test files: all checks passed. The same two tool files on `origin/main`: all checks passed. The change adds no finding.

## Full unit suite

`PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q`: exit 0. 16944 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed, 37 warnings, in 563.43s.
