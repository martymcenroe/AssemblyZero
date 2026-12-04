# Test report: gate and analyzer tools (issues 3193, 3250, 3251, 3253, 3257)

## New tests

All use real files in pytest's tmp_path. The gate tests run a real pytest child process through the gate's own `run_pytest` and `main`. The wait_for_pr tests put a real `gh` stand-in script first on PATH. The mining tests run the tool as a child process. None of them reach GitHub or another repository.

- `tests/unit/test_gate/test_skip_audit_3250_3251.py`: 11 tests. They cover one record per skip in the progress, classic and count styles; summary-filled line numbers and the full reason; the gate passing a repo audited by node id; a lapsed entry leaving its skip unaudited; current and undated entries still auditing; the last-day rule; an unreadable date refusing the block; and the gate failing on a lapsed audit.
- `tests/unit/test_atomic_write_template_3253.py`: 3 tests. They cover a failed write leaving the template whole, the new content arriving by rename (the inode changes), and the permission bits being kept.
- `tests/unit/test_wait_for_pr_timeout_3257.py`: 3 tests. They cover a hung gh ending at the bound with exit 4, `fetch` killing a call past its timeout, and an answering gh still giving its verdict.
- `tests/unit/test_mine_low_coverage_3193.py`: 3 tests. They cover verdicts below the threshold forming `low_coverage`, a single threshold argument shared by the pattern and the distribution block, and a verdict counted once when its prose and its coverage figure agree.

## Fails without the change

The five production files were stashed by name to restore their origin/main versions, and the new files were run against them: 15 failed and 4 passed. The 4 that passed are the regression guards: permission bits, an answering gh, counted once, and current and undated entries. Every test written for a requirement failed. The stash was then applied, checked against the working tree, and dropped.

## Targeted runs on the branch

The new tests, `tests/unit/test_gate/`, `test_pr_poll.py`, `test_helpers_loud_failure_4113.py`, `test_mine_verdict_patterns.py`, `test_verdict_analyzer_template_updater.py`, and the three audit tests (`test_fail_open_audit.py`, `test_gate_registry.py`, `test_audit_gate_hygiene_4248.py`): 287 passed, 0 failed.

## Lint

`ruff check` on the 12 touched files gives 2 findings, both RUF100 in `tests/unit/test_pr_poll.py` lines 24 and 26. The same 2 appear on origin/main, so the change adds none.

## Full unit suite

`PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q`, run once on the branch at commit 07290014: 16859 passed, 0 failed, 66 skipped, 7 deselected, 15 xfailed, in 644.49s.
