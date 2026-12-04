"""Parsing and validation utilities for code generation responses.

Mechanical validation — no LLM judgment.
"""

import ast
import re
import sys
from collections.abc import Callable
from pathlib import Path

from assemblyzero.telemetry import emit
from assemblyzero.utils.file_type import get_language_tag

from .schema_keywords import schema_keyword_problem


def final_newline_as_before(code: str, prior_text: str) -> str:
    """`code`, ending the way the file it replaces ended (#4513).

    `extract_code_block` strips a reply, so a real run took the final newline
    off all seven files it modified and failed the target's lint test on them.
    A file that had none keeps none, since adding one is a change nobody
    asked for, and a new file ends in a newline.
    """
    body = code.rstrip("\n")
    if prior_text and not prior_text.endswith("\n"):
        return body
    return body + "\n" if body else body


def extract_code_block(response: str, file_path: str = "") -> str | None:
    """Extract code block content from response.

    Issue #447: File-type-aware extraction. Prefers blocks matching the
    expected language tag, falls back to any fenced block.

    Args:
        response: Claude's raw response text.
        file_path: File path to determine expected language tag.
            Empty string accepts any fenced block (backward compat).

    Returns:
        The content of the best-matching code block, or None if no valid block found.
        Does NOT trust any file path Claude puts in the response.
    """
    # Issue #310: Use greedy line-anchored pattern to handle nested code blocks correctly.
    # Captures (language_tag, content) pairs.
    pattern = re.compile(r"^```(\w*)\s*\n(.*)^```", re.DOTALL | re.MULTILINE)

    expected_tag = get_language_tag(file_path) if file_path else ""
    best_match: str | None = None
    fallback_match: str | None = None

    for match in pattern.finditer(response):
        tag = match.group(1).lower()
        content = match.group(2).strip()

        # Skip empty blocks
        if not content:
            continue

        # If first line is a # File: comment, strip it (we don't trust it)
        lines = content.split("\n")
        if lines[0].strip().startswith("# File:"):
            content = "\n".join(lines[1:]).strip()

        # Must have actual content
        if not content:
            continue

        # Prefer block matching expected tag
        if expected_tag and tag == expected_tag and best_match is None:
            best_match = content
        elif fallback_match is None:
            fallback_match = content

    return best_match or fallback_match


#: The ways a file can import a module by a name it computes, by family
#: (#4521). Each is how a refused import was written back in on a real run,
#: or the next spelling of the same thing.
_DYNAMIC_ATTRIBUTES = {("importlib", "import_module"): "import_module", ("sys", "modules"): "sys.modules"}
_DYNAMIC_NAMES = {"__import__": "__import__"}

#: What the spec says when it asks for one of them.
_DYNAMIC_SPEC_WORDS = {
    "import_module": ("import_module",),
    "sys.modules": ("sys.modules", "import modules"),
    "__import__": ("__import__",),
}


def dynamic_imports(code: str) -> list[tuple[int, str]]:
    """(line, family) of every dynamic import `code` makes (#4521). A word in
    a string or a comment is not one. `code` must parse; SyntaxError otherwise.
    """
    found: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(code)):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and (node.value.id, node.attr) in _DYNAMIC_ATTRIBUTES
        ):
            found.append((node.lineno, _DYNAMIC_ATTRIBUTES[(node.value.id, node.attr)]))
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
            for alias in node.names:
                family = _DYNAMIC_ATTRIBUTES.get((node.module, alias.name))
                if family:
                    found.append((node.lineno, family))
        elif isinstance(node, ast.Name) and node.id in _DYNAMIC_NAMES:
            found.append((node.lineno, _DYNAMIC_NAMES[node.id]))
    return sorted(set(found))


def _dynamic_imports_added(
    code: str, base_text: Callable[[], str], spec_text: str, filepath: str,
) -> str:
    """The refusal for a dynamic import the file did not have, or "" (#4521).

    On a real run the import check refused `import numpy as np`, which the
    file already had, and the retry wrote `np = importlib.import_module(
    "numpy")` to get past it, then `sys.modules.get("numpy") or ...`. Both
    passed every test. A family the file already used, or one the spec asks
    for, is not refused.
    """
    found = dynamic_imports(code)
    if not found:
        return ""
    had = {family for _, family in dynamic_imports(_parsed_base(base_text(), filepath))}
    added = [
        (line, family) for line, family in found
        if family not in had
        and not any(word in spec_text for word in _DYNAMIC_SPEC_WORDS[family])
    ]
    if not added:
        return ""
    named = ", ".join(f"{family} (line {line})" for line, family in added)
    return (
        f"Dynamic import added where the file had none: {named}. Import the "
        f"module with a plain import statement. An import the file already "
        f"had, or one the target's environment provides, is not refused (#4521)."
    )


