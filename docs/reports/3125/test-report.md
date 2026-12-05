# Test report: batch D59 (issues 3125, 3126, 3127, 3128)

Every new test drives real code over real files in `tmp_path`: the real
`sweep` and `classify_line`, and the real backfill parsers and `main` in
process. Logs are in `data/scratch-2026-12-04-d59/` in the primary checkout.

Full unit suite: 17999 passed, 66 skipped, 7 deselected, 6 xfailed, 0 failed, on head `f8e7174c` rebased onto origin/main `f5f381fd`, rootdir the worktree (`full-suite.txt`).

## Before the fix

The four new files run against the untouched code (`before-fix.txt`): 73
failed, 30 passed. One case the order expected to fail passed there, because
argparse already refuses an unknown `--apply` with exit 2; it now also asserts
argparse's mutual-exclusion message, and the rerun of that file against the
untouched code (`before-fix-3127-rerun.txt`) gave 7 failed, 1 passed. Together:
74 failed, 29 passed before the fix.

| File | Order items | Tests | Before the fix | After |
|------|-------------|------:|----------------|------:|
| `test_banned_command_sweep_rows_3125.py` | (a) 27 row lines, (b) 6 clean lines, (c) 18 must-not lines, (d) 27 guard lines, (e) names | 79 | 59 failed, 20 passed ((c) and `-fd`, `-fdx`) | 79 passed |
| `test_banned_command_sweep_markers_3126.py` | (f) 3, (g) 1, (h) 7 plus 1 pinning each (h) line is a hit | 12 | 4 failed, 8 passed ((h)) | 12 passed |
| `test_backfill_telemetry_preview_and_keys_3127.py` | (i) 1, (j) 3, (k) 3, (l) 1 | 8 | 7 failed, 1 passed (`--dry-run` previews) | 8 passed |
| `test_backfill_telemetry_missing_timestamp_3128.py` | (m) 2, (n) 1, (o) 1 | 4 | 4 failed | 4 passed |

The parametrized ids are neutral (`row01`, `clean01`, `nomatch01`,
`guard01`, `weak01`, `marker01`, `absent01`, `empty01`). Row (a) adds one
line beyond the order's table, `git restore --staged --worktree src/app.py`
(implementation report, departure 6). No must-match line hit two names.

## Existing tests, run unchanged (p)

`tests/unit/test_banned_command_sweep.py`,
`tests/unit/test_audit_tools_loud_failure_4666.py`,
`tests/unit/test_projects_roots_conversion_4774.py`,
`tests/unit/test_backfill_tools_loud_failure_4662.py` (with its two changed
lines), `tests/unit/test_path_constants_absolute.py` and
`tests/unit/test_cwd_independence_4279.py`, whole files, with the four new
files: 220 passed (`targeted.txt`). Audit tests
(`test_fail_open_audit.py`, `test_gate_registry.py`,
`test_audit_gate_hygiene_4248.py`): 108 passed (`audits.txt`).

## What is patched

The sweep tests patch nothing. The backfill tests replace
`_get_dynamo_client` with a recorder and the emitter's `detect_github_user`
(it runs `gh auth status`, which reaches GitHub), and set `HOME` to a folder
in `tmp_path`; (i) and (j) stub the three parsers as the 4662 file's 501-504
does; (l) and (o) write the usage log at the path the backfill passes to its
real parser. The autouse `operator_alerts` fixture records alerts; nothing is
sent.
