# Test report: batch D50 (issue 3166)

Every new test drives the real functions of `tools/fix_branch_protections.py`
against fakes installed by one autouse fixture: a fake `gh` executable (a real
child process) on a `PATH` that holds only its folder, a local
`ThreadingHTTPServer` on `127.0.0.1` in place of `GH_API` that records each PUT
and PATCH, a fake `classic_pat_session`, `HOME` pointed at an empty folder, and
`AUDIT_DIR` pointed at a fresh folder under `tmp_path`, which `write_report`
writes into for real. Repo names are invented (`repo-a` to `repo-d`). No test
reaches live GitHub, the network, a real repository, the real home folder,
any credential or the real `docs/audits/github-protection/` folder. Neither
the fix tool nor the audit tool was run. Logs are in
`data/scratch-2026-12-04-d50/` in the primary checkout.

Full unit suite: 17806 passed, 66 skipped, 7 deselected, 6 xfailed, 0 failed,
exit 0, in 785.79s, run in the worktree after the rebase onto origin/main
`698e7bd7` (`full-suite.txt`).

## New test file

`tests/unit/test_fix_branch_protections_audit_targets_3166.py`

| Order item | Tests | Before the fix | After (passed) |
|------------|------:|----------------|---------------:|
| (a) newest audit-mode report, by name | 2 | 2 failed (no such function) | 2 |
| (b) none found raises naming the folder; `main([])` fails first | 3 | 3 failed | 3 |
| (c) parses `format_report`'s own output; duplicates, empty | 2 | 2 failed (no such function) | 2 |
| (d) refusals through `main`, dry run and `--apply` | 15 | 6 logged failed (argparse exit 2); 9 added later, see the implementation report's departure 4 | 15 |
| (e) dry run prints date and age, acts on the report's repos | 1 | 1 failed (argparse exit 2) | 1 |
| (f) `main([])` names the newest audit-mode report | 1 | 1 failed | 1 |
| (g) `--apply` PUTs and PATCHes exactly the report's repos, saves one `fix-*.md` | 1 | 1 failed (argparse exit 2) | 1 |
| (h) the literal lists are gone | 2 | 2 failed | 2 |
| total | 27 | 18 of 18 failed (`test-first-3166.txt`) | 27 |

## Existing tests run with them

| File | Tests | After (passed) | Change |
|------|------:|---------------:|--------|
| `tests/unit/test_fix_branch_protections_3163_3164_3165.py` | 22 | 22 | setup only: the autouse fixture's two list lines became one `AUDIT_DIR` line, with a helper writing the saved report |
| `tests/unit/test_utility_tools_loud_failure_4085.py` | 38 | 38 | setup only: sites 4, 5 and 6 set `AUDIT_DIR` in place of the two lists, with a helper writing the saved report |
| `tests/unit/test_branch_protection_strict_3222.py` | 8 | 8 | none |

All four files together: 95 passed (`test-after-3166.txt`).

## Audit tests and ruff

- The three audit tests: 108 passed (`audit-tests-3166.txt`).
- `ruff check`: all checks passed on the touched files and the new test
  (`ruff-after.txt`) and on origin/main's copies (`ruff-base.txt`).

## Not tested

A report written by a live audit run: test (c) uses the audit's own
`format_report` over invented records, which needs no PAT.