def _parsed_base(base_text: str, filepath: str) -> str:
    """`base_text`, once it is known to parse; "" stays "".

    A base that does not parse cannot say what it already did, and the check
    stops on an ERROR line naming it rather than guess (ADR 0236).
    """
    try:
        ast.parse(base_text)
    except SyntaxError as exc:
        print(
            f"ERROR [N4] {filepath}: the file before this write does not parse "
            f"(line {exc.lineno}: {exc.msg}), so what it already did cannot be "
            f"read (#4521)",
            file=sys.stderr, flush=True,
        )
        raise
    return base_text


def _base_on_disk(repo_root: str, filepath: str) -> str:
    """The file as it stands before this write, or "" when there is none.

    N4 hands the validator no base for a file the LLD calls Add that the base
    already ships, so the base is read from the tree. A file that is there and
    cannot be read raises, naming it.
    """
    if not repo_root:
        return ""
    path = Path(repo_root) / filepath
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def validate_code_response(
    code: str, filepath: str, existing_content: str = "", repo_root: str = "",
    planned_paths: list[str] | None = None, spec_text: str = "",
) -> tuple[bool, str]:
    """Mechanically validate code. No LLM judgment.

    `planned_paths` is the plan's file list (#2883): an import of a file the
    plan is about to write resolves even though it is not on disk yet.

    `spec_text` is the run's spec. What it asks for is never refused: a dynamic
    import it names (#4521), or a JSON Schema key it quotes (#4522).

    Returns (valid, error_message).
    """
    if not code:
        return False, "Code is empty"

    if not code.strip():
        return False, "Code is only whitespace"

    # Minimum line threshold (5 lines for non-trivial files). Issue #3049: the
    # rejection fires below five, as stated; it used to fire only at one line.
    lines = code.strip().split("\n")
    # Issue #473: allow short files for __init__.py, fixtures, configs, data
    short_ok = (
        filepath.endswith("__init__.py")
        or "/fixtures/" in filepath.replace("\\", "/")
        or filepath.endswith((".json", ".yaml", ".yml", ".toml", ".txt", ".csv"))
    )
    if len(lines) < 5 and not short_ok:
        return False, f"Code too short ({len(lines)} lines)"

    # Issue #587: Mechanical File Size Safety Gate
    if existing_content:
        existing_lines = existing_content.strip().split("\n")
        # Only apply check if existing file is non-trivial (>10 lines)
        if len(existing_lines) > 10:
            new_lines = len(lines)
            if new_lines < len(existing_lines) * 0.5:
                emit("quality.gate_rejected", repo="", metadata={"filepath": filepath, "type": "size_gate", "error": "drastic_shrink"})
                return False, f"Mechanical Size Gate: File shrank drastically from {len(existing_lines)} lines to {new_lines} lines. You must output the ENTIRE file without using placeholders."

    def base_text() -> str:
        """The file before this write, read only when a check needs it."""
        return existing_content or _base_on_disk(repo_root, filepath)

    # #4522: a JSON Schema keeps to its draft's keywords.
    if filepath.endswith(".json"):
        problem = schema_keyword_problem(code, base_text, spec_text, filepath)
        if problem:
            return False, problem

    # Python syntax validation
    if filepath.endswith(".py"):
        try:
            ast.parse(code)
        except SyntaxError as e:
            return False, f"Python syntax error: {e}"

        added = _dynamic_imports_added(code, base_text, spec_text, filepath)
        if added:
            return False, added

        # Issue #842: Validate imports resolve to real modules.
        # #2547: repo_root now travels through the batch path too, so this
        # runs for every generated .py, not just the individual-retry path.
        if repo_root:
            from .import_validator import validate_imports

            imports_ok, bad_imports = validate_imports(
                code, filepath, Path(repo_root), planned_paths=planned_paths,
                base_text=base_text,
            )
            if not imports_ok:
                return False, f"Unresolvable imports: {', '.join(bad_imports)}"

            # #2547: a generated conftest must not re-register a pytest
            # option an ancestor conftest already registers. This is the
            # defect that killed run-issue331-235455: the generated
            # tests/visual/conftest.py re-registered --generate-baselines
            # (already in tests/conftest.py), pytest died at conftest load
            # with "ValueError: option names ... already added", the green
            # phase collected zero tests, and the run halted as a coverage
            # mystery. Cross-file, mechanical, caught at write time.
            options_ok, options_error = validate_conftest_options(
                code, filepath, Path(repo_root)
            )
            if not options_ok:
                return False, options_error

    return True, ""


