# Implementation report: batch D35 (issues 3078, 3079, 3080)

All three issues are in `assemblyzero/workflows/testing/nodes/validate_tests_mechanical.py`
(N2.5). Branch cut from origin/main 5030cb66; the lines the order named had not
moved since the order's tip e2105490 (`git diff --stat e2105490 origin/main`
over the named files: empty). No other work order in the queue names this file.

## Issue 3078: async test functions count

`validate_scenario_coverage` collected test functions with
`isinstance(node, ast.FunctionDef)`. `ast.AsyncFunctionDef` is a sibling, not
a subclass, so a scenario mapped to `async def test_x` reported `Missing test
function`, the node routed `regenerate`, and the run halted at the cap.

- New module helper `_test_function_nodes(tree)`, placed before
  `_module_functions`: every `ast.FunctionDef` or `ast.AsyncFunctionDef` whose
  name starts with `test_`, in `ast.walk` order. Its docstring cites #3078.
- `validate_scenario_coverage` builds its set from the helper. Its
  `except SyntaxError` is unchanged.
- `validate_test_structure` loops over the helper. The loop body is unchanged
  apart from one level less indentation: `git diff -w` shows only the loop
  header and the removed `if`.
- `count_stub_tests` loops over the helper too. Departure from the order: the
  order said this walk did not filter on the `test_` prefix and left it out.
  At the tip it does filter (`if not node.name.startswith("test_"): continue`
  right after the isinstance check), so on the helper it selects the same
  nodes in the same order. Its `except SyntaxError` is unchanged.
- `_module_functions` reads every function, test or not, and stays as it was.

## Issue 3079: the cannot-validate halt replaces the stale errors

Requirements 1 to 3 were met before this batch by #3081 (PR #4281, commit
fc235cae; `git log -S_halt_validation_cannot_run` re-run): the halt returns
`is_valid: False`, spends `scaffold_attempts + 1`, and routes `escalate` to
HALT with a `DETERMINISTIC FAILURE` message. The landed halt is immediate,
which is stronger than the issue's sketch of regenerating until the cap, and
it is not changed. The old `Runner unavailable` return is gone (fixed-string
search: no hit).

Requirement 4 was unmet: the halt's return carried no
`scaffold_validation_errors`, so the previous attempt's errors stayed in
state. It now writes `"scaffold_validation_errors": [message]`, the same one
cause as `validation_result["errors"]` and `error_message` (the order's
default: replace, not clear to `[]`). No return and no `except` added, so no
gate-registry row changes. The only reader, `scaffold_tests.py`, runs on a
re-scaffold, which a halt never reaches; it is not changed.

## Issue 3080: the dead regex stub detector is deleted

- Deleted: the "Stub Pattern Detection" banner, `STUB_PATTERNS`,
  `detect_stub_patterns`, and `import re`, which only they used.
- Caller search, `git grep -n -F` for both names over `assemblyzero`,
  `tools` and `tests` before the edit: the definition and its loop, the five
  tests below, and one docstring in `tests/unit/test_scaffold_gates_see_stubs.py`.
  Nothing in `assemblyzero/` or `tools/` called either. The module has no
  `__all__`, so an importer outside this repository is possible in principle;
  the order's default, delete anyway as the issue says, was taken.
- `count_stub_tests`'s docstring now reads, in the issue's words: "Decided on
  the AST rather than by regex: a line-based scan cannot tell a placeholder
  body from a genuine test that merely mentions one of those strings, which
  is part of why the detection was blanket-disabled by #386 rather than made
  accurate."
- Tests deleted with the function: `tests/unit/test_validate_tests_mechanical.py`
  class `TestValidationFlow` (`test_validation_catches_common_stub_patterns`,
  `test_validation_accepts_various_assertion_styles`; the class held only
  these, so it and its banner went), and `tests/unit/test_scaffold_tests.py`
  class `TestDetectStubPatterns` (`test_detects_assert_false`,
  `test_detects_tdd_red_message`, `test_no_error_for_real_assertion`) with its
  banner.
- `tests/unit/test_scaffold_gates_see_stubs.py`: its docstring said "The
  line-based STUB_PATTERNS match the words", a present-tense claim about a
  name that no longer exists. That clause now reads "The line-based
  STUB_PATTERNS (deleted by #3080) matched the words", reflowed over three
  lines. The name still appears there as history.
- Files under `docs/lineage/done/` and `docs/lld/done/` still name both, as
  history; they are not edited.

## Not built

Folding `_module_functions`'s walk into the helper (it reads every function,
not test functions). Any change to the halt's routing, message or immediate
shape. Any change to `scaffold_tests.py`'s reader of
`scaffold_validation_errors`. Anything about whether a non-pytest target has
run here, or `framework_detector`.

## Baselines and audits

No `except` added, moved or removed; no `return` added or removed. The three
baselines (`fail_open_baseline.json`, `loud_failure_baseline.json`,
`gate_registry_baseline.json`) are unchanged. `count_stub_tests`,
`validate_scenario_coverage` and `validate_test_structure` each keep their one
handler. No version bump (0.1.0).

## Full unit suite

17452 passed, 66 skipped, 7 deselected, 6 xfailed, 37 warnings in 597.29s (0:09:57), exit code 0
