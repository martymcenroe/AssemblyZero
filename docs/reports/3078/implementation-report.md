# Implementation report: batch D35 (issues 3078, 3079, 3080)

All three issues are in `assemblyzero/workflows/testing/nodes/validate_tests_mechanical.py`
(N2.5). Branch cut from origin/main 5030cb66.

## Issue 3078: async test functions count

`validate_scenario_coverage` collected test functions with
`isinstance(node, ast.FunctionDef)`. `ast.AsyncFunctionDef` is a sibling, not
a subclass, so a scenario mapped to `async def test_x` reported `Missing test
function`, the node routed `regenerate`, and the run halted at the cap.

- New module helper `_test_function_nodes(tree)`, placed before
  `_module_functions`: every `ast.FunctionDef` or `ast.AsyncFunctionDef` whose
  name starts with `test_`, in `ast.walk` order. Its docstring cites #3078.
- `validate_scenario_coverage` builds its set from the helper.
- `validate_test_structure` loops over the helper; the loop body is unchanged
  apart from one level less indentation (`git diff -w` shows only the loop
  header and the removed `if`).
- `count_stub_tests` loops over the helper too. Departure from the order: the
  order said its walk did not filter on the `test_` prefix and left it out;
  at the tip it does filter (`if not node.name.startswith("test_"): continue`
  right after the isinstance check), so moving it onto the helper selects the
  same nodes in the same order. Its `except SyntaxError` is untouched.
- `_module_functions` reads every function, test or not, and stays as it was.

## Baselines and audits

SUITE_PENDING
