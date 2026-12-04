# Implementation report: batch D38 (issues 3054, 3055, 3056)

Three narrow changes to the implementation workflow's N4 node: its git query
is bounded and a missing git is named, every halt event names its repo and
its own reason, and a plan over the file cap halts instead of being cut.

Paths are under `assemblyzero/workflows/testing/nodes/implementation/`
unless a path says otherwise. All three changes are in `orchestrator.py`.

## 3054: `came_from_base` had no timeout and no answer for a missing git

`came_from_base` runs `git ls-files --error-unmatch` once per planned file,
before any model call. The call had no `timeout=`, so a concurrent git holding
the index lock, a credential prompt or a stalled mount left N4 silent with
nothing to end it; and a `git` absent from PATH left the node as a bare
`FileNotFoundError` traceback.

Built: a module constant `GIT_QUERY_TIMEOUT_SECONDS: int = 10`, defined
directly above `came_from_base`, with a comment naming `SUBPROCESS_TIMEOUT` in
`nodes/cleanup_helpers.py` (the same value, the bound on that module's gh and
git calls). The `subprocess.run` call passes `timeout=GIT_QUERY_TIMEOUT_SECONDS`
and sits in a `try` whose `except (subprocess.TimeoutExpired,
FileNotFoundError)` prints an ERROR line to stderr and then re-raises the
original exception with a bare `raise`. The line has the shape of the existing
exit-128 line: it names the path, the repo and the cause ("timed out after
10s" or "git not found on PATH"), and says N4 stops because without the answer
it cannot tell the base's files from this run's own. The docstring says why.

Departure from the issue's text (decision, reversible): the issue sketches
`return False` on a timeout or a missing git. Since #4428 the function treats
exit 1 as the only "untracked" answer and raises on every other exit, because
`False` means "untracked" and `_should_skip_existing_file` then skips an
existing non-empty Add file, which for a base file is the #2032 incident (five
planned files skipped, "5 files written" printed with none written). So a
timeout and a missing git are handled as exit 128 is: named, then raised.
Reversing it means `return False`, which reopens #2032.

Neither caller (`_should_skip_existing_file`, `resolve_change_type`) is
changed; each lets the exception leave, so no caller turns the unknown into an
answer. No new `except` swallows anything, so no fail-open baseline row and no
`alert_operator` call is added: the function stops the run by raising.

## Not built

- #3036 (the provider's `retryable` flag and `call_claude_for_file`'s return).
- Measuring whether `came_from_base` ever hung (the issue's "What is NOT
  established").

## Suite

Full unit suite: SUITE_PENDING.
