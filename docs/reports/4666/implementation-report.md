# Implementation Report: Issues #4666, #4658, #4657, #4651, #4649, #4660, and #4656

## Summary

Fixed all 33 Standard 0034 (ADR 0236) loud-failure sweep sites across seven audit tools in `tools/`, added unit tests injecting each failure and asserting the raise/non-zero exit and `operator_alerts` delivery, updated two existing unit tests that depended on pre-0034 behavior (`test_routing_policy.py` checking stdout instead of stderr on strict drift; `test_audit_tracked_log_writers.py` using an uninitialized `.git` directory), and updated the sweep ledger (`docs/audits/0908-loud-failure-sweep-ledger.md`).

## Changes

- **`tools/banned_command_sweep.py` (`#4666`, 3 sites):**
  - `:88` `scan_file()` logs `ERROR` and raises `OSError` instead of warning and skipping unreadable files.
  - `:161` missing `--root` alerts the operator before exiting `2`.
  - `:176` entry-point handler catches unhandled exceptions, logs `ERROR`, calls `alert_operator()`, and exits `2`.
- **`tools/audit_loud_failure.py` (`#4658`, 4 sites):**
  - `:41`, `:47` entry-point handler catches `git ls-files` and missing/corrupt baseline failures, logs `ERROR`, calls `alert_operator()`, and exits `1`.
  - `:64` `--write-baseline` refusal on new sites writes `ERROR` to stderr and calls `alert_operator()`.
  - `:85` `--check` failure on new/stale sites writes `ERROR` to stderr and calls `alert_operator()`.
- **`tools/audit_halt_sites.py` (`#4657`, 3 sites):**
  - `:86` unreadable baseline in `denominator_drift()` logs `ERROR`, calls `alert_operator()`, and raises instead of falling back to `stated = None`.
  - `:234` `--check` now fails with `ERROR` and alert when `coverage.files_unparseable` is non-empty.
  - `:264` `--check` failures and strict drift write `ERROR` to stderr and call `alert_operator()`, plus entry-point exception handler.
- **`tools/audit_fail_open.py` (`#4651`, 7 sites):**
  - `:89`, `:93` `load_baseline()` raises `FileNotFoundError` / `ValueError` / `TypeError` instead of returning `set()`.
  - `:151` `--check` fails with `ERROR` on stderr and calls `alert_operator()` when `coverage.files_unparseable` is non-empty.
  - `:262` `denominator_drift()` raises `RuntimeError` with the read/parse error instead of silently returning `stated = None`.
  - `:317`, `:324` strict denominator drift and new-site failures write `ERROR` to stderr and call `alert_operator()`.
  - `:350` entry-point handler catches unhandled exceptions, logs `ERROR`, calls `alert_operator()`, and exits `1`.
- **`tools/audit_default_arg_patches.py` (`#4649`, 5 sites):**
  - `:156` `patched_names()` raises `OSError` naming unreadable test files.
  - `:195`, `:245` `scan_sources()` and `audit()` raise `FileNotFoundError` when configured directories are missing.
  - `:200` `scan_sources()` raises `RuntimeError` naming unparseable source modules.
  - `:321` entry-point handler catches unhandled exceptions, logs `ERROR`, calls `alert_operator()`, and exits `1`.
- **`tools/audit_tracked_log_writers.py` (`#4660`, 5 sites):**
  - `:133` `find_path_constants()` raises `OSError` naming unreadable source files.
  - `:171`, `:173` `tracked_paths()` raises `RuntimeError` on `git ls-files` spawn failures and non-zero exits (with returncode and stderr).
  - `:224` missing `.git` root calls `alert_operator()` before exiting `1`.
  - `:252` entry-point handler catches unhandled exceptions, logs `ERROR`, calls `alert_operator()`, and exits `1`.
- **`tools/audit_gitignore_drift.py` (`#4656`, 6 sites):**
  - `:94` `git()` returns stderr and logs `ERROR` to stderr on non-OK exit codes.
  - `:116` `is_dirty()` raises `RuntimeError` when `git status` fails.
  - `:127` `ignores_data_g()` distinguishes exit codes `0`/`1` and raises `RuntimeError` on other exit codes (e.g. `128`).
  - `:171` missing root calls `alert_operator()` before exiting `2`.
  - `:180` `audit_repo()` propagates `.gitignore` read errors and git errors to `main()`, which logs `ERROR`, alerts, and exits `1`.
  - `:233` entry-point handler catches unhandled exceptions (e.g. backfill write failures), logs `ERROR`, calls `alert_operator()`, and exits `1`.
- **`tests/unit/test_audit_tools_loud_failure_4666.py` (new):** 33 regression tests (one per site).
- **`tests/unit/test_routing_policy.py` & `tests/unit/test_audit_tracked_log_writers.py`:** Updated strict-drift stderr assertion (`#4657`) and initialized real git repo in `test_audit_absolute_path_not_bug` (`#4660`).
- **`docs/audits/0908-loud-failure-sweep-ledger.md`:** Marked all 33 rows `FIXED` naming each issue and test.
