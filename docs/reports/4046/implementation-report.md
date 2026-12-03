# Implementation Report — Ops Tools Loud Failure Batch

Issues: #4046, #4082, #4103, #4104

## Summary

Fixed all 33 Standard 0034 (ADR 0236) loud-failure sites across four operations tools:

1. **`tools/enable_dependabot.py` (#4046, 12 sites):**
   - Emit `ERROR:` on `stderr` and call `alert.alert_operator(...)` on every failed GET/PATCH/PUT HTTP response or `requests.RequestException`.
   - Stop a repo's remaining API mutations immediately when PATCH (`:146`, `:151`) or PUT `vulnerability-alerts` (`:169`, `:172`) fails rather than continuing to subsequent toggles.
   - Alert and log `ERROR:` on `stderr` for `gh repo list` failures (`:219`), invalid `--repo` arguments (`:278`), per-repo error summaries (`:300`), and unhandled entry-point exceptions (`:310`).
2. **`tools/modernize_dependencies.py` (#4082, 7 sites):**
   - Raise `ModernizationError` with `stderr` `ERROR:` and `alert.alert_operator(...)` when `poetry show --outdated` fails (`:45`), rollback `poetry install` fails (`:101`), or `git add` fails (`:150`).
   - Log `ERROR:` on `stderr` and alert when `poetry add` fails (`:230`), tests fail after an update (`:245`), or `pyproject.toml` is missing (`:304`).
   - Treat failed `git commit` (`:259`) as a `commit_failed` failure (never counting it as updated), emit `stderr` `ERROR:` + alert, and stop further package updates so `main()` exits `1`.
3. **`tools/sentinel_migrate.py` (#4103, 8 sites):**
   - Catch missing audit CSV / unhandled entry-point exceptions in `main()` (`:71`), emit `stderr` `ERROR:`, alert, and exit `1`.
   - Refuse to synthesize default branch-protection values in `build_put_payload()` (`:166`): emit `stderr` `ERROR:`, alert, and raise `ValueError` when required GET fields are absent.
   - Emit `stderr` `ERROR:` and alert on GET failure (`:209`), unexpected protection shape (`:215`), non-green worker check (`:222`), PUT failure (`:239`), and post-PUT verification mismatch (`:246`).
   - Track failed/refused repo results in `main()` (`:271`), emit a summary `ERROR:` on `stderr`, alert, and return `1`.
4. **`tools/speedrun_archive.py` (#4104, 6 sites):**
   - Emit `stderr` `ERROR:` and alert on incomplete archive (`:97`), `RestoreRefused` (`:111`), restore `OSError`/`RuntimeError` including exception type (`:113`), `verify_archive` unreadable error (`:136`), and verification failure (`:159`).
   - Return exit code `1` with `stderr` `ERROR:` and alert when restoring from an archive marked incomplete (`:120`).

## Regression Tests

- Added `tests/unit/test_ops_tools_loud_failure_4046.py` with 33 dedicated regression tests (one per ledger site) using `operator_alerts`.
- Updated `tests/unit/tools/test_modernize_dependencies.py` for the new loud-failure behavior on `discover_outdated` failure and explicit `returncode=0` on the mocked `restore_lockfiles` roundtrip test.
