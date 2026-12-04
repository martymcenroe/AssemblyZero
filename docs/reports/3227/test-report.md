# Test report: honest audit runner and live viewer (issues 3227, 3229, 3230, 3280)

## New tests

`tests/unit/test_audit_tools_honesty_3227.py`, 10 tests. They use real files, real git (`git init` in tmp_path) and real child processes. The child runs of `tools/run_audit.py` get their own home directory in tmp_path, so their telemetry is buffered there and read back. gh finds no login there and so never reaches GitHub.

- 3227, 2 tests: a git repository whose parent folder's `.gitignore` holds `.env` while its own lacks it fails with exactly `Missing security pattern: .env`. A repository whose own file holds all five patterns passes.
- 3229, 3 tests, child process: a skipped audit plus a warning exits 3, prints `2 audit(s): 0 passed, 0 failed, 1 warned, 1 skipped, 0 errored.`, prints `NOT VERIFIED` and never `All audits passed`, and shows the skipped audit as `Not run: ...` in the table. A warning alone exits 0 without claiming all passed. A clean run still says `All audits passed.`
- 3230, 2 tests: a child run with `--repo .../audited-target` buffers exactly `tool.start` then `tool.complete`, both with repo `audited-target`, and `tool.complete` carries `duration_ms`. An ordinary directory given as `--repo` (with `GIT_CEILING_DIRECTORIES` so that git cannot find a repository above it) exits 1, names the path on stderr and alerts once.
- 3280, 3 tests: a complete entry followed by half an entry prints the first, returns the byte offset of the second's start (the first entry holds non-ASCII text, so the offset is in bytes), and prints the second once it is completed. The polling viewer, fed a line in two halves, prints the entry and stops cleanly with no ERROR. A corrupt third line read from the end of line 2 raises naming `line 3`.

## Changed tests

`tests/unit/test_audit_and_scripts_loud_failure_4096.py`:

- `test_site_277_parent_gitignore_is_never_read` replaces the test of the removed parent read. A directory named `.gitignore` in the parent folder, which cannot be read as a file, leaves the verdict at PASS with no ERROR line and no alert.
- The three tests that call `main()` (sites 801, 840 and 843) now `git init` their tmp_path, because `main` refuses a target that is not a git work tree.

## Fails without the change

`tools/run_audit.py` and `tools/view_audit.py` were stashed by name, which restored their origin/main versions, and the new file and the 4096 file were run: 10 failed and 29 passed. The 10 were all 10 new tests and the rewritten site 277 test. The telemetry test failed with `['tool.start']` against the expected `['tool.start', 'tool.complete']`. The stash was then applied, its diff stat compared with the one taken before, and dropped.

## Targeted runs on the branch

- The new file, the 4096 file, `test_run_audit.py`, `test_reporting_tools_loud_failure_4128.py` and `test_audit_gate_hygiene_4248.py`: 116 passed.
- `test_fail_open_audit.py`, `test_gate_registry.py`, `test_audit_gate_hygiene_4248.py` and `test_loud_failure_check.py`: 126 passed.

## Full unit suite

`PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q`: 16878 passed, 66 skipped, 7 deselected, 15 xfailed, 0 failed, in 554 seconds.

## Lint

`ruff check` on the 4 touched code files gives no findings, the same as those files on origin/main.
