# Test report: #5110, the dependabot nightly honors live_copies

## New tests

Sixteen tests, written before the code. On origin/main (726dd863) fifteen of them fail and the sixteenth, a guard that `locate_repo` and the roots are unchanged, passes; the 18 tests already in the two files pass unchanged.

`tests/unit/test_dependabot_multi_root_4779.py`, class `TestDependabotLiveCopies5110`, with invented repository names under `tmp_path` roots:

- `test_live_copies_entry_is_processed_from_the_named_copy`: two checkouts and an entry naming the second. `resolve_target_repo_dir` returns the named copy; `process_repo` runs the orphan canary on that copy only, lists PRs, and records no error. Before the fix: `DuplicateTargetRepoError`.
- `test_no_live_copies_entry_is_still_refused_and_counted_once`: two checkouts, an entry only for another name. `DuplicateTargetRepoError` (not `LiveCopyRefusedError`) naming both copies; `process_repo` records `owner/dup-repo#duplicate-clone` once and lists no PR; `_repo_level_errors` gives that one entry, which is what the #5107 pre-pass skip keys on.
- `test_live_copies_entry_that_cannot_be_used_is_refused_with_a_stated_outcome`, for an entry naming a folder that is not one of the copies found and for one naming a copy that is not a git checkout: `LiveCopyRefusedError` with the reason; `process_repo` records `owner/twin-repo#live-copy-refused` once, runs no canary and lists no PR; the `ERROR:` line names the entry and the reason.

`tests/unit/test_projects_root.py`:

- `test_a_live_copies_entry_picks_the_copy_it_names`
- `test_a_live_copies_entry_is_spelled_for_the_side`: `/home/...` becomes `//wsl.localhost/Ubuntu/home/...` on Windows, `/mnt/c/...` becomes `C:/...`.
- `test_two_copies_with_no_live_copies_entry_are_still_refused`: an entry for another name, no `live_copies` at all, and no setting each raise `DuplicateCopies` naming both copies.
- `test_an_entry_naming_a_folder_that_is_not_a_copy_found_is_refused`
- `test_an_entry_naming_a_copy_that_is_not_a_git_checkout_is_refused`
- `test_a_malformed_live_copies_entry_is_refused_naming_the_setting`, six cases: `live_copies` not an object, an entry not an object, no `path`, a `path` that is not a string, a relative path, a path holding `..`.
- `test_live_copies_leaves_the_roots_and_locate_repo_as_they_were`: with a mapped entry configured, `read_roots_setting` and `PROJECTS_ROOTS` give the same roots and `locate_repo` still refuses the name.

## Targeted run

`tests/unit/test_dependabot_multi_root_4779.py`, `test_projects_root.py`, `test_projects_roots.py`, `test_fail_open_audit.py`: 144 passed. `test_dependabot_nightly_cleanup.py`, `test_dependabot_outcomes.py`, `test_dependabot_public_only.py`, `test_dependabot_review.py`, `test_dependabot_review_loud_failure_4038.py`, `tests/unit/tools/test_dependabot_review.py`: 359 passed.

## Lint

`poetry run ruff check .`: 1737 findings on origin/main and 1737 on the branch. The four changed Python files carry 5 findings, all `DTZ005` in `tools/dependabot_review.py`, the same 5 as origin/main's copy.

## Full suite

Two runs of `poetry run pytest -q -p no:cacheprovider` on c99ac5b3 (code, tests and runbook), neither a clean pass:

- Run 1, about 11:12 to 11:25 CST: `1 failed, 18333 passed, 66 skipped, 107 deselected, 6 xfailed`. The failure was `tests/unit/test_visual_gate_loop.py::TestApproveLetsTheRunProceed::test_the_cycle_render_serve_approve_stamp`, `TimeoutError: no feedback.json in .../round-001 after 30s`. Run alone straight after, that file gave 13 passed. It names no changed code. Filed as #5121 (see #2743, closed, for the same timeout).
- Run 2, about 11:27 to 11:40 CST: `18334 passed, 66 skipped, 107 deselected, 6 xfailed`, exit code 1, from the home-state guard (#3531): `FAIL: the suite wrote into the operator's home state`, naming `telemetry-buffer/2026-11-11.jsonl` (237201 to 237195 bytes), `hourglass/history.json` (191598 to 191592 bytes) changed and `workflow_state/testing-1.json` removed. The real files changed between 11:31:02 and 11:31:13 CST while test suites from other sessions were running on the machine. Run 1, on the same code, did not trip the guard. No changed file reads or writes those paths.

A clean full pass on the final head is still owed before the push.
