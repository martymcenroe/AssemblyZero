# Implementation report: #5121, the visual gate's pending sentinel is written by rename

## What the failure was

The issue's evidence carries two messages. The gate's is `TimeoutError: no feedback.json in .../round-001 after 30s`. The operator thread's is `Expecting value: line 1 column 1 (char 0)`, which is `json.loads("")`. The only `json.loads` in the test's operator thread reads `feedback-pending.json`, the sentinel the gate writes once the review server is up.

`assemblyzero/visual_gate/bundle.py::write_pending` wrote the sentinel with `Path.write_text`, which opens the file created or truncated and then writes it. A reader that polls `is_file()` and then reads can land between the two and read an empty file. Under the full suite's load the gate's thread was descheduled in that gap, the operator thread read `""`, raised, and died before it posted its answer; the gate then waited out its 30 seconds for a `feedback.json` nobody would write. The wait reported the failure; it did not cause it. Lengthening it would not have helped.

The same race is why `tools/speedrun_roll.py`'s announcer treats a first unreadable sentinel as "may be mid-write; retry next poll". `write_feedback` already wrote by temp file and rename for exactly this reason (its docstring and `read_feedback`'s say so); `write_pending` did not.

The thread's report also said `rounds on disk when it last looked: (none)` although round-001 was on disk: the list was recorded after the parse, so the failed parse skipped it.

## Changes

- `assemblyzero/visual_gate/bundle.py`: a helper `_replace_atomically(final, text)` writes `<name>.tmp` in the same folder and renames it over `final`. `write_pending` and `write_feedback` both use it, so a reader finds either file absent or complete. `write_feedback`'s temp name is unchanged (`feedback.json.tmp`).
- `tests/unit/test_visual_gate_loop.py`:
  - The `Submitter` diagnosis now states how long the operator thread ran (or has been running), and whether the review server had started: the gate writes the sentinel only after `serve_bundle` returns, so a sentinel seen on disk means the server was up, and the URL read from it is named. The rounds seen are recorded before the sentinel is parsed.
  - `TestThePendingSentinelIsNeverReadHalfWritten`: a deterministic check that a re-serve replaces the sentinel (new inode, no temp file left), and a reader thread polling beside 2,000 writes that must never read a partial sentinel.
  - `test_a_forced_timeout_names_how_long_the_thread_ran_and_that_the_server_started`: a real gate with a one-second wait and an answer the server refuses (Reject with no words, a 400), so the thread fails after the server started and the gate times out behind it; the message carries both facts and the `TimeoutError` stays attached as the cause.

The 30- and 60-second deadlines are unchanged: the evidence shows the thread's death, not the wait's length, as the defect.

## Not changed

`tools/speedrun_roll.py`'s retry of an unreadable sentinel stays; it is harmless now and still covers a sentinel written by an older copy of the gate.
