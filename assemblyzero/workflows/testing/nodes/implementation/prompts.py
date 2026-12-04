"""Prompt construction for code generation.

Builds prompts for single-file generation, diff-based generation, and retries.
"""

import sys
from pathlib import Path

from assemblyzero.utils.file_type import get_file_type_info

from .context import summarize_file_for_context


# Issue #309: Maximum retry attempts per file
MAX_FILE_RETRIES = 2


def build_stable_system_prompt(
    lld_content: str,
    repo_structure: str = "",
    path_enforcement_section: str = "",
    test_content: str = "",
    context_content: str = "",
    batch: bool = False,
) -> str:
    """Build the stable system prompt that is identical across all files.

    Issue #643: Content that doesn't change per-file goes here so Anthropic's
    prompt caching can reuse it. The system prompt is sent once and cached;
    files 2+ read from cache at 10% cost.

    Issue #3057: the batch call (#647) asks for several files under
    ``=== FILE: path ===`` markers, so it gets its own opening sentence on
    the same stable body. Only the first line differs; the batch calls share
    one cache entry among themselves, not with the per-file calls.

    Args:
        lld_content: The full LLD specification.
        repo_structure: Repository directory tree for path grounding.
        path_enforcement_section: Allowed-paths prompt section.
        test_content: Test file content that must pass.
        context_content: Injected architectural context.
        batch: Open with the several-files instruction of the batch call.

    Returns:
        System prompt string containing all stable content.
    """
    if batch:
        opening = (
            "You are a file generator. You will be given SEVERAL files to "
            "implement from an LLD specification. Output each one after its "
            "exact `=== FILE: <path> ===` marker line, each in a single fenced "
            "code block, in the order given. No prose."
        )
    else:
        opening = (
            "You are a file generator. You will be given a file to implement "
            "from an LLD specification."
        )
    prompt = f"""{opening}

## LLD Specification

{lld_content}

## Platform Correctness

Generated code and tests run on Windows, macOS, and Linux. Both must be
platform-independent (Issue #1841):

- Never assert on hardcoded path separators. Compare `pathlib.Path` objects
  (`assert path == Path.home() / ".app" / "cfg.json"`), never separator-laden
  strings.
- Monkeypatching `sys.platform` does NOT change `pathlib`'s flavour: on
  Windows, `Path` still renders with backslashes, so
  `str(path).endswith("dir/file.json")` can NEVER pass there.
- If the specification's test code contains a platform-dependent assertion,
  implement the platform-independent equivalent that preserves the same
  behavioral claim — do not transcribe the broken assertion verbatim.

"""

    if path_enforcement_section:
        prompt += path_enforcement_section + "\n"

    if repo_structure:
        prompt += f"""## Repository Structure

The actual directory layout of this repository:

```
{repo_structure}
```

Use these real paths — do NOT invent paths that don't exist.

"""

    if context_content:
        prompt += f"""## Additional Context

{context_content}

"""

    if test_content:
        prompt += f"""## Tests That Must Pass

```python
{test_content}
```

"""

    return prompt


def build_single_file_prompt(
    filepath: str,
    file_spec: dict,
    completed_files: list[tuple[str, str]],
    repo_root: Path,
    previous_error: str = "",
) -> str:
    """Build per-file user message prompt.

    Issue #643: Stable content (LLD, repo structure, path enforcement, tests,
    context) lives in build_stable_system_prompt(), sent once and cached.
    This function builds only per-file content. Issue #3047 removed the
    lld_content, test_content, path_enforcement_section, context_content and
    repo_structure parameters (#188, #288, #445) that #643 moved there: four
    were ignored and context_content was written twice.
    """

    change_type = file_spec.get("change_type", "Add")
    description = file_spec.get("description", "")

    prompt = f"""# Implementation Request: {filepath}

## Task

Write the complete contents of `{filepath}`.

Change type: {change_type}
Description: {description}

"""

    # Include existing file content if modifying. #3585: a read that fails
    # stops here with an ERROR line naming the file; it used to be passed
    # over, and the model was asked to modify a file it was never shown.
    if change_type.lower() == "modify":
        existing_path = repo_root / filepath
        if existing_path.exists():
            try:
                existing_content = existing_path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as exc:
                print(
                    f"ERROR [N4] could not read {existing_path} (the Modify "
                    f"file the prompt must show): {type(exc).__name__}: {exc}",
                    file=sys.stderr, flush=True,
                )
                raise
            prompt += f"""## Existing File Contents

The file currently contains:

```python
{existing_content}
```

Modify this file according to the LLD specification.

"""

    # Issue #373: Include previously completed files with trimmed context.
    # Only the most recent file (N-1) gets full content for continuity.
    # All earlier files get signature-only summaries to reduce prompt size.
    if completed_files:
        prompt += "## Previously Implemented Files\n\n"
        prompt += "These files have already been implemented. Use them for imports and references:\n\n"
        for idx, (prev_path, prev_content) in enumerate(completed_files):
            is_most_recent = (idx == len(completed_files) - 1)
            if is_most_recent:
                # Most recent file: full content for continuity
                prompt += f"""### {prev_path} (full)

```python
{prev_content}
```

"""
            else:
                # Earlier files: signatures only to save context
                summary = summarize_file_for_context(prev_content, filepath=prev_path)
                prompt += f"""### {prev_path} (signatures)

```python
{summary}
```

"""

    # Include previous error if this is a retry... wait, no retries!
    # Actually we might loop back from green phase failure, so include error context
    if previous_error:
        prompt += f"""## Previous Attempt Failed — Fix These Specific Errors

The previous implementation failed these tests:

```
{previous_error}
```

Read the error messages carefully and fix the root cause in your implementation.

"""

    # Issue #447: File-type-aware output format
    info = get_file_type_info(filepath)
    tag = info["language_tag"]
    descriptor = info["content_descriptor"]
    block_tag = tag if tag else ""

    prompt += f"""## Output Format

Output ONLY the file contents. No explanations, no markdown headers, just the {descriptor}.

```{block_tag}
# Your {descriptor} here
```

IMPORTANT:
- Output the COMPLETE file contents
- Do NOT output a summary or description
- Do NOT say "I've implemented..."
- Just output the {descriptor} in a single fenced code block
"""

    return prompt


