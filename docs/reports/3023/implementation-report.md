# Implementation report: batch D30 (issues 3023, 3025, 3026)

Batch D30 fixes three decisions in N8, the documentation node,
`assemblyzero/workflows/testing/nodes/document.py`. Base: origin/main
`eb461b18`. Line numbers below are origin/main's unless marked.

## Issue 3023: `is_cli_tool` decides on path components

Before: `return any("tools/" in f or "cli" in f.lower() for f in impl_files)`
(line 118). Every `*client*.py` holds the letters `cli`, so a build touching
`assemblyzero/core/gemini_client.py`, `assemblyzero/utils/github_metrics_client.py`
or `assemblyzero/utils/llm_client.py` got the 907/908 c/p document pair for a
command that does not exist.

After: a file is a CLI entry point when `"tools"` is in
`PurePosixPath(f.replace("\\", "/")).parts[:-1]`, its directory components.
`PurePosixPath` is imported beside `Path`; the docstring says the test is on
path components.

- Default chosen (reversible): the final component is excluded, so a file
  named `tools` (or `src/tools.py`) does not count; only a directory named
  `tools` does.
- Behaviour change beyond the issue's example: the old `"tools/" in f` also
  matched `mytools/x.py`; the component test matches `src/tools/x.py` and not
  `mytools/x.py`. A Windows-spelled `tools\run.py` now counts through the
  backslash replacement (the old test missed it).
- Not built (default chosen, reversible): an explicit marker for a CLI entry
  point outside `tools/`. The issue makes it conditional ("if ... needs to
  count") and nothing in the repository shows one that does; the existing
  `<!-- doc-scope: ... -->` mechanism is unchanged. An LLD that needs one is a
  new issue.
- Not changed: the sibling `workflow` substring tests in
  `is_operational_feature`, `should_generate_wiki` and `detect_doc_scope`. The
  issue files them as context, not as requirements, and the audit never
  measured how often the word appears in real LLDs.

## Issue 3025: `extract_feature_name` takes the first heading

Before: `re.search(r"#\s*(?:\d+\s*-\s*)?(.*?)(?:\n|$)", lld_content)`
(line 158): no line anchor, whitespace after the hash optional, so
an issue reference in a paragraph, a colour literal `#F73923` or
`Issue #93: ...` named the feature,
and a `##` heading kept its second `#` in the name.

After: `re.search(r"^#{1,3}[ \t]+(?:\d+[ \t]*[-–][ \t]*)?(.+)$", lld_content, re.MULTILINE)`.

- Default chosen (reversible): the issue's pattern with `[ \t]*` where it has
  `\s*` around the dash, because `\s*` can run across a newline and promote
  the next line to the title for a heading like `# 42 -`.
- Kept: the `LLD`/`Feature`/`Issue` prefix strip (line 162), the
  `len(title) > 3` test, and the `Feature-{issue_number}` fallback (166-168).
  The first heading wins; a first heading whose text is too short falls to
  the fallback, not to the next heading, as before.
- Not built: skipping `#` lines inside a fenced code block. The issue does not
  ask for it, and an LLD's title comes first.
- Seen, not changed: a heading holding only a number and a dash (`# 42 -`)
  now names the feature `42 -` (four characters pass the `len(title) > 3`
  test); before, the next line became the name. The issue's pattern gives the
  same; the test pins only that the next line is not promoted.

## Issue 3026: the "already listed" check reads the Features list

Requirement 2 (distinct outcomes) was met before this batch by PR #4428
(`91bcd78b`): a missing README raises `FileNotFoundError` (lines 210-214),
`_readme_update` returns `(bool, note)` with "updated" (245), "no update
needed" (223) and "{readme_path} has no Features section, so no entry was
added" (247), and `document()` prints the note (405-408). Not rebuilt.

Requirement 1 was unmet: `if feature_name.lower() in readme_content.lower():
return False, "no update needed"` (221-223) ran on the whole file, before the
Features match, so a hit in prose, a badge or an install block skipped the
entry. Fix, each default reversible:

1. The whole-file test is deleted. The Features match runs first; no match
   returns the no-Features note unchanged, so a README that names the feature
   only in its prose and keeps no Features section says "no Features section".
2. With a match, only the list (`match.group(2)`) is searched, for an entry
   whose name is the feature's:
   `^[ \t]*[-*][ \t]+(?:\*\*)?NAME(?:\*\*)?[ \t]*(?:$|[-:–—])` with
   `re.MULTILINE | re.IGNORECASE` and `NAME` = `re.escape(feature_name)`.
   The issue's snippet requires the bold form `**name**`; the bold is optional
   here because the two existing pins of "already there"
   (`test_update_readme_already_mentioned`, `- Existing Feature`, and
   `test_a_readme_that_already_names_the_feature_needs_no_update`,
   `- Widget workflow`) list the name plain, and would otherwise get a
   duplicate entry.
3. Trailing rule chosen: after the name (and an optional closing `**`), the
   line ends, or a dash, en dash, em dash or colon begins the description,
   with spaces or tabs allowed before it. A longer entry name that begins with
   the feature's (`- Widget workflow engine`) is a different entry, so the
   feature's own entry is added; counting it as listed would be the silent
   skip the issue reports.
4. Already listed returns `False` with the note
   `no update needed: <feature_name> is already listed under Features`. The
   prefix `no update needed` is kept, so the printed `README: no update
   needed` that `test_document_loud_failure.py` pins stays true.
5. `update_readme` still returns a bool, no signature change; its docstring
   says `False` covers "already listed" and "no Features section" and points
   at `_readme_update` for which. The state key `doc_readme_updated` stays a
   bool.

## Baselines and audits

No `except` added or removed, no halt site, `document()` not changed. The
three baselines (`fail_open_baseline.json`, `loud_failure_baseline.json`,
`gate_registry_baseline.json`) are unchanged.

## Full unit suite

Run on the branch rebased onto origin/main 7c01f1cf, in the worktree: 17355 passed, 66 skipped, 7 deselected, 6 xfailed, 0 failed, 37 warnings in 740.49s (exit code 0).
