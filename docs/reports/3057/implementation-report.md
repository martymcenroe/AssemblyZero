# Implementation report: issues 3057, 3058 and 3060 (batch D42)

Base: origin/main `a56a961c` (batch D39 landed, PR #5012). Lead issue: 3057.

## What changed

- `assemblyzero/workflows/testing/nodes/implementation/prompts.py` (#3057): `build_stable_system_prompt` takes one new keyword, `batch: bool = False`, after `context_content`. With `batch=True` only the first line changes, to `You are a file generator. You will be given SEVERAL files to implement from an LLD specification. Output each one after its exact` `=== FILE: <path> ===` `marker line, each in a single fenced code block, in the order given. No prose.` The body (LLD, platform section, paths, repo tree, context, tests) is the same text for both. With the default the prompt is byte for byte what it was.
- `assemblyzero/workflows/testing/nodes/implementation/orchestrator.py` (#3057): inside `if batch_specs:`, before the batch loop, `batch_system_prompt` is built once from the same five arguments as `stable_system_prompt` plus `batch=True`. The batch call passes it as `system_prompt=` and no longer passes `file_path=batch_paths[0]` (with a system prompt supplied, `claude_client.py` never reads it). D39's `response, api_error, *_verdict =` unpack is kept word for word. The per-file calls still get `stable_system_prompt`.
- Consequence (#3057): Anthropic's prompt cache is keyed on the prefix, and the two system prompts differ in their first sentence, so the batch calls do not share a cache entry with the per-file calls. They share one among themselves, since every batch of a run gets the same string. The issue asks for "a batch-specific opening" on the stable body and accepts this.
- `assemblyzero/workflows/testing/nodes/implementation/context.py` (#3058): `estimate_context_tokens(lld_content, completed_files, system_prompt="")`. A non-empty `system_prompt` replaces the LLD term (the LLD is inside it; counting both would count it twice); the completed-file term is unchanged. The default behaves as before.
- `orchestrator.py` (#3058): the token halt passes `stable_system_prompt` as the third positional argument, so a test corpus or repo tree that makes the request too large now halts. The 180,000-token halt, its reason and the 150,000-token warning are unchanged. The per-file spec text, built after that point, is a few hundred characters and is not counted.
- `orchestrator.py` (#3058): new constant `CODE_GEN_REQUEST_CAP = 600_000` characters, the whole request (system prompt plus user message). The per-file guard now prunes when `len(prompt) > CODE_GEN_PROMPT_CAP` (the old guard, kept) or `len(stable_system_prompt) + len(prompt) > CODE_GEN_REQUEST_CAP`. The `[PRUNE]` line prints the request before and after and both caps. When the request is still over the cap after pruning, one `[WARN]` line names the system prompt's size as the bulk this guard cannot prune. It halts nothing and adds no `return`, `raise` or `except`.
- `orchestrator.py` (#3060): `_mock_implement_code` records `completed_files` under `impl_path.relative_to(repo_root).as_posix()`, the path it wrote, instead of the literal `assemblyzero/issue_{issue_number}_impl.py`.

## Decisions

1. #3057: a `batch` keyword on `build_stable_system_prompt` changes the opening only. A generic opening shared by both paths would keep one cache entry but would change every per-file call and the prompt several tests pin.
2. #3058: the request cap is a new constant, 600,000 characters: the 150,000-token figure at which the same function already warns, at four characters a token. The prune starts where the warning does, and the 180,000-token halt (720,000 characters) stays above it. This value was not measured on a real request (no run was instrumented); the figure to read from a real run is the new `[PRUNE]` line.
3. #3058: `CODE_GEN_PROMPT_CAP` keeps 60,000, because `edit_script_fix.LARGE_FILE_CHARS` is pinned to half of it (`edit_script_fix.py` 111-116; `tests/unit/test_n4_large_file_edit_script.py` 193).
4. #3058: `CODE_GEN_REQUEST_CAP` is not added to the package's export lists; `tests/unit/test_implement_code_shim_exports.py` requires only that `__all__` match what is importable, and names no constant.
5. #3058 requirement 4 (pruning the system prompt) is not built; see Deferred.
6. #3060: the path is derived from the written file (the issue's better form), not an interpolated literal.
7. The existing `test_mock_implement_code` is left alone; the new assertions live in the new test file.

## Departures from the order

1. Test (b) passes `batch=False` explicitly, so it failed on the untouched code (TypeError) rather than passing; it still pins the default prompt's opening and that `batch=False` equals the default.

## Deferred, for the lander to file

- Nothing prunes the system prompt, which holds the LLD, the tests, the repo tree and the context and is now the bulk of a code-generation request. The guard in `orchestrator.py` can only drop `completed_files`. Which of the system prompt's parts to cut is an open design choice (#3058 requirement 4).

## Not measured

How large a real request is; how often a real batch response failed to parse before this change.

## Untouched

The sites #3059 names (the freeze test, the failed-patch guard, `real_test_files`, the two `repo_root / "tests"` joins); `claude_client.py`; `CODE_GEN_PROMPT_CAP`; `LARGE_FILE_CHARS`. No edit lands next to a #3059 site.

## Version

0.1.0, unchanged, as in earlier batches.

## Full suite

17617 passed, 66 skipped, 7 deselected, 6 xfailed, 0 failed (682.00s)
