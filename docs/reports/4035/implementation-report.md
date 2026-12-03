# Implementation Report — CLI & Scorecard Tools Loud-Failure Batch (#4035, #4047, #4081, #4112)

## Scope

Fixes all 27 Standard 0034 loud-failure sweep-ledger sites across four CLI/reporting tools:

| Issue | Tool | Ledger Sites | Summary of Changes |
|---|---|---|---|
| `#4035` | `tools/compare_profiles.py` | 7 (`:94`, `:102`, `:103`, `:114`, `:121`, `:131`, `:279`) | Raise on missing/unreadable JSONL files, malformed JSONL lines (naming `path:lineno`), unparseable timestamps, and unreadable answer-key audits; remove withdrawn fail-open comment; emit `ERROR:` naming the call row when a review response is not valid JSON; wrap `main()` in an alerting handler returning 1. |
| `#4047` | `tools/enable_wikis.py` | 5 (`:57`, `:63`, `:70`, `:78`, `:119`) | Catch `gh repo list` `CalledProcessError` logging stderr at `ERROR:` and alerting before re-raising; validate tab-delimited `gh` output lines raising `ValueError` with the offending line; catch per-repo network errors (`requests.RequestException`) and non-200 PATCH responses logging `ERROR:` to stderr, continuing fleet summary, calling `alert_operator`, and exiting 1. |
| `#4081` | `tools/model_scorecard.py` | 9 (`:45`, `:56`, `:98`, `:105`, `:108`, `:146`, `:155`, `:238`, `:309`) | Raise `ValueError` on unknown models instead of using invented default pricing; mark unmeasured token entries (`measured=False`) when `raw_response` carries no token counts; raise `FileNotFoundError` when review logs directory or workflow audit file is missing; raise `ValueError` naming file and line on malformed JSONL or missing timestamps; return exit 1 with `ERROR:` and `alert_operator` when no data is found or on any unhandled exception. |
| `#4112` | `tools/test-gate.py` | 6 (`:57`, `:116`, `:123`, `:141`, `:178`, `:200`) | Call `alert_operator` on bad CLI arguments, missing audit blocks, unaudited skips, and unverified critical skips; confirm pytest emitted a recognizable summary line before concluding zero skips; log skip-gate bypasses at `ERROR:` to stderr and alert operator on every bypass. |

## Tests

- Added 27 regression tests in `tests/unit/test_cli_tools_loud_failure_4035.py` (one per sweep-ledger site across all four issues).
- Updated affected assertions in `tests/unit/test_profile_bench.py`, `tests/unit/test_model_scorecard.py`, and `tests/unit/test_gate/test_integration.py`.
- Updated `docs/audits/0908-loud-failure-sweep-ledger.md` marking all 27 rows `FIXED`.
