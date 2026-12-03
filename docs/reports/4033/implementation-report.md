# Implementation Report: Loud Failure for Analytics & Lint Tools (#4033, #4034, #4045, #4060, #4075, #4079, #4080, #4086, #4087)

## Summary

Fixed 34 Standard 0034 (ADR 0236) loud-failure sweep sites across 9 analytics, telemetry, and lint CLI tools in `tools/`, dropping the parser-visible loud-failure baseline by 1 (`tools/collect_cross_project_metrics.py::main::swallowed_handler::1`).

## Issues and Sites Resolved

1. **#4033 — `tools/collect-cross-project-metrics.py` (6 sites):**
   - `:106` `ConfigError` logs `ERROR:`, alerts operator, returns 2.
   - `:113` Empty GitHub token env var logs `ERROR:`, alerts operator, aborts with exit 2.
   - `:145` Per-repo `CollectionError` logs `ERROR:` and alerts operator.
   - `:151` Complete failure logs `ERROR:`, alerts operator, returns 2.
   - `:189` Partial failure refuses to write snapshot/markdown output, logs `ERROR:`, alerts operator, returns 1.
   - `:194` Added `_cli_entry()` unhandled-exception handler alerting operator and returning 1.
2. **#4034 — `tools/collect_cross_project_metrics.py` (4 sites, -1 baseline):**
   - `:67` Config load failure logs `ERROR:`, alerts operator, returns 2.
   - `:124` Per-repo exception logs via `logger.exception`, alerts operator directly in handler (clears baselined `swallowed_handler`), and prevents partial aggregate output before returning 1.
   - `:132` All-repos failure logs `ERROR:`, alerts operator, returns 2.
   - `:148` Output write `OSError` logs `ERROR:`, alerts operator, returns 2; added `_cli_entry()` handler.
3. **#4045 — `tools/derive_stage_nominals.py` (4 sites):**
   - `:75` Unreadable run log alerts operator and raises `RuntimeError` naming the log instead of skipping.
   - `:110` Missing runs dir prints `ERROR:` to stderr, alerts operator, returns 2.
   - `:115` No passed-stage rows prints `ERROR:` to stderr, alerts operator, returns 1.
   - `:149` Added `_cli_entry()` unhandled-exception handler alerting operator and returning 1.
4. **#4060 — `tools/harvest_reviewer_idioms.py` (4 sites):**
   - `:44` Missing gate-agreement corpus alerts operator and raises `FileNotFoundError`.
   - `:67` Missing lineage directory prints `ERROR:` to stderr, alerts operator, returns 2.
   - `:72` Missing readiness verdicts prints `ERROR:` to stderr, alerts operator, returns 2.
   - `:81` Unreadable verdict file alerts operator and raises `RuntimeError` naming the file; added `_cli_entry()`.
5. **#4075 — `tools/lint_per_repo_claude_md.py` (5 sites):**
   - `:200` Unreadable/corrupt marker config alerts operator and raises `RuntimeError` instead of returning `None`.
   - `:272` `read_claude_md_text(..., source="origin-main")` separates absent ref/path (`None` / `MISSING`) from real git failures (alerts operator and raises `RuntimeError` with stderr).
   - `:643` Missing projects root alerts operator alongside `ERROR:` and exit 1.
   - `:649` Missing allowlist alerts operator alongside `ERROR:` and exit 1.
   - `:670` Added `_cli_entry()` unhandled-exception handler alerting operator and returning 1.
6. **#4079 — `tools/mine_quality_patterns.py` (3 sites):**
   - `:164` Schema mismatch `KeyError` caught in `main()`, prints `ERROR:` to stderr, alerts operator, returns 1.
   - `:344` Missing telemetry DB prints `ERROR:` prefix, alerts operator, returns 1.
   - `:347` Corrupt DB `sqlite3.DatabaseError` prints `ERROR:` prefix, alerts operator, returns 1; added `_cli_entry()`.
7. **#4080 — `tools/mine_verdict_patterns.py` (4 sites):**
   - `:54` Unreadable verdict file alerts operator and raises `RuntimeError` (caught in `main()` to print `ERROR:` and exit 1).
   - `:64` Missing verdict line alerts operator and raises `ValueError` naming the file rather than defaulting to `UNKNOWN` (also added support for all legitimate tracked verdict formats and restricted glob to `*/*-verdict.md` so non-verdict prompt/response files are excluded).
   - `:375` Missing lineage directory prints `ERROR:` to stderr, alerts operator, returns 1.
   - `:381` Empty verdict set prints `ERROR:` to stderr, alerts operator, returns 1; added `_cli_entry()`.
8. **#4086 — `tools/prompt_failure_report.py` (2 sites):**
   - `:15` Updated module docstring exit-code policy to document exit 1 on missing/unreadable telemetry file.
   - `:54` Missing telemetry file prints `ERROR:` to stderr, alerts operator, and exits 1; added `_cli_entry()`.
9. **#4087 — `tools/prompt_revision_rank.py` (2 sites):**
   - `:56` Missing or unreadable telemetry file prints `ERROR:` to stderr, alerts operator, and exits 1 while an existing empty file continues to exit 0.
   - `:80` Added `_cli_entry()` unhandled-exception handler alerting operator and returning 1.

## Legacy Test Updates

- `tests/unit/test_lint_per_repo_claude_md.py::test_origin_main_source_missing_when_no_origin_ref`: initializes a real git repo (`git init -q -b main`) matching its docstring ("when origin/main ref doesn't exist") instead of an empty `.git/` directory.
- `tests/unit/test_mine_verdict_patterns.py::TestParseVerdictFile::test_raises_on_missing_file`: updated from asserting silent `None` return to asserting `RuntimeError` + alert.
- `tests/unit/test_prompt_telemetry.py::test_report_tool_on_a_repo_with_no_telemetry_fails_loudly`: updated from exit 0 to exit 1 + stderr `ERROR:` + alert.
- `tests/unit/test_prompt_revision_rank.py::test_missing_telemetry_file_fails_loudly`: updated from exit 0 to exit 1 + stderr `ERROR:` + alert.

## Regression Suite

Added `tests/unit/test_analytics_tools_loud_failure_4033.py` with 34 tests (one per sweep site).
