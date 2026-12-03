# Implementation Report — Backfill Tools Loud-Failure Batch (#4662, #4663, #4664, #4665)

## Scope

Fixes all 48 Standard 0034 loud-failure sweep-ledger sites across four backfill scripts:

| Issue | Tool | Ledger Sites | Summary of Changes |
|---|---|---|---|
| `#4662` | `tools/backfill_assemblyzero_flag.py` | 22 (`:104`, `:129`, `:156`, `:171`, `:179`, `:205`, `:224`, `:244`, `:251`, `:252`, `:253`, `:269`, `:279`, `:281`, `:290`, `:306`, `:310`, `:327`, `:330`, `:352`, `:364`, `:391`) | Raise on malformed/unreadable config JSON, missing Projects root, failed git status/rev-parse/remote queries, failed `gh api` polling, and empty `gh pr create` stdout; check return codes on pre-branch sync (`checkout`/`fetch`/`merge`), `git add`, commit-failure rollback steps, post-push checkout, and post-merge cleanup; classify safety precondition failures as `ERROR_UNSAFE`; log `ERROR:` to stderr and call `alert_operator` on unparseable PR numbers, missing requested `--repos`, per-repo `ERROR_*` outcomes, and unhandled CLI exceptions. |
| `#4663` | `tools/backfill_canonical_labels.py` | 7 (`:69`, `:76`, `:81`, `:94`, `:98`, `:137`, `:145`) | Raise `RuntimeError` when `gh repo list` hits `FLEET_REPO_LIMIT` (preventing silent truncation) or fails, and `ValueError` on invalid JSON for repo/label listings; preserve cause on unreadable repo labels; write `ERROR:` to stderr and call `alert_operator` on repo errors, label creation failures, and unhandled CLI failures. |
| `#4664` | `tools/backfill_issue_audit.py` | 7 (`:144`, `:224`, `:228`, `:560`, `:581`, `:643`, `:809`) | Raise `RuntimeError` with the real cause (`TimeoutExpired`, `FileNotFoundError`, `OSError`) when `gh auth status` cannot run; raise `RuntimeError`/`ValueError` on failed or invalid-JSON comment fetches; emit `ERROR:` to stderr and call `alert_operator` on comment fetch errors, audit-file write failures (stopping the run immediately), failed issue-list fetches (preventing false exit 0), unauthenticated `gh`, and unhandled CLI exceptions. |
| `#4665` | `tools/backfill_telemetry.py` | 12 (`:31`, `:40`, `:61`, `:74`, `:85`, `:108`, `:124`, `:135`, `:167`, `:210`, `:219`, `:228`) | Raise `FileNotFoundError` when any source log file/directory is missing and `ValueError` naming file and line number on malformed rows, corrupt JSON lines, or unparseable timestamps; log `ERROR:` to stderr, call `alert_operator`, and exit 1 on unavailable DynamoDB client, failed `put_item`, or any unhandled exception. |

## Tests

- Added 48 regression tests in `tests/unit/test_backfill_tools_loud_failure_4662.py` (one per sweep-ledger site across all four issues).
- Updated legacy silent-failure assertions in `tests/unit/test_backfill_assemblyzero_flag.py` and `tests/unit/test_backfill_canonical_labels.py`.
- Updated `docs/audits/0908-loud-failure-sweep-ledger.md` marking all 48 rows `FIXED` and regenerated `tests/fixtures/loud_failure_baseline.json` / `BASELINE_CEILING`.
