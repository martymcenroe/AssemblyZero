# Implementation report: issues 3066, 3073 and 3086 (batch D44)

Base: origin/main `6c88d9d5` (the order was read at `a56a961c`; batches D41 and D42 merged since and touched none of this batch's files, so every line range in the order held at the base). Worktree `../AssemblyZero-3066`, branch `3066-d44-n5-n8-playwright-last-attempt-lessons-number-non-pytest-stagnation`. Full unit suite: SUITE_PENDING.

## #3066: a Playwright test is counted once, by its last attempt

`assemblyzero/workflows/testing/runners/playwright_runner.py`, `_count_suite`: the inner loop over every entry of a test's `results` array is replaced. The test's `results` is read once; when it is empty the test is one error and the loop moves on; otherwise the status of the last entry, `results[-1]`, goes through the unchanged status chain (passed or expected, failed or unexpected, skipped, the explicit `timedOut` branch and the unknown-status error). The recursion into nested suites is unchanged, and so is the `try` in `parse_results` that turns a `TypeError` or `AttributeError` into a `RunnerError`. The `parse_results` docstring gains one paragraph: a test's outcome is its last attempt.

Default, named: an empty `results` array counts as one error and prints nothing. It reaches the green phase through the `errors` count `parse_results` returns. No new print and no `raise`: a raise would halt a whole run on one odd test, and the file already raises for an unreadable report.

The fixture `tests/fixtures/playwright_json_report.json` gives each of its four tests one `results` entry, the skipped test included (status `skipped`), so it reads as before. Whether a real Playwright run leaves a skipped test's `results` empty was not observed; if it does, this change counts that test as an error, as the issue asks for the empty case.

Not measured (the issue says so): whether a target repository configures retries.

## #3073: the lessons file takes the audit directory's next number

`assemblyzero/workflows/testing/templates/lessons.py`: the import at line 12 gains `next_file_number`, and the count over `*-lessons-learned.md` becomes `file_num = next_file_number(audit_dir) if audit_dir.is_dir() else 1`. The number is now the directory's shared sequence, the one `completeness_gate.py`, `e2e_validation.py`, `finalize.py` and `orchestrator.py` use, so deleting a file can no longer make the next run overwrite a survivor, and a lessons file no longer shares a numeric prefix with another node's file. Nothing else in the function changed; `nodes/document.py` was not edited (it creates the directory before it calls the generator).

Default, named: the guard is `is_dir()`, not the issue's `exists()`. Since ADR 0236 `next_file_number` raises `FileNotFoundError` on a path that is not a directory, so the guard matches the helper's own test and the helper's raise is never reached from here. A missing directory keeps today's behaviour: the number is 1 and `write_text` fails where it failed before. No `raise`, no `except` and no halting `return` was added. The issue's second form, a per-kind sequence over lessons files only, was not built.

Not measured (the issue says so): whether a lessons file was ever overwritten in a real run.

## #3086

In progress.

## Departures from the order

In progress.