def build_diff_prompt(
    lld_content: str,
    existing_content: str,
    test_content: str,
    file_path: str,
) -> str:
    """Build prompt requesting FIND/REPLACE diff format.

    Issue #324: For large files, request targeted changes instead of
    full file regeneration.

    Args:
        lld_content: The LLD specification.
        existing_content: Current file content.
        test_content: Test code that must pass.
        file_path: Path to the file being modified.

    Returns:
        Prompt string for diff-based generation.
    """
    prompt = f"""# Modification Request: {file_path}

## Task

Modify the existing file using FIND/REPLACE blocks. Do NOT output the entire file.

## LLD Specification

{lld_content}

## Current File Content

```python
{existing_content}
```

"""

    if test_content:
        prompt += f"""## Tests That Must Pass

```python
{test_content}
```

"""

    prompt += """## Output Format

Output ONLY the changes using this FIND/REPLACE format:

### CHANGE 1: Brief description of what this change does
FIND:
```python
exact code to find
```

REPLACE WITH:
```python
replacement code
```

### CHANGE 2: Next change description
FIND:
```python
...
```

REPLACE WITH:
```python
...
```

CRITICAL RULES:
1. Do NOT output the entire file - only the FIND/REPLACE blocks
2. Each FIND block must match EXACTLY in the current file
3. Include enough context in FIND to be unambiguous (unique match)
4. Number your changes: CHANGE 1, CHANGE 2, etc.
5. Describe what each change does in the header
"""

    return prompt


def build_retry_prompt(base_prompt: str, validation_error: str, attempt: int) -> str:
    """Augment the base prompt with error context from previous attempt.

    Issue #309: Include validation error to help Claude self-correct.

    Args:
        base_prompt: The original prompt for this file.
        validation_error: Error message from the failed attempt.
        attempt: Current attempt number (1-indexed for display).

    Returns:
        Modified prompt with error feedback section.
    """
    error_section = f"""

## Previous Attempt Failed (Attempt {attempt}/{MAX_FILE_RETRIES})

Your previous response had an error:

```
{validation_error}
```

Please fix this issue and provide the corrected, complete file contents.
IMPORTANT: Output the ENTIRE file, not just the fix.
"""

    # Insert error section before the prompt's own Output Format section, its
    # last one. #3048: a completed file shown in full can carry the heading
    # too; an unbounded split kept two pieces and dropped the rest, which was
    # the format instructions themselves.
    if "## Output Format" in base_prompt:
        head, _, tail = base_prompt.rpartition("## Output Format")
        return head + error_section + "\n## Output Format" + tail
    else:
        return base_prompt + error_section


def build_batch_file_prompt(file_specs: list[dict]) -> str:
    """Build a prompt requesting multiple small files in a single call.

    Issue #647: Batch small/boilerplate files to reduce API call overhead.
    Each file is delimited by ``=== FILE: path ===`` markers.

    Issue #3046: the fence follows each file. Batching takes the small files,
    so a batch can hold ``.toml``, ``.json``, ``.md`` or ``.yml`` files; each
    one is asked for in its own fence language and as its own content kind
    (#447), and the output example shows a bare fence, not a ``python`` one.

    Args:
        file_specs: List of file spec dicts with 'path', 'change_type', 'description'.

    Returns:
        Prompt string requesting all files with clear delimiters.
    """
    prompt = "# Batch Implementation Request\n\n"
    prompt += "Generate the following files. Separate each file with the exact marker shown.\n\n"

    for spec in file_specs:
        path = spec["path"]
        change_type = spec.get("change_type", "Add")
        description = spec.get("description", "")
        info = get_file_type_info(path)
        tag = info["language_tag"]
        descriptor = info["content_descriptor"]

        prompt += f"=== FILE: {path} ===\n"
        prompt += f"Change type: {change_type}\n"
        prompt += f"Description: {description}\n"
        if tag:
            prompt += f"Output it as a ```{tag} block containing the {descriptor}.\n\n"
        else:
            prompt += f"Output it as a plain ``` block, with no language tag, containing the {descriptor}.\n\n"

    prompt += """## Output Format

For EACH file, output the marker line followed by a fenced code block. The
fence language is the one named under each file above:

=== FILE: path/to/file ===
```
file contents here
```

IMPORTANT:
- Use the EXACT marker format: === FILE: <path> ===
- Output COMPLETE file contents in each code block
- No explanations between files
"""

    return prompt
