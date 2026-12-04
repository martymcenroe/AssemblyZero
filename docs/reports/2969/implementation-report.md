# Implementation report: batch D22 (issues 2969, 2970, 2990, 3049)

Four findings of the #2927 audit, each confirmed live on origin/main at 15766ac2 before any edit.

## 2969: the exact row join refused a criterion only when the outcome was absent

`assemblyzero/workflows/requirements/form_check.py`, `_check_rows_exact`, compared a row's outcome with its criterion by substring containment, so `the entry is not evicted` carried `evicted` and `unchanged` carried `changed`. The new `_carries_outcome` requires the outcome as whole words and refuses an occurrence whose clause has a negation (`not`, `never`, `no`, `cannot`, `nor`, or a word ending in `n't`) in the two words before it. A row whose outcome is itself negative (`not evicted`) still joins a criterion saying the same. The no-ID mode, which the module documents as the weaker join, is unchanged.

## 2970: the feedback block's round number came from a list that truncation shortens

`assemblyzero/workflows/requirements/feedback_window.py`: `FeedbackWindow` now carries `iteration` (the length of the whole verdict history) and `summaries_dropped`. `build_feedback_block` sets both on every path, including the one where the latest verdict alone exceeds the budget. `render_feedback_markdown` states `window.iteration` in the heading and, when summaries were dropped, adds `_N earlier verdict summary(s) omitted for length._` under it. A window with a latest verdict and no iteration count cannot state its round, so rendering it raises `ValueError` rather than guessing one.

## 2990: LLD sections were bounded by an unanchored `###` lookahead

`assemblyzero/workflows/requirements/nodes/validate_mechanical.py` gains `section_bounds`, which walks the document line by line, skips fenced code blocks, finds the heading that opens with the section number, and ends the section at the next heading outside a fence of the same depth or shallower. The four readers the issue and its comment name now use it: `parse_files_changed_table` (2.1), `extract_files_from_section` (the Definition of Done cross-check, section 12), `extract_mitigations_from_risks` (11) and `extract_function_names` (2.4). `ponder_rules.fix_directory_ordering`, which rewrites the Section 2.1 span it captures, uses the same bounds, as the issue asks; its unused `header` local went with the old match.

A `# comment` line inside a Python block in Section 2.4 does not end the section, because headings inside fences are skipped. A heading number must not continue into a longer one, so `2.1` no longer opens `2.10` or `2.1.1`.

## 3049: the five-line gate rejected only at one line

`assemblyzero/workflows/testing/nodes/implementation/parsers.py`, `validate_code_response`: the check is now `len(lines) < 5 and not short_ok`, the five lines its comment states, with the #473 exemption list (`__init__.py`, fixture paths, data and config extensions) unchanged. The repository holds one copy of the function; the other `len(lines) < 2` hit, in `tools/new_repo.py`, parses an App bundle and is unrelated.

Four existing tests fed a two-to-four-line `.py` file through the gate to reach a later check (import, dynamic import, conftest options, syntax). Each now gives the file a module docstring that takes it to five lines, so it still reaches the check it was written for: `test_implementation_gate_defects.py` (3 tests), `test_parsers_loud_failure.py` (1), `test_zero_needs_denominator.py` (1). `test_implement_code_size_gate.py::test_validate_code_response_small_files_exempt` tests the 50% rule's small-file exemption with a three-line file; it now writes `pkg/__init__.py`, which the length gate exempts, because no non-exempt file can be both five lines and under half of a ten-line base.
