# Implementation Report — Issues 3244, 3245, 3247, 3249

All four concern the speedrun tools under `tools/`. Each was read to the end of its body and checked against origin/main `4c65d34d` before editing; all four were live, as quoted below.

## 3244: `speedrun_clean_check._run` had no bound

On main `_run` called `subprocess.run(cmd, cwd=..., capture_output=True, text=True, check=False)`: no `timeout`, no `stdin`. The gate's ERROR/exit-2 scheme could not represent a call that never returns, and the gate sits in two blocking positions (the roll-launch preflight and the end of `speedrun_reset.py`). Now:

- `_run(cmd, cwd=None, timeout=None)` passes `timeout=` and `stdin=subprocess.DEVNULL` to every call.
- The bound is chosen in one place, `_timeout_for(cmd)`: `NETWORK_TIMEOUT_SECONDS = 300` for `gh`, `git fetch` and `git ls-remote` (the three call kinds that reach origin or GitHub), `LOCAL_TIMEOUT_SECONDS = 60` for every other git call. An explicit `timeout` argument overrides it.
- A call past its bound comes back as `subprocess.CompletedProcess(cmd, 124, "", "timed out after <N>s: <the command>")`. Every probe already turns a non-zero result into an `ERROR:` finding carrying stderr, so the timed-out check is named in the finding (for example `ERROR: git ls-remote failed: timed out after 300s: git ls-remote --heads origin`) and `main` exits 2. `resolve_base_ref` raises its `git fetch origin failed (rc=124): timed out ...` error as before, which `find_committed_artifact_debris` reports as an `ERROR:` finding.
- Decision, named here: the bound is chosen inside `_run` from the command rather than passed at each call site. One place decides, a future `gh` or fetch call cannot forget its bound, and the existing tests that stand in for `_run` with a `(cmd, cwd=None)` function keep working unchanged.

## 3245: the VERIFIED headline said the repo was on the new attempt

On main the headline read `VERIFIED: <repo> is on '<new>'.`, printed only after `verify_postconditions` had proved the checkout is on the default branch (#2012). It now reads `VERIFIED: '<new>' is established for <repo>.`, the wording the issue gives. The two detail lines beneath it are unchanged.

## 3247: `--issue 0` ran the `--all-issues` sweep

On main `speedrun_reset.main` chose single-issue mode with `if args.issue:`, so `--issue 0` fell through to the sweep of every issue in `run-log.jsonl`. Now:

- Right after parsing, a non-positive `--issue` is refused with `parser.error("--issue must be a positive issue number, got <N>")` (exit 2), before the repo, the remote or the run-log is read and before any plan is printed.
- The single-issue test is `args.issue is not None`, held in `single_issue`, and the `Resetting N issue(s) from run-log` line reads the same flag. No truthiness test on `args.issue` remains.

## 3249: `ensure_base` rebound its `fresh` parameter

On main the base-replace path assigned `establish_new_attempt(...)` (a branch name, `str | None`) to `fresh`, the `--fresh` authorization that the two `not fresh` refusals below it read, and returned it. The local is now `replacement`; `record_heal` and the return read it. Behaviour is unchanged, as the issue says: the rebinding was latent.

## Tests changed

- New: `tests/unit/test_speedrun_clean_check_timeout_3244.py`, 5 tests. Real child processes throughout: a sleeping script past a 0.5 s bound; a child that reads its stdin, run under a caller whose own stdin is a pipe holding text; and a real git repo whose `ssh://` origin transport is a script that sleeps, so `git ls-remote` and `git fetch` genuinely hang. The last two set `NETWORK_TIMEOUT_SECONDS` to 1 and assert the exact `ERROR:` finding and `main`'s exit 2 with both timed-out calls named. They are skipped on Windows, where the hung transport (a shell script) cannot run.
- New: `tests/unit/test_speedrun_reset_issue_zero_3247.py`, 4 cases (`0` and `-4`, each with and without `--execute`) against a real git repo with a GitHub-shaped origin URL and a real run-log file; nothing reaches GitHub.
- New: `tests/unit/test_speedrun_roll_fresh_not_rebound_3249.py`, 3 tests that read `tools/speedrun_roll.py` with `ast` and assert no function taking a `fresh` parameter binds that name again (assignment in any form, loop or `with` target), plus a self-test that the detector catches the shape removed here.
- `tests/unit/test_speedrun_new_attempt.py`: one test added to `TestOutcome` asserting the exact headline, that `is on '<new>'` is gone, and that the checkout line still names `main`.

## Audits and version

No file under `assemblyzero/` changed. The one new `except` (`subprocess.TimeoutExpired` in `_run`) returns a non-zero result that every caller reports as an `ERROR:` finding. The three audit tests pass (see the test report). The package version stays at `0.1.0`: these tools run from this checkout and are not part of a released package.
