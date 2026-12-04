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

## 3055: every halt event carried `repo=""` and the reason `max_retries_exceeded`

The issue counts six `workflow.halt_and_plan` emits in
`generate_file_with_retry`. The tip had ten: #4683 added one in
`edit_large_file`, and three sit in `implement_code`. All ten sent `repo=""`
and the reason `max_retries_exceeded`, including the non-retryable path that
never retried and the loop's fall-through. `retry.strike_one` took its repo
from `audit_dir.parent.parent.parent.parent`.

Built (decision, reversible: all ten, not the six, because they are one defect
in one file and each function holds the value):

- `generate_file_with_retry`: one local `repo = str(repo_root) if repo_root
  else ""`, defined once after `last_error`, used by `retry.strike_one` and the
  six halts. The `audit_dir.parent` arithmetic is gone.
- `edit_large_file` and `implement_code`: the same expression at each emit,
  from `repo_root`. In `edit_large_file` the parameter `repo` is the alert's
  repo name, another field, and is not used for the event.
- Each halt carries the reason of its site: `non_retryable_api_error`,
  `retry_gate_halt`, `summary_response`, `no_code_block`, `validation_failed`
  and `loop_fell_through` in `generate_file_with_retry`; `edit_script_failed`
  in `edit_large_file`; `modify_target_missing`, `context_too_large` and
  `write_failed` in `implement_code`. The `metadata` keys stay `filepath` and
  `reason`; no `ImplementationError` message changed.

Callers: the one call of `generate_file_with_retry` (in `implement_code`) and
the one call of `edit_large_file` (also in `implement_code`) both pass
`repo_root`, so no live event carries `""`; no caller was changed.

Left untouched for #3036: the `call_claude_for_file(...)` call and the unpack
of its result, and the test `if "[NON-RETRYABLE]" in api_error:`. Only the
emit inside that `if` changed; its reason stays true whether #3036 tests a
boolean or a substring.

One existing expectation changed: `tests/unit/test_telemetry_events.py`
`TestHaltAndPlanTelemetry.test_halt_and_plan_emits_on_max_retries` asserted
the reason `max_retries_exceeded`; it now asserts `retry_gate_halt`. That test
sends `API error: timeout`, which is not `[NON-RETRYABLE]`, so its first halt
is the retry-gate halt. Nothing else in that file changed.

Effect on `tools/mine_quality_patterns.py` (not changed): its pattern key is
`event_type|node|reason`, so the one `workflow.halt_and_plan` bucket now
splits into one bucket per reason.

## 3056: a plan over fifty files was cut in silence

Built: a module constant `MAX_PLAN_FILES: int = 50`. Where `implement_code`
cut the plan to its first fifty, a plan over the cap now prints an ERROR line
to stderr and returns `{"error_message": message, "implementation_files": []}`,
the shape of the unreadable-test-file return above it. The message is
`[N4] Plan has N files, over the 50 cap. Not implemented: <every path past the
fiftieth, comma-separated>. Split the issue.` A plan of exactly fifty
proceeds. Nothing is cut any more, so `planned_paths` is the whole plan and
`Files to implement: N` is true.

Effect: a plan over fifty files, which used to run on its first fifty, now
stops N4 with `error_message` and routes to HALT. `validate_files_to_modify`
runs before the cap and creates parent directories for Add files, so a halted
over-cap plan may leave empty directories; the check was not moved earlier,
because that would renumber the registered `implement_code::return` sites 0 to
4. Whether a real plan ever exceeded fifty was not measured.

Registry (departure from the order's decision 5): the new return is
`implement_code::return` index 5, as the walker reports. The order asked for a
new `impl.plan_over_cap` row; a new halt row raises the impl halt-row count
from 50 to 51, over `tests/fixtures/gate_registry_baseline.json`, and
`TestRatchet` says such a row needs an operator ruling named in its
`created_by` and the baseline raised. No ruling exists, so the site is
registered on the existing `impl.lld_not_usable` row (upstream, halt: the plan
cannot be used as written), as #4300 registered its N4 returns on an existing
row. No baseline changed. Reversing it means a new row, the baseline at 51 and
the operator's ruling.

## Not built

- #3036 (the provider's `retryable` flag and `call_claude_for_file`'s return).
- Measuring whether `came_from_base` ever hung (the issue's "What is NOT
  established").

## Suite

Full unit suite: 17537 passed, 66 skipped, 7 deselected, 6 xfailed in 670.23s.
