"""LLD path extraction and enforcement for implementation workflow.

Issue #188: Enforce LLD-specified file paths during implementation
to prevent Claude from placing files in arbitrary locations.

Extracts file paths from LLD Section 2.1 (Files Changed table),
builds prompt sections listing allowed paths, and detects scaffolded
test files for "DO NOT MODIFY" protection.
"""

import re
from pathlib import Path, PurePosixPath
from typing import TypedDict


class FilesTableNotFoundError(ValueError):
    """Raised when neither a spec nor an LLD files table section exists (#4270)."""


EXPECTED_FILES_TABLE_HEADINGS: tuple[str, ...] = (
    "## 2. Files to Implement",
    "### 2.1 Files Changed",
)


class LLDPathSpec(TypedDict):
    """Extracted file path specification from an LLD or implementation spec."""

    implementation_files: list[str]
    test_files: list[str]
    config_files: list[str]
    all_allowed_paths: set[str]
    scaffolded_test_files: set[str]


def parse_files_changed_table(markdown_table: str) -> list[tuple[str, str, str]]:
    """Parse a Files Changed / Files to Implement markdown table into tuples.

    Supports both:
    - LLD 3-column tables: `| File | Change Type | Description |`
    - Spec 4-column tables: `| Order | File | Change Type | Description |` (#4270)

    Args:
        markdown_table: Raw markdown table text.

    Returns:
        List of (path, change_type, description) tuples.
    """
    results: list[tuple[str, str, str]] = []
    lines = markdown_table.strip().splitlines()
    file_idx: int | None = None
    change_idx: int | None = None
    desc_idx: int | None = None

    for line in lines:
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.split("|")]
        cells = [c for c in cells if c]
        if len(cells) < 3:
            continue
        # Skip separator rows (----)
        if all(set(c) <= set("-: ") for c in cells):
            continue
        # Detect header row and column layout (3-column LLD or 4-column Spec)
        lowered = [c.lower() for c in cells]
        header_file_pos = next(
            (i for i, c in enumerate(lowered[:2]) if c in ("file", "filename", "path")),
            None,
        )
        if header_file_pos is not None:
            file_idx = header_file_pos
            change_idx = header_file_pos + 1
            desc_idx = header_file_pos + 2
            continue

        if file_idx is not None:
            f_i, c_i, d_i = file_idx, change_idx or (file_idx + 1), desc_idx or (file_idx + 2)
        elif len(cells) >= 4 and cells[0].isdigit():
            f_i, c_i, d_i = 1, 2, 3
        else:
            f_i, c_i, d_i = 0, 1, 2

        if f_i >= len(cells) or c_i >= len(cells):
            continue

        path = cells[f_i].strip("`").strip()
        change_type = cells[c_i].strip()
        description = cells[d_i].strip() if d_i < len(cells) else ""

        # Skip empty paths
        if not path or path.lower() in ("file", "filename", "path"):
            continue

        results.append((path, change_type, description))

    return results


def _find_files_section(lld_content: str) -> str | None:
    """Return the body of the LLD Section 2.1 or Spec Section 2 files section.

    Matches outside fenced code blocks (`` ```...``` ``) so example snippets
    inside code blocks are ignored.
    """
    fence_regions = [
        (m.start(), m.end())
        for m in re.finditer(r"```.*?```", lld_content, re.DOTALL)
    ]
    patterns = (
        re.compile(
            r"^#{2,3}\s*2\.1\b[^\n]*\n(.*?)(?=\n#{2,3}\s|\Z)",
            re.DOTALL | re.MULTILINE,
        ),
        re.compile(
            r"^#{2,3}\s*2\.?\s+Files\s+to\s+Implement\b[^\n]*\n(.*?)(?=\n#{2,3}\s|\Z)",
            re.DOTALL | re.MULTILINE | re.IGNORECASE,
        ),
    )
    for pattern in patterns:
        for match in pattern.finditer(lld_content):
            if not any(s <= match.start() < e for s, e in fence_regions):
                return match.group(1)
    return None


