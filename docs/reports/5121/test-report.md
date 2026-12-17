# Test report: #5121, the visual gate's pending sentinel is written by rename

## New and changed tests

All in `tests/unit/test_visual_gate_loop.py`.

`TestThePendingSentinelIsNeverReadHalfWritten`, new:

- `test_a_re_serve_replaces_the_sentinel_rather_than_rewriting_it`: `write_pending` twice into one folder; the second write must give the sentinel a new inode (a rename), carry the new URL, and leave no temp file. Deterministic.
- `test_a_reader_polling_beside_the_writer_never_sees_a_partial_sentinel`: a reader thread polls the sentinel the way the operator thread and the roll's announcer do (`is_file()`, then read) while the main thread calls `write_pending` 2,000 times; no read may return a partial file, and the reader must have read at least once.

`TestABrokenHandshakeSaysWhichSideStopped`:

- `test_a_forced_timeout_names_how_long_the_thread_ran_and_that_the_server_started`, new: a real gate, renderer subprocess and server, the wait cut to one second, and an answer the server refuses with a 400 (Reject with no words). The `AssertionError` must carry `the operator thread failed`, `and ran for `, and `the review server had started (round-001 served at http://127.0.0.1:`, with the gate's `TimeoutError` as its cause (requirement 2).
- `test_the_operator_threads_own_failure_is_what_gets_raised`, extended: with no server, the message must say `and ran for ` and `the review server had not started`.

Every other test in the file is unchanged.

## Before the fix

On origin/main's `bundle.py` (4b1592de) with the new tests: `2 failed, 14 passed`. The failures were the two sentinel tests; the reader test's partial read was `''`, the empty string behind the issue's `Expecting value: line 1 column 1 (char 0)`. The reader test alone, five runs in a row on the old code: 5 failed, each in under 2 seconds.

## After the fix

- `tests/unit/test_visual_gate_loop.py`: 16 passed.
- With the other test files that touch the sentinel or the gate (`test_gate_escalation.py`, `test_visual_gate_loud_failure_4635.py`, `test_gate_opens_browser.py`, `test_operator_wait_output.py`, `test_visual_gate_live_resume.py`, `test_speedrun_roll_loud_failure_4109.py`): 118 passed.
- Under load (requirement 1): the file run ten times in a row, about 16:41 to 16:43 US Central, while full-suite run 1 below and another repository's full suite ran on the same machine: 10 of 10 runs `16 passed`, each in 7.78s to 8.37s.

## Lint

`poetry run ruff check .`: 1737 findings on origin/main and 1737 on the branch, so the repository-wide run does not pass either way (tracked in #3804 and #4671). The two changed files carry 6 findings (3 `UP017` in `bundle.py`; `PLW1510`, `RUF100` and `SIM222` in the test file), the same 6 as origin/main's copies, none on a changed line.

## Full suite

`poetry run pytest -q -p no:cacheprovider` on 8d2cfcf9 (the fix and its tests), US Central, 2026-12-17:

- Run 1, about 16:41 to 16:56: `18495 passed, 66 skipped, 107 deselected, 6 xfailed, 39 warnings in 861.74s`, exit code 0.
- Run 2: `18495 passed, 66 skipped, 107 deselected, 6 xfailed, 39 warnings in 797.87s`, exit code 0.
- Run 3: `18495 passed, 66 skipped, 107 deselected, 6 xfailed, 39 warnings in 832.31s`, exit code 0.
- Run 4: `18495 passed, 66 skipped, 107 deselected, 6 xfailed, 39 warnings in 676.34s`, exit code 0.
- Run 5: `18495 passed, 66 skipped, 107 deselected, 6 xfailed, 39 warnings in 816.81s`, exit code 0.

Five of five full-suite runs passed, so `wait_pass_rate` is 100% (requirement 1). Output is in `data/full-suite-5121-run1.txt` to `run5.txt`.
