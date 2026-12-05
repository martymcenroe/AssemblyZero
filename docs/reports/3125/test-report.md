# Test report: batch D59 (issues 3125, 3126, 3127, 3128)

Every new test drives real code over real files in `tmp_path`: the real
`sweep` and `classify_line`, and the real backfill parsers and `main` in
process. Logs are in `data/scratch-2026-12-04-d59/` in the primary checkout.

Full unit suite: SUITE_PENDING.

## Before the fix

The four new files run against the untouched code (`before-fix.txt`): 73
failed, 30 passed. One case the order expected to fail passed there, because
argparse already refuses an unknown `--apply` with exit 2; it now also asserts
argparse's mutual-exclusion message, and the rerun of that file against the
untouched code (`before-fix-3127-rerun.txt`) gave 7 failed, 1 passed. Together:
74 failed, 29 passed before the fix.

DRAFT_TABLES
