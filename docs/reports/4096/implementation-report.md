# Implementation Report: Loud Failure for Standalone Audit Runner & Shell Scripts (#4096, #4102, #4661, #4667)

## Summary

Fixed 30 Standard 0034 (ADR 0236) loud-failure sweep sites across `tools/run_audit.py` and three bash scripts (`tools/secret-inventory.sh`, `tools/auth-preflight.sh`, `tools/batch-workflow.sh`), and added `tools/emit_alert.py` as a shared CLI bridge so bash tools invoke `assemblyzero.core.alert.alert_operator`.

## Issues and Sites Resolved

1. **#4096 — `tools/run_audit.py` (19 sites):**
   - `:130` Unreadable command file in audit 0832 emits stderr `ERROR:`, alerts operator, and marks `ERROR` (causing non-zero exit).
   - `:173`, `:182` `git worktree list` spawn/exit failures emit stderr `ERROR:`, alert operator, and mark `ERROR`.
   - `:195` Empty `git worktree list` output emits stderr `ERROR:`, alerts operator, and raises `RuntimeError` with context rather than `IndexError`.
   - `:223`, `:238` Non-zero or timed-out `git status` in a worktree emits stderr `ERROR:`, alerts operator, and marks `ERROR` instead of reading clean/skipping.
   - `:271`, `:277` Unreadable `.gitignore` or parent `.gitignore` emits stderr `ERROR:`, alerts operator, and marks `ERROR`.
   - `:317`, `:328` `git ls-files` non-zero or spawn failure emits stderr `ERROR:`, alerts operator, and marks `ERROR`.
   - `:360` Unreadable `README.md` emits stderr `ERROR:`, alerts operator, and marks `ERROR`.
   - `:445` Unreadable markdown file in audit 0838 emits stderr `ERROR:`, alerts operator, and marks `ERROR` instead of skipping.
   - `:508`, `:521` Unreadable or unparseable `docs/0003-file-inventory.md` emits stderr `ERROR:`, alerts operator, and marks `ERROR` instead of non-failing `WARN`.
   - `:777`, `:801`, `:840`, `:843` Missing repo path, crashed audit check, critical findings (exit 2), and failed audits (exit 1) all emit stderr `ERROR:` and call `alert_operator`.
   - `:852` Added `_cli_entry()` unhandled-exception handler alerting operator and returning 1.
2. **#4102 — `tools/secret-inventory.sh` (3 sites):**
   - `:84` `check_gitignored` distinguishes `git check-ignore` exit `1` (not ignored) from exit `>1` (real error -> stderr `ERROR:`, alert, exit 1).
   - `:106` Captures `find` stderr and exit status explicitly; aborts with stderr `ERROR:`, alert, and exit 1 on failure.
   - `:140` Captures `grep` stderr and exit status explicitly; treats exit `>1` as failure with stderr `ERROR:`, alert, and exit 1.
3. **#4661 — `tools/auth-preflight.sh` (2 sites):**
   - `:15` Captures `claude auth status` combined output and exit code, writing retry errors with cause to stderr.
   - `:14` Exits 1 with stderr `ERROR:` and operator alert if all 3 attempts fail rather than executing a login shell.
4. **#4667 — `tools/batch-workflow.sh` (6 sites):**
   - `:73` `log_error` writes `ERROR:` to stderr and invokes `_alert_operator`.
   - `:91` Invalid issue arguments fail immediately with `log_error` and exit 1 instead of warning and continuing.
   - `:167` Failed workflow runs emit `FAILURE DETAILS` banner to stderr and alert via `log_error` (also replaced `((PASSED++))`/`((FAILED++))` with `set -e`-safe arithmetic).
   - `:315` `git remote get-url origin` errors or non-GitHub URLs fail loudly with stderr `ERROR:`, alert, and exit 1.
   - `:332` `gh issue list` captures stderr, reports failures loudly with alert and exit 1, and refuses truncated 100-issue lists.
   - `:373` Log-directory listing/rotation tolerates empty/no-match timestamp grep cleanly (`rc=1`) while failing loudly on real `ls` or `grep` (`rc>1`) errors.
5. **Shared CLI Bridge — `tools/emit_alert.py`:**
   - Thin CLI wrapper delegating `--what`/`--where`/`--cause`/`--consequence`/`--repo`/`--issue` to `assemblyzero.core.alert.alert_operator`.

## Regression Suite

Added `tests/unit/test_audit_and_scripts_loud_failure_4096.py` covering `emit_alert.py` and all 30 sweep sites.
