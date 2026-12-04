# Implementation report: batch D41 (issues 3076, 3077)

N1.5 of the testing workflow (`assemblyzero/workflows/testing/nodes/revise_test_plan.py`):
the short-revision branch now hands back the scenarios it parsed, and the
revision table parser reads the four columns its own prompt asks for.

Full unit suite: 17601 passed, 66 skipped, 7 deselected, 6 xfailed, 0 failed (full-suite-2.txt).

## Issue 3076: the under-cap short branch returns what it parsed

Before: the branch `if len(scenarios) < len(requirements)` under
`MAX_REVISION_CYCLES` returned three keys (`test_plan_revision_count`,
`test_plan_section`, `error_message`). `scenarios` was parsed two lines
above and discarded. N1's mechanical gates read `test_scenarios`, so every
N1 to N1.5 to N1 cycle re-measured the plan the revision replaced.

After: the return is the issue's sketch, six keys:
`test_plan_revision_count`, `test_plan_section`, `test_scenarios` (the
parsed list), `test_plan_status: "PENDING"`, `gemini_feedback: ""`,
`error_message: ""`. The comment above it now says N1 re-reviews the table
"with the scenarios parsed from it", and why the three keys go back.

Consequences, as the issue intends ("handing back a short list is the right
thing"):

- After a short revision, N1's `_run_mechanical_gates` (Gate 3, the count
  at `review_test_plan.py` 274-282) and the coverage join see the revised
  short list, not the old one.
- A revision that parses to nothing now hands back `test_scenarios: []`, so
  Gate 1 (`review_test_plan.py` 252-257) names the empty plan and blocks.
  Before, the old list masked it. Not special-cased.
- `test_plan_status` is PENDING after the short branch; N1 overwrites it
  either way.

Not changed:

- The at-cap return (the budget-spent HALT) is not given `test_scenarios`:
  it records a reason and routes to HALT, where no gate reads the list
  again (order decision 2). The issue's "both branches" is the under-cap
  short branch and the success branch, which already carried the list.
- `route_after_revision` and `route_after_review` in `graph.py` are not
  edited: an empty `error_message` still goes to `N1_review_test_plan`.
- The gate registry: keys were added to an existing return dict; no
  `return` and no `except` was added or removed in `revise_test_plan`, so
  the ordinals of `revise_test_plan.py::revise_test_plan::return` 0 to 3 in
  `assemblyzero/core/gate_registry.py` are unchanged.
- Whether any real run has taken this branch was not measured (the issue
  says so too).

## Issue 3077: the parser reads the four real columns

`_parse_scenarios_from_table` before: `line.split("|")`, then every empty
cell dropped, a three-cell minimum, `cells[1]` and `cells[2]` read by
position (default type "unit"), and the requirement taken from the first
match over the whole row joined.

After:

1. A row is read only when, after `strip()`, it starts and ends with a
   pipe. One leading and one trailing pipe are stripped and the rest is
   split once, empties kept: `cells = [c.strip() for c in line[1:-1].split("|")]`.
2. Separator, header and non-scenario rows are skipped silently, as before
   (an empty cell passes the separator test `set("") <= set("-: ")`, so a
   row of only empties is a separator). A scenario row (first cell matches
   `_SCENARIO_ID_PATTERN`) with fewer than four cells is skipped and named
   on stderr through `_loud`, with its ID and cell count. A scenario row
   that starts with a pipe but does not end with one is skipped and named
   the same way; prose and rows not starting with a pipe stay silent.
   Decision for the order's (n): the model's tables end in pipes (the
   prompt's own table, `FULL_TABLE` in the budget test and `_mock_revise`'s
   rows all do), so a scenario row without the closing pipe is read as a
   cut-off answer and said aloud rather than parsed or swallowed.
3. `scenario_id, description, test_type, requirements_cell = cells[:4]`;
   extra cells past the fourth are ignored (order decision 5).
4. The requirement reference is the first match of the existing pattern
   over `requirements_cell` alone.
5. `test_type` is stripped and lower-cased and must be one of
   `_SCENARIO_TYPES`, a new module constant beside `_SCENARIO_ID_PATTERN`
   holding the five the prompt names (`unit`, `integration`, `e2e`,
   `benchmark`, `smoke`). A row outside them, an empty type included, is
   not appended and is named on stderr with its ID and type (order
   decision 1: dropped loudly, not coerced and not a halt). A dropped row
   shortens the list, so Gate 3 and the short branch see it.
6. The default type "unit" (`cells[2] if len(cells) > 2 else "unit"`) is
   deleted: with four cells required it was unreachable.
7. The docstring no longer says the function mirrors
   `test_plan_validator.extract_test_scenarios`; it says it parses the
   four-column table N1.5's own prompt asks for.

The prompt (`_build_revision_prompt`) is not edited.

### The validator (the issue's last paragraph, order decision 3)

Read, not edited: `assemblyzero/core/validation/test_plan_validator.py`
`extract_test_scenarios`.

- Lines 273-274 have the same empty-cell filter
  (`cells = [c.strip() for c in line.split("|")]` then
  `cells = [c for c in cells if c]`), with a three-cell minimum at 283 and
  positional reads at 291-293. That is the same defect.
- Lines 310-312 scan every cell for requirement references. Its table is
  six columns (`ID | Scenario | Type | Input | Expected Output | Pass
  Criteria`) with no Requirements column, and its comment says "ALL
  columns", so the whole-row scan is that parser's design, not a defect.

The validator parses a different table and is shared: it is re-exported
from `core/validation/__init__.py` (lines 16 and 31) and called directly at
`test_plan_validator.py` 625 (inside its own `validate_test_plan`) and at
`assemblyzero/workflows/requirements/nodes/validate_test_plan.py` 99, with
`validate_test_plan` itself called at line 112 of that node (fixed-string
`git grep` over `assemblyzero/` and `tools/`). Its repair is its own
follow-up issue, which the lander files before the issue 3077 closing
comment.

### The one existing test that changed

`tests/unit/test_revise_test_plan.py::test_parse_scenarios_handles_no_requirement_ref`
fed a three-column table (`| T001 | Standalone test | unit |`). Under the
issue's rule three columns is malformed. Its intent (a row with no
requirement mention parses, with an empty reference) is kept by giving the
row and its header a fourth, empty, Requirements cell
(`| T001 | Standalone test | unit |  |`). Its two assertions are unchanged
word for word.

## Not built

- Any edit to `test_plan_validator.py` (follow-up issue, filed by the lander).
- Any change to `route_after_revision` or `route_after_review`.
- Giving the at-cap return `test_scenarios`.
- `detect_test_types` (issue 3005) and the fast-path join (issue 3006),
  which this change feeds but does not edit.
- Widening the table past four columns.

No version bump (0.1.0, as earlier batches).
