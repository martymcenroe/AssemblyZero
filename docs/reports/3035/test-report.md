# Test report: batch D19 (issues 3035, 3045, 3048)

## New tests: 16

| File | Tests | Issue |
|------|-------|-------|
| `tests/unit/test_archive_active_segment_3035.py` | 5 | #3035 |
| `tests/unit/test_stdlib_underscore_3045.py` | 6 | #3045 |
| `tests/unit/test_retry_prompt_output_format_3048.py` | 5 | #3048 |

How the tests run, with no model, no nested Claude or agy, and nothing reaching GitHub:

- #3035: real files in pytest's tmp_path, archived by the real `archive_file_to_done`. The tests read the folder listings and file contents afterwards: a `reactive-tests/` folder and an `active-notes.md` file are left as they were; a real `active/` under `interactive/` moves to `done/`; under `active/repo/.../active/` only the innermost segment becomes `done/` and no top-level `done/` appears; a collision in `done/` keeps both files and leaves `active/` empty.
- #3045: `_is_stdlib_module` on invented and real underscore names, and the real `validate_imports` against a tmp_path repository with no `pyproject.toml`, so the target-environment probe has nothing to ask and starts no process. Invented `_helpers` and `_shared` imports are refused with their line numbers; `_thread`, `_collections_abc` and `_pytest` pass; an `_internal_helpers.py` on disk resolves.
- #3048: base prompts built by the real `build_single_file_prompt`, one with a completed `docs/guide.md` that carries `## Output Format`. The tests check that the retry ends with the prompt's own Output Format section, keeps every line of the base on both sides of the inserted error section, and places that section after the completed file and before the last heading. A one-heading prompt and a no-heading prompt are controls.

## Against the code on origin/main

The new tests were run in the worktree before any code change (log `tests-before-fix.txt` in the batch scratch folder). 9 of the 16 failed:

- #3035: 3 of 5 failed. Both substring paths were renamed in place with a timestamp and returned as archived; the nested path was moved into a top-level `done/` tree. The interactive-parent and collision tests passed, as controls.
- #3045: 3 of 6 failed. `_helpers` and `_shared` were reported stdlib and both imports passed validation. The real-stdlib, known-third-party and on-disk tests passed, as controls.
- #3048: 3 of 5 failed. The retry ended at the completed file's copy of the heading; the prompt's own format instructions were missing. The one-heading and no-heading tests passed, as controls.

## After the change

The 16 new tests, `tests/unit/test_issue_141.py`, `tests/unit/test_implement_code_retry.py` and the three audit tests (`tests/unit/test_fail_open_audit.py`, `tests/unit/test_gate_registry.py`, `tests/unit/test_audit_gate_hygiene_4248.py`): 151 passed, 0 failed (log `tests-after-fix.txt`).

## Full unit suite

`PYTHONUNBUFFERED=1 poetry run pytest tests/unit/ -q`, run once after the last code edit (log `full-suite.txt`): 17082 passed, 0 failed, 66 skipped, 7 deselected, 6 xfailed, in 9m 38s.