def _addoption_flags(code: str, source: str = "a conftest") -> set[str]:
    """String-literal option names registered via ``parser.addoption(...)``.

    Code that does not parse has no readable options, and a comparison
    against it cannot be made: an ERROR line names ``source``, then the
    SyntaxError propagates (#3585; it used to be "no options", a pass). The
    generated conftest itself never reaches here unparsed --
    ``validate_code_response`` checks its syntax first.
    """
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        print(
            f"ERROR [N4] {source} does not parse (line {exc.lineno}: {exc.msg}); "
            f"its pytest options cannot be compared (#2547), so the check stops",
            file=sys.stderr, flush=True,
        )
        raise
    flags: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "addoption"
        ):
            for arg in node.args:
                if (
                    isinstance(arg, ast.Constant)
                    and isinstance(arg.value, str)
                    and arg.value.startswith("-")
                ):
                    flags.add(arg.value)
    return flags


def validate_conftest_options(
    code: str, filepath: str, repo_root
) -> tuple[bool, str]:
    """A conftest may not re-register an ancestor conftest's option (#2547).

    pytest loads every conftest on the path from rootdir to the test file and
    registers their options into ONE parser; a duplicate raises ValueError at
    load time and collection dies with zero tests. The check walks the
    ancestor directories the same way pytest will, comparing string-literal
    ``parser.addoption`` names.

    A comparison that cannot be made is a failure, not a pass (#3585): an
    ancestor conftest that cannot be read or does not parse, or a directory
    on the walk that cannot be resolved, is an ERROR line naming it, and the
    exception propagates.
    """
    from pathlib import Path

    if Path(filepath).name != "conftest.py":
        return True, ""
    new_flags = _addoption_flags(code)
    if not new_flags:
        return True, ""

    root = Path(repo_root).resolve()
    current = ((root / filepath).parent.parent).resolve()
    # A conftest at the repo root has no in-repo ancestors; never walk
    # above the repo.
    if current != root and root not in current.parents:
        return True, ""
    conflicts: list[str] = []
    while True:
        ancestor = current / "conftest.py"
        if ancestor.is_file():
            try:
                ancestor_source = ancestor.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeDecodeError) as exc:
                print(
                    f"ERROR [N4] could not read {ancestor} to compare its pytest "
                    f"options (#2547): {type(exc).__name__}: {exc}",
                    file=sys.stderr, flush=True,
                )
                raise
            ancestor_flags = _addoption_flags(ancestor_source, str(ancestor))
            duplicated = sorted(new_flags & ancestor_flags)
            if duplicated:
                conflicts.append(
                    f"{', '.join(duplicated)} already registered in "
                    f"{ancestor.relative_to(root)}"
                )
        try:
            at_root = current.resolve() == root
        except OSError as exc:
            print(
                f"ERROR [N4] could not resolve {current} while walking the "
                f"ancestor conftests (#2547): {type(exc).__name__}: {exc}",
                file=sys.stderr, flush=True,
            )
            raise
        if at_root or current.parent == current:
            break
        current = current.parent

    if conflicts:
        return False, (
            "conftest re-registers pytest option(s) an ancestor conftest "
            "already registers -- pytest dies at conftest load with "
            "'ValueError: option names ... already added' and collects zero "
            "tests: " + "; ".join(conflicts) + ". Drop the duplicate "
            "registration; the ancestor's option is already available via "
            "request.config.getoption()."
        )
    return True, ""


def detect_summary_response(response: str) -> bool:
    """Detect if Claude gave a summary instead of code.

    Fast rejection before trying to parse.
    """
    blacklist = [
        "here's a summary",
        "here is a summary",
        "i've created",
        "i have created",
        "i've implemented",
        "i have implemented",
        "summary of",
        "the following files",
    ]

    response_lower = response.lower()[:500]  # Only check start

    for phrase in blacklist:
        if phrase in response_lower:
            # Check if there's also a code block (might be legit)
            if "```" not in response[:1000]:
                return True

    return False


def detect_truncation(response: object) -> bool:
    """Detect if response was truncated due to max_tokens.

    Issue #324: Check stop_reason to detect truncation.

    Args:
        response: Claude API response object with stop_reason attribute.

    Returns:
        True if response was truncated.
    """
    stop_reason = getattr(response, "stop_reason", None)
    return stop_reason == "max_tokens"


