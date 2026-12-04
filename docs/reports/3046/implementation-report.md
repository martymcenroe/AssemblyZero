# Implementation report: batch D32 (issues 3046, 3047)

Base: origin/main `d10b2461`. Branch `3046-d32-batch-prompt-fence-and-duplicate-context`.
Both issues were open with no comments; both were live at the base.

## 3046: the batch prompt names each file's own fence

`build_batch_file_prompt` (`assemblyzero/workflows/testing/nodes/implementation/prompts.py`)
computed each file's language tag and assigned it to `info`, `tag` and
`block_tag`, read none of them, and ended with an output example that showed a
single `python` fence for every file.

Batching is not Python-only: `routing.py` sends a file to the small seat by
line count (`SMALL_FILE_LINE_THRESHOLD = 50`) with no extension test, and
`orchestrator.py` batches up to five such files through
`build_batch_file_prompt(batch)`. So the issue's other branch (delete the three
lines and call the batch Python-only) was not taken.

Change:

- Under each file's marker, after the change type and description, one line
  names the fence and the content kind from `get_file_type_info`:
  ``Output it as a ```toml block containing the TOML configuration.`` For a
  file with no language tag (`.txt`, an unknown extension such as `Makefile`)
  the line asks for a plain fence with no language tag and names the
  descriptor (`text content`, `file content`).
- The `## Output Format` example keeps the marker but shows a bare fence and
  says the fence language is the one named under each file. Default chosen,
  reversible: a neutral example rather than none.
- The marker format line `Use the EXACT marker format: === FILE: <path> ===`
  is unchanged; the parser splits on the marker.
- The signature and the one caller are unchanged. The unused `block_tag`
  assignment is gone; the docstring says the fence follows each file.

What the parser does with the tag (the issue's "not established"):
`parse_batch_response` splits on the markers and calls `extract_code_block`
per file, which prefers a block whose tag matches the file and falls back to
the first non-empty block. A `python` fence on a `.json` file was therefore
still extracted, by the fallback: the harm was the instruction the model read,
not the extraction. With the per-file tag the preferred branch matches. A bare
fence parses too. The new round-trip tests pin both.

## 3047: the per-file prompt drops the five stable-content parameters

`build_single_file_prompt` still took `lld_content`, `test_content`,
`path_enforcement_section`, `context_content` and `repo_structure` after #643
moved them to `build_stable_system_prompt`. Four were never read. The fifth
wrote `## Additional Context` into every per-file message, byte for byte the
section the cached system prompt already carries. Both orchestrator calls
passed `context_content=state.get("context_content", "")` to the per-file
builder as well as to the system prompt, so the duplicate fired once per file
whenever context was given.

Decision A (default chosen, reversible): the issue's first requirement,
delete. The five parameters leave the signature and the docstring, and the
`if context_content:` block goes. The docstring's "Added ... parameter" notes
for #188, #288 and #445 give way to one sentence saying these moved to
`build_stable_system_prompt` in #643 and were removed here. The second
requirement's hand-written `TypeError` is not needed: a caller that passes a
removed keyword now gets Python's own `TypeError: ... unexpected keyword
argument '<name>'`, which a test pins for each of the five.

`lld_content` was the third required parameter. Every caller passed it by
keyword (the two orchestrator calls and every test call); a test reads the
orchestrator with `ast` and asserts no call passes positionally. No caller
exists outside `orchestrator.py` and the tests (a fixed-string grep of
`build_single_file_prompt` over `assemblyzero/`, `tools/` and `tests/`; the
two re-exports in `implementation/__init__.py` and `implement_code.py`
import the name and do not call it).

Call sites: the two `build_single_file_prompt(...)` calls in
`assemblyzero/workflows/testing/nodes/implementation/orchestrator.py` (the full
prompt and the pruned one) lose the five keyword arguments and keep
`filepath`, `file_spec`, `completed_files`, `repo_root` and `previous_error`.
The local variables stay: `build_stable_system_prompt` still reads them before
the file loop. No other line of `orchestrator.py` is touched.

`build_stable_system_prompt` keeps its `context_content` block: that is the
copy #643 caches.

## Not built

- `build_single_file_prompt` still shows a Modify file's existing contents,
  and the completed files under "Previously Implemented Files", in a `python`
  fence whatever the file is. Neither issue asks for it; it is one defect,
  filed as #4989.
- `extract_code_block`'s fence pattern is greedy and spans every fence in a
  file's block, so when a response carries two blocks under one marker the
  tag preference never sees the second one and the extracted text keeps the
  stray fence lines. Seen while writing the round-trip tests; already open as
  #3050, not changed here.

## Audits and lint

The fail-open, gate-registry and gate-hygiene audits pass (108). No `except`
added or removed, no halt site added, no baseline changed. `ruff check` on
the touched files adds no finding and removes one (F841, the unused
`block_tag` in `build_batch_file_prompt`); figures in the test report.

## Full unit suite

17412 passed, 66 skipped, 7 deselected, 6 xfailed, 0 failed (full unit suite, 599.38s)
