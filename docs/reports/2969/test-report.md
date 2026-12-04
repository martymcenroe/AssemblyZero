# Test report: batch D22 (issues 2969, 2970, 2990, 3049)

## New tests

Twenty-three tests in four files under `tests/unit/`. They run on real fixture text and real LLD strings; no test calls a model, starts a child agent or reaches GitHub.

| File | Tests | Covers |
|---|---|---|
| `test_form_check_negated_outcome_2969.py` | 5 | a criterion saying `not evicted` or `never evicted` for an `evicted` row is refused; `unchanged` for a `changed` row is refused; the fixture still joins all four rows; a `not evicted` row joins a `not evicted` criterion. |
| `test_feedback_window_iteration_2970.py` | 3 | round 7 with three summaries dropped renders `Iteration 7` and discloses three omitted; a latest verdict over budget on round 5 renders `Iteration 5` and discloses four; an untruncated round 3 discloses nothing. |
| `test_validate_mechanical_section_bounds_2990.py` | 8 | Files Changed stops at the next `##` section; a `###` in a table cell does not cut it; Section 2.4's function list stops at `##` and survives a `###` in a code comment; a fenced heading line does not end 2.4; Section 12 keeps files under its subsections and drops section 13's; Section 11 keeps mitigations under a subsection; directory ordering reads the whole 2.1 table and never rewrites a table outside 2.1. |
| `test_validate_code_short_3049.py` | 7 | a 2, 3 or 4 line `.py` module is refused (3); five lines pass; a four-line `__init__.py`, fixture file or `.toml` file passes (3). |

## Against the code on main

Run before any code change, log `data/scratch-2026-12-04-d22/new-tests-on-old-code.txt` in the primary checkout: 16 failed, 7 passed.

The seven that passed guard against the fix going too far, so they cannot fail on main: the two form-check controls, the fenced-heading case (main never stopped Section 2.4 at a `##`), five lines passing, and the three exemption cases.

## After the change

New tests, the existing tests of the changed modules and of every test file that calls `validate_code_response`, and the three audit tests (`test_fail_open_audit.py`, `test_gate_registry.py`, `test_audit_gate_hygiene_4248.py`): 641 passed, 6 failed, log `data/scratch-2026-12-04-d22/targeted-after-change.txt`. The six were the existing tests that fed a short `.py` file through the gate, described in the implementation report. After their inputs were padded, those four files and the new tests: 110 passed, 0 failed, log `data/scratch-2026-12-04-d22/targeted-rerun.txt`.

## Ruff

`ruff check` on the five changed modules, the four changed test files and the four new test files: 18 findings, all in pre-existing files. The same nine pre-existing files on origin/main give 19; the one fewer is the unused `header` local removed from `ponder_rules.py`. The change adds none.

## Full unit suite

`PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q`, log `data/scratch-2026-12-04-d22/full-suite.txt`: figures pending the run.
