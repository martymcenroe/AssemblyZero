# Implementation report: issues 3242, 3243, 3263 and 3264

Batch D12, branch `3263-test-gate-sentinel-migrate`, cut from `origin/main` at `2c679bb1`. Each issue was checked against that commit before editing.

## 3263: the gate's `--strict` did nothing and swallowed pytest's

Confirmed on main: `_parse_gate_args` set `strict = True` and `continue`d without appending the flag to the pytest arguments, and `main` unpacked it as `_strict` and never read it. No design note gives it a meaning: LLD 225 carries only the same parse code.

`tools/test-gate.py`: the flag is gone from the usage line, the parser and its return tuple, which is now `(pytest_args, audit_file, bypass_reason, timeout)`. Bare `--strict` falls through to pytest like any other argument. The usage text now says every argument the gate does not name goes to pytest unchanged, and lists `--timeout`, which the parser already took and the usage line left out.

## 3264: the printed audit block pre-marked every skip VERIFIED

Confirmed on main: the failure message printed `| <test> | VERIFIED | TODO | TODO | |` for each skip.

The issue's proposed fix rested on a claim the code does not bear out: that `validate_audit` already refuses any Status other than VERIFIED or EXPECTED for a critical skip. It refuses only the literal `UNVERIFIED`; `TODO`, a typo or any other word passes. A blank Status makes the row malformed, and `parse_audit_block` raises `ValueError`. So printing `TODO` or a blank would not have made a pasted block fail cleanly.

The block now prints `UNVERIFIED` in every Status cell, the one value the validator refuses for a critical skip. A line above the block tells the reader to review each skip and set its Status to VERIFIED or EXPECTED. Pasted as printed, the block fails the gate on each critical skip until a person writes a verdict. A non-critical skip's Status is not adjudicated by the validator, before or after this change.

## 3242: the PUT replaced every required check with one

Confirmed on main: `build_put_payload` built `checks` as the new context alone, the guard tested only that `issue-reference` was present, and the post-PUT check tested only that the new context was present and the old one gone.

`tools/sentinel_migrate.py`:

- `build_put_payload` carries every existing check through (from `checks`, or the legacy `contexts` list when `checks` is absent), drops `issue-reference`, and adds `pr-sentinel / issue-reference` once. An existing entry keeps its `app_id` only when GitHub reported one.
- `migrate_repo` refuses a repo whose protection requires checks besides `issue-reference` and the new context, naming them, unless `allow_other_checks` is set. The command line sets it with `--allow-other-checks`. The refusal alerts and counts as a failure, so the run exits 1.
- After the PUT, the run compares the required set with the intended one and reports any check missing or unexpected. "New present, old gone" is no longer enough.
- The dry-run plan lists the checks kept, removed and added.

## 3243: the tool PUT by default

Confirmed on main: the only flag was `--dry-run`, and the default was a live run. The other half of the issue, the exit code, was already fixed on main: `main` collects every status containing `: ERROR` or `: REFUSING` and returns 1, and an unhandled exception returns 1. No change was made there.

`tools/sentinel_migrate.py`: `--apply` makes the PUT and the default is a dry run. `--dry-run` is kept as a no-op alias, so an existing invocation keeps its meaning. `--apply` and `--dry-run` together are refused by argparse with exit 2. A dry run ends with a line saying no PUT was made and naming `--apply`. The tool runs no banned command, so the opt-in flag is `--apply`, without a typed confirmation gate.

The module docstring now describes the target set as whatever the audit CSV lists on the day of the run, instead of naming a fixed set of repositories, and lists the new checks.

## Existing tests changed

`tests/unit/test_ops_tools_loud_failure_4046.py`: the PUT-failure and post-PUT-verification tests called `main([])` to reach the PUT. A bare run is now a dry run, so they call `main(["--apply"])`.

## Follow-ups

- #4924: `validate_audit` passes a critical skip whose Status is any word but `UNVERIFIED`. Found while fixing 3264; the fix here does not depend on it.
- #4923: a guard refusal during this batch (an empty heredoc sent as a placeholder call), recorded as the batch rules require.

## Files

- `tools/test-gate.py`
- `tools/sentinel_migrate.py`
- `tests/unit/test_gate/test_strict_and_audit_status_3263_3264.py` (new)
- `tests/unit/tools/test_sentinel_migrate_3242_3243.py` (new)
- `tests/unit/test_ops_tools_loud_failure_4046.py`
