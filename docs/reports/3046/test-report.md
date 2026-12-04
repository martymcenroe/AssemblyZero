# Test report: batch D32 (issues 3046, 3047)

Base: origin/main `d10b2461`. Logs are in the batch's scratch folder.

## Against the untouched code

`before-fix.txt`: the two new files, the rewritten `test_tdd_context_injection.py`
and `test_batch_file_generation.py`: 16 failed, 21 passed.

- 3046: 5 failed. Each per-file test failed because no file's block named a
  fence or a descriptor; the example test failed on the `python` fence; the
  round trip that reads the tag from the prompt found none. The wrong-tag
  fallback guard and the marker-line guard passed, as the order said.
- A sixth 3046 failure, two blocks under one marker with the matching tag
  second, came from `extract_code_block`'s greedy fence pattern spans
  both blocks. That is the parser, not this issue: the case was removed and
  the defect is named in the implementation report.
- 3047: 8 failed in the new file (the context-once test, the `ast` call-site
  test, the five removed keywords, the signature test); the `ast` test named
  the keywords at both orchestrator calls. The two rewritten
  `test_tdd_context_injection.py` cases failed because the per-file builder
  still required `lld_content`.

## New test files

- `tests/unit/test_batch_prompt_file_tags_3046.py`: toml, json and python
  each under its own marker in order (a); markdown and yaml (b); a bare fence
  with `text content` and `file content` for `.txt` and `Makefile`, and no
  `python` anywhere in that prompt (c); no `python` fence in the example for a
  batch with no `.py` file, and the example's fences are bare (d); the marker
  format line kept; a round trip through the real `parse_batch_response`
  with the tag read from the prompt for `.json`, `.py` and `.txt` (e), and the
  wrong-tag fallback guard (e).
- `tests/unit/test_single_file_prompt_no_dead_params_3047.py`: the context
  reaches the pair once, in the system prompt (a); an `ast` read of
  `orchestrator.py` finds the two `build_single_file_prompt` calls, neither
  positional, neither passing a removed keyword (b); each removed keyword
  raises `TypeError` naming it (c); the signature holds none of the five (d);
  the system prompt's context section, built by hand, appears once between
  the repository structure and the tests (f). Case (e), the per-file content
  that stays, is `TestSingleFilePromptExcludesStableContent` in
  `test_stable_system_prompt.py` and is not repeated.

The five existing `TestBuildBatchFilePrompt` tests (f, 3046) pass unchanged.

## Existing tests edited

- `tests/unit/test_tdd_context_injection.py` `TestContextInPrompt`, rewritten
  stricter: `test_context_injected_into_prompt` asserted the context was in
  the per-file prompt, which is the duplicate 3047 removes; it now asserts
  the context is in the system prompt once and not in the per-file prompt.
  `test_no_context_section_when_empty` now checks the system and per-file
  prompts together. The system-prompt-only checks stay in
  `test_stable_system_prompt.py` and are not repeated.

## After each fix

- 3046: `after-3046.txt`, the new file and `test_batch_file_generation.py`:
  19 passed.

## Audits and lint

## Full unit suite

SUITE_PENDING
