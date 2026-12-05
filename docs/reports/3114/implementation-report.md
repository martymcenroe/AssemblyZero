# Implementation report: batch D57 (issue 3114)

Branch `3114-d57-default-arg-cross-module`, cut from origin/main `443ecb27`
(the merge of PR #5047). Work order `work-order-d57.md`. One issue, one source
file, one existing test losing one line, one new test file.

## What changed

### #3114: `tools/audit_default_arg_patches.py`

- The module docstring's condition 2 now says the omitting call may be in any
  file under the source directories, not only the defining module, found by
  one index of every call keyed by the called name alone; calls inside the test
  directories are not indexed.
- `calls_omitting` is split into two module-level helpers with the same
  behaviour: `call_name(node)` (`Name.id` or `Attribute.attr`, else `None`)
  and `call_omits(node, parameter, index)` (keyword, `**kwargs`, `*args`,
  enough positionals). `calls_omitting` is removed: its only caller was
  `scan_sources`, and no test called it.
- `scan_sources` runs in two passes. Pass 1 parses every `*.py` under every
  source directory, raising the same `FileNotFoundError` and `RuntimeError` as
  before and in the same order (the parse still comes before the "captures
  nothing" skip), indexes every call by its called name as
  `{name: [(file, ast.Call), ...]}` in one walk per tree, and keeps only the
  trees that capture a default. Pass 2 resolves each captured default as before
  and asks `call_omits` of every indexed call of the capturing function's name.
  Each frozen entry is now one per (function, parameter, calling file):
  `{"function", "parameter", "file", "lines"}`, with `file` relative to `ROOT`
  in forward slashes, sorted by file. `source_dirs` still resolves at call time.
- New module constant `REVIEWED`, beside `SOURCE_DIRS` and `TEST_DIRS`, keyed
  by `(test_file, patch_target)`. `audit` reads it at call time; a record that
  would be a finding and whose key is in it goes to the suspects with a
  `"reviewed"` key holding the reason and its `frozen_call_sites` kept, so it
  does not set the exit code. `audit` still returns a two-tuple.
- `main`: a finding's frozen line names the calling file (`called without it
  at <file> line(s) ...`). The `--suspects` heading no longer says "These work
  today because every call passes the argument explicitly."; it says that, for
  each suspect not marked reviewed, every call found in the source directories
  (named from `SOURCE_DIRS` at call time) passes the argument, and that calls
  in the test directories (named from `TEST_DIRS`) are not counted. A reviewed
  suspect prints its reason on its own indented line.

### `tests/unit/test_speedrun_loud_failure_4616.py`

- Line 90, `monkeypatch.setattr(answer_key, "BOOSTGAUGE_ARC", (feature,))`, is
  deleted. The constant is read only as the default of `answer_key.audit`, and
  line 91 replaces `cli.audit` with a lambda that passes `(feature,)`
  explicitly, so the patch did nothing. The test passes without it.

## The live tree under the widened index

With the index built, line 90 still present and `REVIEWED` empty, the audit
reported exactly the two findings the order predicted and no other
(`live-audit-index-built-no-reviewed.txt`):

- `tests/home_state_guard.py:269 -> age_meter.AGE_METER_STATE_PATH`:
  `load_age_meter_state` called without `state_path` at
  `assemblyzero/workflows/death/hourglass.py` 107, 406, 465, and
  `save_age_meter_state` at 276, 423.
- `tests/unit/test_speedrun_loud_failure_4616.py:90 -> answer_key.BOOSTGAUGE_ARC`:
  `audit` called without `arc` at `tools/answer_key_audit.py` 62,
  `tools/audit_default_arg_patches.py` 334 (`main`'s `audit()`, 331 after the
  final edit) and
  `tools/audit_tracked_log_writers.py` 245 (the last two by name only).

After the fix: no finding, 15 suspects (the tip's 16 less the deleted line 90),
the home-state guard's among them marked reviewed (`live-audit-after-fix.txt`).

## Departures and defaults

1. Default 1: the index is keyed by the called name only, as the issue says. A
   call to a different function of the same name in another module counts as a
   caller; on the live tree `audit` in three tools does. Import-aware matching
   is not built.
2. Default 2: the index covers the source directories only. Calls made inside
   the test directories are not indexed, so a test that patches the captured
   name and then calls the capturing function directly without the argument is
   not found. The lander files the follow-up issue.
3. Default 3: one frozen entry per calling file, with a `file` key; `lines` is
   kept.
4. Default 4: the suspects heading names the scanned source directories from
   `SOURCE_DIRS` at call time and says test-directory calls are not counted. It
   opens with "For each one not marked reviewed," because a reviewed suspect
   has an omitting call, so the sentence would otherwise overstate again.
5. Default 5: `REVIEWED` holds one entry,
   `("tests/home_state_guard.py", "age_meter.AGE_METER_STATE_PATH")`, reason:
   the guard also sets `load_age_meter_state.__defaults__` and
   `save_age_meter_state.__defaults__` to the same path (`tests/home_state_guard.py`
   270-271), so the frozen defaults point under the test's own folder too. It is
   listed among the suspects, never dropped, and does not set the exit code.
6. Default 6: `tests/unit/test_speedrun_loud_failure_4616.py` line 90 is deleted,
   not reviewed: it is the audit's first true cross-module catch, a patch that
   does nothing.
7. Default 8: follow-up to be filed by the lander before landing: index the test
   directories' calls too and review what that finds.
8. `calls_omitting` is removed rather than kept as a thin caller (the order
   allows either; nothing called it).
9. `call_omits` ends `return len(node.args) <= index` instead of an `if` and
   `return True`, to clear ruff SIM103; same behaviour.

No change to `captured_defaults`, `parameter_for_default`, `patched_names`,
`_module_matches`, the three patterns, the exit-code rule, the alert path, or
any file under `assemblyzero/`. No version bump (0.1.0).
