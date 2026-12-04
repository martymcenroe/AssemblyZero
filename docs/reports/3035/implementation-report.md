# Implementation report: batch D19 (issues 3035, 3045, 3048)

Three findings of the #2927 audit in the testing workflow's nodes, each confirmed against the code on origin/main at 81d3a05b before any change.

## #3035: archive_file_to_done reads `active` as a path segment

`assemblyzero/workflows/testing/nodes/finalize.py`, `archive_file_to_done`.

On main the guard was `"active" not in str(active_path)` and the destination was built with `str.replace("/active/", "/done/")`. A path with the letters `active` and no `active` directory (`reactive-tests/x.md`, `active-notes.md`) passed the guard, kept its own path as the destination, and the collision branch renamed it in place with a timestamp and reported it archived. The replacement also changed every `/active/` in the path, so a checkout under a folder named `active/` was moved into a sibling tree named `done/`.

Now the guard and the destination come from one decomposition, `active_path.parts`. The guard asks whether a directory segment (the file name excluded) is exactly `active`; the destination replaces only the innermost such segment with `done`. The destination differs from the source in that segment, so the collision branch can no longer name the file it is moving. The skip message is unchanged, so `test_issue_141.py::test_040` still reads it.

## #3045: `_is_stdlib_module` no longer passes every underscore name

`assemblyzero/workflows/testing/nodes/implementation/import_validator.py`, `_is_stdlib_module`.

On main it returned `module_top in _STDLIB_MODULES or module_top.startswith("_")`. `sys.stdlib_module_names` already lists every underscore stdlib module, so the second clause passed only names that are not stdlib, and a hallucinated `import _helpers` skipped the disk probe. The clause is removed. `_pytest` still passes through `_KNOWN_THIRD_PARTY`, and an underscore module the repository has still resolves through `_resolve_internal_import`.

## #3048: the retry prompt keeps every line of its base

`assemblyzero/workflows/testing/nodes/implementation/prompts.py`, `build_retry_prompt`.

On main the base prompt was split on `## Output Format` with no maxsplit and only the first two pieces were joined back. `build_single_file_prompt` shows the most recent completed file in full before its own Output Format section, so a completed file carrying the heading made the prompt's own section the third piece, and the retry dropped it: the format instructions were lost on the attempt that exists because the last response was malformed.

The issue proposed `split(..., 1)`. That keeps every line, but it puts the error section at the first occurrence, inside the completed file's code fence. The change uses `rpartition`, which also keeps every line and puts the error section before the prompt's own section, the last one, as the code's comment says it should. A prompt with one occurrence or none is built exactly as before.

## Left out

- left open: #3049. The issue says itself that which half is wrong (the comment's five lines or the code's one) is a decision, not a fact. Raising the gate to five lines would refuse two-to-four-line files the exemption list does not name; keeping one line changes no behaviour and so has no test that fails on main. Both readings need the operator's ruling, so nothing was changed or posted.

## Lint

`ruff check` on the three changed modules reports the same four findings as the same files on origin/main (two DTZ005 in `finalize.py`, I001 and F841 in `prompts.py`); the change adds none. The new test files are clean. Repository-wide findings are tracked in #3804 and #4671, and the F841 in `build_batch_file_prompt` in #3046.

## Version

No distributable package's behaviour changes; the version stays 0.1.0.
