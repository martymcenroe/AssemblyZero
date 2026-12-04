# Test report: batch D41 (issues 3076, 3077)

Every new test calls the real node `revise_test_plan`, its real parser
`_parse_scenarios_from_table`, N1's real `_run_mechanical_gates` and the
real router `route_after_revision`. The only double is the revisor's
answer: a scripted `LLMCallResult` installed at
`assemblyzero.core.llm_provider.get_provider`, as
`tests/unit/test_test_plan_revision_budget.py` does. Logs are kept in the
batch's scratch folder (`data/scratch-2026-12-04-d41/` in the primary
checkout).

Full unit suite: 17601 passed, 66 skipped, 7 deselected, 6 xfailed, 0 failed (full-suite-2.txt).

## New test file

`tests/unit/test_n15_revision_scenarios_and_parse_3076_3077.py` (17 tests).

Issue 3076, the short branch:

- (a) a one-row revision under the cap (0 of `MAX_REVISION_CYCLES`)
  returns `test_scenarios` with one scenario, `requirement_ref` `REQ-1`,
  name starting `t001_`.
- (b) the same returns `test_plan_status` PENDING and `gemini_feedback` "".
- (c) from a state holding two old scenarios and BLOCKED, the short
  revision's return applied over it (`{**state, **result}`) makes N1's
  Gate 3 say "Only 1 scenario(s) for 2 requirement(s)", and the status is
  PENDING.
- (e) a revision with no table returns `test_scenarios == []`, records no
  reason, `route_after_revision` still goes to `N1_review_test_plan`, and
  Gate 1 names the empty plan.
- a guard that `MAX_REVISION_CYCLES > 1`, so the calls at revision count 0
  stay under the cap.
- (d) not repeated: `TestTheNodeItself` in
  `tests/unit/test_test_plan_revision_budget.py` already pins the three
  keys the short branch always returned
  (`test_a_short_revision_under_the_cap_records_no_reason`), the at-cap
  budget reason naming `1/2`
  (`test_a_short_revision_at_the_cap_names_the_budget`) and the full
  revision's list (`test_a_full_revision_clears_the_blocked_state`). All
  three pass after the change.

Issue 3077, the parser:

- (f) `| T001 |  | unit | REQ-1 |`: description "", type `unit`, ref `REQ-1`.
- (g) `| T001 | adds | unit |  |`: ref "", type `unit`, description `adds`.
- (h) `| T001 | verify requirement 2 is not violated when REQ-7 fires | unit | REQ-1 |`: ref `REQ-1`.
- (i) `| T001 |  | unit |  |`: one scenario, type `unit`, ref "".
- (j) a three-cell scenario row is skipped and named on stderr
  (`ERROR [N1.5]`, `T001`, `3 cell`); a three-cell header, a four-cell
  header and both separators produce no line.
- (k) types `fuzz` and empty are dropped, each named once on stderr with
  its type; `Unit` and ` UNIT ` are accepted as `unit`; all five prompt
  types are accepted, silently.
- (l) indented rows (a triple-quoted table) still parse.
- (m) end to end through `revise_test_plan`: a blank-description row and a
  clean row come back as two scenarios with refs `REQ-1`, `REQ-2`, types
  `unit`, `integration`, descriptions "" and the clean one.
- (n) a six-cell row keeps the first four (a requirement in an extra cell
  is ignored, no stderr line); a scenario row without its closing pipe is
  skipped and named, while prose above the table is not.

## Against the untouched code

Log `01-new-tests-before-fix.txt`: 11 failed, 6 passed.

Failed, each for the defect it pins: (a) `KeyError: 'test_scenarios'`;
(b) `KeyError: 'test_plan_status'`; (c) Gate 3 gave no count error, because
the stale two-entry list passed it; (e) `KeyError: 'test_scenarios'`;
(f) description was `unit`; (i) the row was dropped (0 scenarios);
(h) ref was `REQ-2`; (j) the three-cell row parsed; (n, closing pipe) the
row without its closing pipe parsed; (k, outside the five) `fuzz` and the
empty type were passed through; (m) the first row's type was `req-1`.

Passed before and after (guards): the cap guard, (g), (l), (n, six cells),
and the two accepted-type tests of (k).

## After the change

Log `02-3076-after-fix.txt` (issue 3076 step: its five tests with the
three files that pin the short branch and the parser): 37 passed.

Log `03-targeted-after-both.txt` (both steps): 403 passed. Files: the new
file; `test_revise_test_plan.py`; `test_test_plan_revision_budget.py`;
`test_revise_test_plan_loud_failure.py` (its
`test_a_short_plan_under_the_cap_asks_again_without_a_reason` still sees no
`ERROR` on stderr for a valid one-row table); `test_impl_step_budget.py`;
`test_testing_graph_loud_failure.py`;
`test_testing_graph_halts_through_halt.py`; `test_testing_atlas.py`; and
the six test files that name `test_plan_validator`
(`test_lld_parsing_chain.py`, `test_manifest_traceability_domains.py`,
`test_section3_boundary.py`, `test_spec_stage_pair.py`,
`test_test_plan_validator.py`, `test_test_plan_validator_loud_failure.py`).

Log `05-new-and-parser-file-final.txt` (after the last edit, a lint-only
change to the new file): 32 passed (17 new, 15 in
`test_revise_test_plan.py`).

## Existing test changed

`tests/unit/test_revise_test_plan.py::test_parse_scenarios_handles_no_requirement_ref`:
its table moved from three columns to four, with an empty Requirements
cell, because the issue's rule makes a three-column row malformed. Its two
assertions are unchanged.

## Audit tests and ruff

Log `04-audit-tests.txt`: `test_fail_open_audit.py`,
`test_gate_registry.py`, `test_audit_gate_hygiene_4248.py`: 108 passed.
No registry row changed: no `return` or `except` was added to or removed
from `revise_test_plan`.

`ruff check` on the touched files, against origin/main's copies of the
same files:

| File | Branch | origin/main |
|---|---|---|
| `assemblyzero/workflows/testing/nodes/revise_test_plan.py` | 0 | 0 |
| `tests/unit/test_revise_test_plan.py` | 1 (I001, import block) | 1 (the same I001) |
| `tests/unit/test_n15_revision_scenarios_and_parse_3076_3077.py` | 0 | new file |

The change adds no finding.
