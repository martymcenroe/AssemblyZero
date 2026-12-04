# Implementation report: batch D40 (issues 3082, 3083)

Both issues are in `assemblyzero/workflows/testing/nodes/scaffold_tests.py`
(the N2 scaffold node). Branch cut from origin/main 682abf40, the tip the order
was written at; every line range the order gives was re-read there before the
edit. No other unlanded work order names `scaffold_tests.py` or the three test
files this batch edits; D37 edits `testing/state.py` 237-240, and this batch
changes only the comment at 375.

Full unit suite: 17561 passed, 66 skipped, 7 deselected, 6 xfailed, 37 warnings in 624.71s (0:10:24), exit code 0.

## Issue 3082: the test-file rule reads names and segments

`_extract_impl_module` skipped a planned file as a test when its path held the
letters "test" anywhere (`if "test" in path.lower(): continue`, in both
passes). `latest.py`, `contest.py`, `attestation.py` and anything under
`src/fastest/` were skipped, so the red-phase import named another module or,
when no other file qualified, was not emitted at all.

The same loose rule stood a third time, which the issue (written before it
existed) does not name: `_is_test_path`, whose docstring said it was "the rule
`_extract_impl_module` uses".

- The shared helper is the existing `_is_test_path` (order decision 1); no new
  function. Its body is the issue's rule: the path with backslashes turned to
  slashes and lowered; a test when the file name starts `test_` or ends
  `_test.py`, or when `tests` is one of its directory segments. Its docstring
  cites #3082.
- Both passes of `_extract_impl_module` call it in place of the substring test.
- The change reaches three call sites, not two. `resolve_red_phase_imports`
  splits where a name is defined into implementation and test files with it,
  and builds the `added` list (the module imported when no resolved module is
  one the plan adds) with it. A planned file the old rule called a test only
  because its path held the letters (for example anything under this repo's
  own `assemblyzero/workflows/testing/` tree) is now an implementation file,
  which is the point of the issue. A real test file (`tests/...`,
  `test_x.py`, `x_test.py`) is a test under both rules.
- Edges: `tests/conftest.py` is a test path under the new rule (its directory
  is `tests`), as it was under the old. A directory named `test` or
  `__tests__` is not a test directory under the issue's rule; the rule was not
  widened.
- Not unified (order decision 2): the other functions of the same name,
  `verify_phases.py` and `utils/lld_path_enforcer.py`, and the spellings in
  `implementation/orchestrator.py` (tracked in #3059). The issue's "one
  predicate, imported everywhere" crosses files other batches own; this batch
  makes the scaffolder's own copies one.
- Not measured: whether a real plan ever held such a path (the issue says so).

## Issue 3083: the four dead #335 functions are deleted

Deleted from `scaffold_tests.py`, with the two banners above them:
`ParsedTestScenario`, `ParsedLLDTests`, `parse_lld_test_section`,
`infer_module_path`, `generate_test_code`, `_generate_assertion_from_expected`
and `_underived_assertion`. `_underived_assertion` is not one of the issue's
four; its only caller was `_generate_assertion_from_expected`, so it went with
it (order decision 3). `_path_to_module`, between them, is live and stays.

- What had changed since the issue: the `assert True` fallbacks it names had
  already become `assert False, 'TDD RED: ...'` (ledger 0908) before this
  batch, so the deletion removes dead code, not a live defect. The functions
  were still uncalled: a fixed-string search of `assemblyzero`, `tools` and
  `tests` found them only in this module, the `state.py` comment and the three
  test files below.
- Requirement 3 (lift `infer_module_path`'s test-file predicate before the
  deletion) is met by the 3082 change, committed first; the deleted function's
  own copy went with it.
- `TypedDict` left the `typing` import (the two deleted classes were its only
  use). `re` stays (live uses in the module) and `Any` stays.
- The module docstring's two bullets that described the dead path ("Parses
  Section 10.0 Test Plan table", "Generates real assertions") now say what
  the node does: it emits the spec's own Section 10 test functions verbatim
  (#2316) and otherwise a scenario scaffold from `load_lld`'s scenarios.
- `state.py` 375: the comment on `parsed_scenarios` named `ParsedLLDTests`. It
  now says the dict holds a `scenarios` list parsed from Section 10.0 and is
  read by the mechanical validator (order decision 4). The key and its type
  are unchanged, and no other line of the file changed.
- Finding for the operator, filed nothing (order: Not built): no code under
  `assemblyzero/` or `tools/` writes `parsed_scenarios`; its only reader is
  `validate_tests_mechanical.py`.
- Historical documents that name the deleted functions (`docs/lld/done/`,
  `docs/lineage/`, the 0908 ledger, earlier reports) are records and were not
  edited.

## Tests deleted with the dead functions (order decision 6)

- `tests/unit/test_scaffold_tests.py`: `TestParseLLDTestSection`,
  `TestInferModulePath`, `TestGenerateTestCode`, with their banners.
- `tests/unit/test_lld_parsing_chain.py`: the import of
  `parse_lld_test_section` and `test_scaffold_parse_lld_test_section`.
- `tests/unit/test_scaffold_tests_loud_failure.py`: the two
  `parse_lld_test_section` cases, the three `generate_test_code` cases and
  their helpers `_code_for` and `_run_generated` (no surviving test used
  either; `SCENARIO` and `_state` are used and stay). The module docstring
  lost two clauses whose sites are gone: a scenario emitted as `assert True`
  (as the order said) and an LLD with no Section 10 parsed as no scenarios
  (the site was `parse_lld_test_section`; a departure from the order, which
  named only the first, made for the same reason).

No version bump (0.1.0, as earlier batches). No gate-registry row or baseline
names a deleted function, and no return or `except` was added or removed in a
registered function.
