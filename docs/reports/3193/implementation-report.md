# Implementation report: gate and analyzer tools (issues 3193, 3250, 3251, 3253, 3257)

## 3193: tools/mine_verdict_patterns.py

`mine_patterns` has a third branch beside the `missing_tests` one: a verdict whose parsed `coverage_pct` is below `coverage_threshold` counts once as `low_coverage`. The threshold is `DEFAULT_COVERAGE_THRESHOLD = 95.0`, the literal the report already used; `format_report` and the new `--coverage-threshold` argument use the same value. As before, PASS verdicts are not mined. Whether 95 should follow the split default tracked in #3090 is left to that issue.

## 3250: tools/test_gate/parser.py

A real pytest run under `-ra` with `-v` showed that the issue's mechanism depends on the console style. Under `classic`, both formats matched, so every skip was recorded twice. Under the default progress style (and `count`), the per-test line ends in `[ 33%]`, which the inline pattern did not allow. Only the `file:line` summary record was kept, and the documented node-id audit entry could not match it. Either way, the gate refused a repo whose audit used node ids.

- The inline pattern now allows the progress suffix, class-based node ids (`::TestX::test_y`), and a reason that pytest shortened to `...` or left out.
- One record per skip. The inline (node id) record is kept. A summary line only fills in the line number and the full reason of the inline records it describes, matched on file path and reason, up to its `[N]` count. A summary line that no inline record accounts for, such as a module-level skip at collection, is kept as its own `file:line` record, so no skip is dropped.

## 3251: tools/test_gate/auditor.py

- `parse_audit_block` refuses an `Expires` value that is not an ISO date. It prints an error, alerts the operator and raises `ValueError`, which is how a malformed row is already handled.
- `validate_audit` takes an optional `today` (the local date by default). A skip whose matching entry has lapsed goes into `unaudited`, and its expiry date is printed on stderr. The date is the last day the justification is accepted. `validate_audit` still returns the same two lists, so `tools/test-gate.py` is unchanged.

## 3253: tools/verdict_analyzer/template_updater.py

`atomic_write_template` keeps the `.bak` copy. It writes the new content to `<file>.tmp` in the target's directory, fsyncs it, copies the target's permission bits, and calls `os.replace` to put it over the target. A failed write removes the temporary file, leaves the target untouched, and re-raises.

## 3257: tools/wait_for_pr.py

`fetch` takes a `timeout` and passes it to `subprocess.run`. A call that times out is killed, printed as an error, alerted, and returns `None`. `wait` gives each call the time left before the deadline (at least `MIN_CALL_SECONDS`, one second), so a hung `gh` ends at the bound and `main` exits 4. The issue's suggestion to return `{}` no longer fits: since #3785, `poll_verdict({})` raises, which would exit 1 instead of 4.

## Test-file adaptations

- `tests/unit/test_pr_poll.py` and `tests/unit/test_helpers_loud_failure_4113.py`: the `fetch` stand-ins now accept the `timeout` keyword.
- `tests/unit/test_gate/test_auditor.py`: two matching tests pass `today=date(2026, 5, 1)`. The sample entry expires 2026-06-01, a date that has now passed, so under the new rule it would lapse.
