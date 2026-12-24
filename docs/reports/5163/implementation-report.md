# Implementation Report — Issue #5163

## Summary

`tests/unit/test_protection_audit_rate_limit_3181.py` failed on a loaded machine, on `main` as well as on a branch. Its `waits` fixture replaced `time.sleep` for the whole process, so it also recorded the sleeps of the standard library's `subprocess` wait loop and counted them as the tool's. The fixture now records only the sleeps `tools/github_protection_audit.py` itself asks for.

## Cause

`tools/github_protection_audit.py` calls `gh` through `subprocess.run(..., timeout=...)`. Once the child has closed its pipes, `subprocess.run` waits for it to exit in a loop that calls `time.sleep` with 0.001, 0.002, 0.004 and so on up to 0.05. On a quiet machine the child has exited before the loop first sleeps. On a loaded one it has not, and because the fixture's replacement does not sleep, the loop spins: one failing test recorded 4,488 waits where it expected 3.

## Changes

One file, `tests/unit/test_protection_audit_rate_limit_3181.py`:

1. **The `waits` fixture** replaces only the tool's own name for the `time` module (`gpa.time`) with `_ToolTime`, whose `sleep` is the recorder and whose every other name is the real module's. `subprocess` keeps the real `time.sleep`.
2. **The fake `gh`** takes an optional `linger` in an answer: it closes both pipes, stays alive for that many seconds, then exits with the answer's code. No existing answer sets it.
3. **A new test**, `test_j_only_the_tools_own_waits_are_recorded_when_gh_is_slow_to_exit`, answers a 429 and then a 200 from a `gh` that lingers 0.2 s each time, and asserts the recorded waits are exactly `[60]`.
4. The module docstring and the fixture's comment say what is replaced and why.

No `assert` line was removed, and `tools/github_protection_audit.py` is unchanged.
