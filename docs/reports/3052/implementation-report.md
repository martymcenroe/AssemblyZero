# Implementation report: batch D36 (issues 3052, 3053)

Failure attribution in the implementation workflow's N4 node: the bare file
stem now matches a failure only as a whole word, and both calls that scope a
chosen file's prompt pass the same `repo_root` the call that chose it passes.

Paths are under `assemblyzero/workflows/testing/nodes/implementation/`.

## 3052: the bare stem matched by substring

`_attributed_blocks` kept a block when any token of the file was contained
in it. The token set from `_file_tokens` holds the bare stem, so for
`src/boostgauge/gauge.py` the stem `gauge` was contained in every path under
`src/boostgauge/`, and for `src/boostgauge/collector.py` the stem `collector`
was contained in every path under `src/boostgauge/collectors/`. The #2861 and
#2865 rules below that test never ran for a block it had already kept.

Built: `_names(token, haystack)` in `edit_script_fix.py`, directly after
`_file_tokens`, with a module constant `_WORD_CHARS` (the lowercase letters,
the digits and the underscore). `_attributed_blocks` now tests
`any(_names(token, haystack) for token in tokens)` where it tested
`any(token in haystack for token in tokens)`. `_file_tokens` is unchanged.

- A token holding `/` or `.` is path-shaped and keeps plain containment: the
  full path, the dotted module, and any stem that holds a dot.
- Every other token (the bare stem, and `test_<stem>`) matches only as a
  whole word: for each occurrence, found with `str.find` in a loop, the
  character before it and the one after it must each be outside
  `_WORD_CHARS` or past the string's edge. Every occurrence is tried, so a
  word after an embedded occurrence (`boostgauge ... gauge`) still counts.

Decisions (defaults, reversible):

1. The bare stem is kept and matched as a word, not dropped. A mention in
   prose (`the gauge renderer raised`) and a pytest id
   (`FAILED tests/unit/test_gauge.py::...`, through `test_gauge`) both rely on
   it; `TestFailureScoping` pins the second.
2. A token is path-shaped when it holds `/` or `.`, the issue's own rule.
   Two consequences: a dotted stem such as `replay.test`
   (`web/tests/replay.test.ts`) keeps containment; and the dotted module token
   `pkg.mod` can still match inside `mypkg.mod`, which is not changed (the
   issue calls the path-shaped tokens fine).
3. The issue's sketch split the haystack on `[^0-9a-z_]` and compared whole
   parts. That is not used: a stem holding a hyphen (`my-module`) would be
   split by it and would never equal any part, so a hyphenated file would
   stop being attributed at all. The neighbour test treats `-` as a boundary
   instead, so the stem `my-module` matches. One consequence is accepted and
   pinned by a test: `my-module` also matches inside `my-module-extra.ts`,
   because a hyphen separates words in a file name; the full-path token
   already names the exact file.
4. The underscore is part of a word, so `test_gauge` matches
   `tests/unit/test_gauge.py::test_needle`, and `collector` does not match
   `test_windows_collector` (the existing case in
   `tests/unit/test_failure_attribution_by_frame.py` stays not attributed).

## 3053: the scoping calls omitted repo_root

N4 chooses each file to revise with `is_attributed(revision_error_context,
spec["path"], repo_root)` (`orchestrator.py`, the selection site). Two calls
then scope the chosen file's prompt, and both called `failures_for_file`
without `repo_root`. With `repo_root` None, `_attributed_blocks` skips every
block the frame rule does not keep, so for a failure that only the #2861
test-body rule attributes, `kept` was empty and `failures_for_file` returned
the whole corpus.

Built, one argument at each site in `orchestrator.py`:

- `try_edit_script_fix`: `failures_for_file(failure_context, filepath, repo_root)`.
- `edit_large_file` (added by #4683; not named in the issue, identical
  defect, in scope under the issue's "two decisions made with different
  arguments"): `failures_for_file(failure_context, filepath, repo_root) if
  failure_context else ""`.

Both functions already had `repo_root: Path | None = None` and their caller
already passes `repo_root=repo_root`; each already used it two lines further
down for `type_declarations_for`.

The issue's sentence "`try_edit_script_fix` does not take a `repo_root`
parameter at all" was overtaken by an earlier change: the parameter exists,
the caller passes it, and only the scoping call was missing it. The issue's
line numbers are stale (selection site at `orchestrator.py` 1172, not 768;
scoping site 211, not 94).

Decision 5 (default, reversible): `repo_root` stays optional in
`failures_for_file` and `is_attributed`, because
`tests/unit/test_failure_attribution_by_test_body.py` pins their behaviour
without it, and both scoping callers now pass it. The issue's general form,
deciding attribution once and passing the result along, is not built.

## Not built

Dropping the bare stem. A word test for the dotted module token. Making
`repo_root` non-optional, or deciding attribution once and passing the
result. Any change to `_blocks`, `_test_frame_of`, `_names_defined_in`,
`_names_used_by_test` or the #2861/#2865 rules. Measuring how often the frame
rule alone comes up empty. The `decline_note` prefix on the file's error
context.

## Gates

No `except`, no return halt and no `error_message` was added. The gate
registry and the three baselines in `tests/fixtures/` do not change. No
version bump (0.1.0).

## Full unit suite

17470 passed, 66 skipped, 7 deselected, 6 xfailed, 37 warnings in 647.43s (exit code 0), run in the worktree (rootdir /home/mcwiz/Projects/AssemblyZero-3052) after the rebase onto origin/main eb091942.