def extract_paths_from_lld(lld_content: str) -> LLDPathSpec:
    """Extract all file paths specified in an LLD or Implementation Spec (#4270).

    Parses either LLD Section 2.1 (`### 2.1 Files Changed` / `## 2.1`) or an
    implementation spec's Section 2 (`## 2. Files to Implement` / `### 2. Files
    to Implement`) to find implementation files, test files, and config files.

    Raises:
        FilesTableNotFoundError: when neither heading appears in `lld_content`,
            naming the headings looked for so a missing files table is never
            quietly read as "no paths" (#4270).
    """
    spec: LLDPathSpec = {
        "implementation_files": [],
        "test_files": [],
        "config_files": [],
        "all_allowed_paths": set(),
        "scaffolded_test_files": set(),
    }

    section_content = _find_files_section(lld_content)
    if section_content is None:
        expected = " or ".join(repr(h) for h in EXPECTED_FILES_TABLE_HEADINGS)
        raise FilesTableNotFoundError(
            f"No files table section found in document; looked for {expected} "
            "(## 2.1 / ### 2.1 or ## 2. Files to Implement / ### 2. Files to Implement)"
        )

    entries = parse_files_changed_table(section_content)

    for path, change_type, description in entries:
        # Normalize path
        normalized = _normalize_path(path)
        if not normalized:
            continue

        spec["all_allowed_paths"].add(normalized)

        # Categorize
        if _is_test_path(normalized):
            spec["test_files"].append(normalized)
        elif _is_config_path(normalized):
            spec["config_files"].append(normalized)
        else:
            spec["implementation_files"].append(normalized)

    return spec


def detect_scaffolded_test_files(
    test_files: list[str], base_path: Path
) -> set[str]:
    """Check which test files already exist on disk (scaffolded).

    Args:
        test_files: List of test file relative paths.
        base_path: Repository root path.

    Returns:
        Set of test file paths that exist on disk.
    """
    scaffolded = set()
    for tf in test_files:
        full_path = base_path / tf
        if full_path.exists():
            scaffolded.add(tf)
    return scaffolded


def build_implementation_prompt_section(path_spec: LLDPathSpec) -> str:
    """Generate the file path enforcement section for the implementation prompt.

    Marks scaffolded test files with 'DO NOT MODIFY' warning.

    Args:
        path_spec: Extracted LLD path specification.

    Returns:
        Markdown prompt section text.
    """
    if not path_spec["all_allowed_paths"]:
        return ""

    lines = [
        "## Required File Paths (from LLD - do not deviate)",
        "",
        "The following paths are specified in the LLD. Write ONLY to these paths:",
        "",
    ]

    # Implementation files
    for path in sorted(path_spec["implementation_files"]):
        lines.append(f"- `{path}`")

    # Test files
    for path in sorted(path_spec["test_files"]):
        if path in path_spec["scaffolded_test_files"]:
            lines.append(f"- `{path}` — **DO NOT MODIFY** (already scaffolded)")
        else:
            lines.append(f"- `{path}`")

    # Config files
    for path in sorted(path_spec["config_files"]):
        lines.append(f"- `{path}`")

    lines.extend([
        "",
        "Any files written to other paths will be rejected.",
        "",
    ])

    return "\n".join(lines)


def _normalize_path(path: str) -> str:
    """Normalize a file path for comparison.

    Removes leading ./ and normalizes separators.

    Args:
        path: Raw path string.

    Returns:
        Normalized path string.
    """
    if not path:
        return ""
    # Use PurePosixPath to normalize
    normalized = str(PurePosixPath(path))
    # Remove leading ./
    if normalized.startswith("./"):
        normalized = normalized[2:]
    return normalized


def _is_test_path(path: str) -> bool:
    """Check if a path is a test file."""
    parts = PurePosixPath(path).parts
    return any(p in ("tests", "test") for p in parts) or path.startswith("test_")


def _is_config_path(path: str) -> bool:
    """Check if a path is a config file."""
    config_extensions = {".toml", ".yaml", ".yml", ".json", ".ini", ".cfg", ".conf"}
    return PurePosixPath(path).suffix in config_extensions