def parse_diff_response(response: str) -> dict:
    """Parse FIND/REPLACE diff response from Claude.

    Issue #324: Extract change blocks from diff-format response.

    Args:
        response: Claude's response with FIND/REPLACE blocks.

    Returns:
        Dict with keys:
        - success: bool
        - error: str | None
        - changes: list[dict] with keys: description, find_block, replace_block
    """
    changes = []

    # Pattern to match FIND/REPLACE blocks
    # FIND: ```...``` REPLACE WITH: ```...```
    find_replace_pattern = re.compile(
        r"FIND:\s*```\w*\s*\n(.*?)```\s*\n+REPLACE\s+WITH:\s*```\w*\s*\n(.*?)```",
        re.DOTALL | re.IGNORECASE
    )

    # Split response into change sections
    sections = re.split(r"(###\s*CHANGE\s*\d+\s*:)", response, flags=re.IGNORECASE)

    # Process pairs: (header_marker, content)
    i = 1  # Skip text before first CHANGE
    while i < len(sections) - 1:
        content = sections[i + 1] if i + 1 < len(sections) else ""

        # Extract description from the content (first line after header)
        desc_match = re.match(r"\s*(.+?)(?=\n)", content)
        description = desc_match.group(1).strip() if desc_match else "Unknown change"

        # Find the FIND/REPLACE block in this section
        fr_match = find_replace_pattern.search(content)

        if not fr_match:
            return {
                "success": False,
                "error": f"CHANGE missing REPLACE WITH section: {description[:50]}",
                "changes": [],
            }

        find_block = fr_match.group(1).strip()
        replace_block = fr_match.group(2).strip()

        changes.append({
            "description": description,
            "find_block": find_block,
            "replace_block": replace_block,
        })

        i += 2

    if not changes:
        return {
            "success": False,
            "error": "No FIND/REPLACE changes found in response",
            "changes": [],
        }

    return {
        "success": True,
        "error": None,
        "changes": changes,
    }


def apply_diff_changes(
    content: str,
    changes: list[dict],
) -> tuple[str, list[str]]:
    """Apply FIND/REPLACE changes to file content.

    Issue #324: Apply each change sequentially, with error detection.

    Args:
        content: Original file content.
        changes: List of change dicts with find_block/replace_block.

    Returns:
        Tuple of (modified_content, error_list).
    """
    errors = []
    result = content

    for change in changes:
        find_block = change.get("find_block", "")
        replace_block = change.get("replace_block", "")
        description = change.get("description", "")

        if not find_block:
            errors.append(f"Empty FIND block for change: {description}")
            continue

        # Count occurrences
        count = result.count(find_block)

        if count == 0:
            # Try whitespace-normalized matching
            normalized_result = _normalize_whitespace(result)
            normalized_find = _normalize_whitespace(find_block)

            if normalized_find in normalized_result:
                # Found with normalization - but we can't reliably replace
                # so we report a whitespace-specific error
                errors.append(
                    f"FIND block has whitespace mismatch for: {description[:50]}. "
                    f"Exact match not found but similar code exists."
                )
            else:
                errors.append(f"FIND block not found in file: {description[:50]}")
            continue

        if count > 1:
            errors.append(
                f"Ambiguous FIND block (matches {count} locations): {description[:50]}"
            )
            continue

        # Single match - safe to replace
        result = result.replace(find_block, replace_block, 1)

    return result, errors


def parse_batch_response(response: str, expected_paths: list[str]) -> dict[str, str | None]:
    """Parse a multi-file batch response into individual file contents.

    Issue #647: Split response by ``=== FILE: path ===`` markers and extract
    code blocks for each file.

    Args:
        response: Claude's raw response containing multiple file markers.
        expected_paths: List of file paths we expect to find in the response.

    Returns:
        Dict mapping filepath -> extracted code (or None if not found/parsed).
    """
    results: dict[str, str | None] = {p: None for p in expected_paths}

    # Split on file markers
    marker_pattern = re.compile(r"^=== FILE:\s*(.+?)\s*===$", re.MULTILINE)
    parts = marker_pattern.split(response)

    # parts alternates: [preamble, path1, content1, path2, content2, ...]
    for i in range(1, len(parts) - 1, 2):
        path = parts[i].strip()
        content_block = parts[i + 1]

        if path in results:
            code = extract_code_block(content_block, file_path=path)
            results[path] = code

    return results


def _normalize_whitespace(text: str) -> str:
    """Normalize whitespace for fuzzy matching.

    Collapses multiple spaces and normalizes indentation.
    """
    # Replace tabs with spaces
    text = text.replace("\t", "    ")
    # Collapse multiple spaces (but preserve newlines)
    lines = text.split("\n")
    normalized_lines = []
    for line in lines:
        # Strip trailing whitespace, normalize internal spaces
        line = line.rstrip()
        normalized_lines.append(line)
    return "\n".join(normalized_lines)
