"""Shared utility for reading and summarizing codebase files with token-budget awareness.

Issue #401: Codebase Context Analysis for Requirements Workflow.

Provides functions for:
- Reading individual files with token budget constraints
- Reading multiple files within total and per-file token budgets
- Detecting sensitive files that should not be read
- Parsing project metadata from pyproject.toml or package.json
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Literal, TypedDict

try:
    import tomllib
except ImportError:
    import tomli as tomllib  # type: ignore[no-redef]

logger = logging.getLogger(__name__)

# Sensitive file patterns - files matching these are never read.
# Issue #401: REQ-9
SENSITIVE_PATTERNS: list[str] = [".env", ".secrets", ".key", ".pem", "credentials"]

# Binary file extensions - files with these suffixes are never read as text.
BINARY_EXTENSIONS: set[str] = {
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".webp", ".svg",
    ".mp3", ".mp4", ".wav", ".avi", ".mov", ".mkv",
    ".zip", ".tar", ".gz", ".bz2", ".xz", ".7z", ".rar",
    ".exe", ".dll", ".so", ".dylib", ".bin", ".o", ".obj",
    ".whl", ".pyc", ".pyo", ".class",
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".db", ".sqlite", ".sqlite3",
    ".lock",
    ".woff", ".woff2", ".ttf", ".otf", ".eot",
}


class CodebaseReadError(RuntimeError):
    """A file the reader was asked to read exists but could not be read.

    Raised, never returned as empty content (ADR 0236, #3585). The codebase
    context a requirements run drafts from must not silently lack a file it
    selected: a stat, resolve, decode or read failure, a symlink that escapes the
    repo, and a project config that does not parse each raise this, naming the
    file and the cause.
    """


_ReadOutcome = Literal[
    "read", "skipped_sensitive", "skipped_binary", "missing", "not_a_file"
]


class FileReadResult(TypedDict):
    """Result of reading a single file with budget tracking.

    ``outcome`` says which way the read went (#2935), since every path but
    ``read`` returns the same empty content and 0 tokens:

    - ``read``: the text was read, truncated or not (an empty file too).
    - ``skipped_sensitive``: the path matches SENSITIVE_PATTERNS (policy).
    - ``skipped_binary``: the suffix is in BINARY_EXTENSIONS (policy).
    - ``missing``: nothing exists at the path.
    - ``not_a_file``: the path exists but is not a regular file.
    """

    path: str
    content: str
    truncated: bool
    token_estimate: int
    outcome: _ReadOutcome


def _no_text(file_path: Path, outcome: _ReadOutcome) -> FileReadResult:
    """The result for a path that yields no text: empty content, 0 tokens."""
    return FileReadResult(
        path=str(file_path),
        content="",
        truncated=False,
        token_estimate=0,
        outcome=outcome,
    )


def _estimate_tokens(text: str) -> int:
    """Estimate token count using chars / 4 approximation.

    Args:
        text: The text to estimate tokens for.

    Returns:
        Approximate token count.
    """
    return len(text) // 4


def is_sensitive_file(file_path: Path) -> bool:
    """Check if a file path matches any sensitive pattern.

    Checks filename and all parent directory names against SENSITIVE_PATTERNS.
    Dot-prefixed patterns (.env, .pem, .key, .secrets) match filenames that
    start with or end with the pattern. The ``credentials`` pattern matches
    exact directory or file names.

    Args:
        file_path: Path to check.

    Returns:
        True if the file matches a sensitive pattern, False otherwise.
    """
    name = file_path.name.lower()

    for pattern in SENSITIVE_PATTERNS:
        p = pattern.lower()
        if p.startswith("."):
            # Dot-prefixed patterns:
            #   .env  -> matches ".env", ".env.local"
            #   .pem  -> matches "server.pem", ".pem"
            #   .key  -> matches "server.key", ".key"
            #   .secrets -> matches ".secrets", ".secrets.json"
            if name == p or name.endswith(p) or name.startswith(p):
                return True
        else:
            # Non-dot patterns: match exact filename
            if name == p:
                return True

    # Check all parent directory names (exclude the filename itself)
    for part in file_path.parts[:-1] if file_path.parts else []:
        part_lower = part.lower()
        for pattern in SENSITIVE_PATTERNS:
            if part_lower == pattern.lower():
                return True

    return False


def read_file_with_budget(
    file_path: Path,
    max_tokens: int = 2000,
    encoding: str = "utf-8",
    repo_root: Path | None = None,
) -> FileReadResult:
    """Read a file's content, truncating if it exceeds the token budget.

    Uses approximate token counting (chars / 4).

    Returns FileReadResult with empty content and token_estimate=0 when the
    file matches SENSITIVE_PATTERNS, does not exist, is not a regular file, or
    has a binary extension. Those are answers, not failures: there is no text
    to read. Its ``outcome`` names which one (``skipped_sensitive``,
    ``missing``, ``not_a_file``, ``skipped_binary``); a read is ``read``.

    Args:
        file_path: Path to the file to read.
        max_tokens: Maximum number of tokens to read (default 2000).
        encoding: File encoding (default utf-8).
        repo_root: Optional repo root path for symlink boundary validation.

    Returns:
        FileReadResult with file content, metadata and outcome.

    Raises:
        CodebaseReadError: the file exists but cannot be stat'd, resolved,
            decoded or read, or it resolves outside ``repo_root``.
    """
    # Check sensitive patterns
    if is_sensitive_file(file_path):
        logger.debug("Skipping sensitive file: %s", file_path)
        return _no_text(file_path, "skipped_sensitive")

    # Check file exists
    try:
        if not file_path.exists():
            logger.debug("File does not exist: %s", file_path)
            return _no_text(file_path, "missing")

        if not file_path.is_file():
            logger.debug("Not a regular file: %s", file_path)
            return _no_text(file_path, "not_a_file")
    except OSError as e:
        raise CodebaseReadError(
            f"cannot stat {file_path}: {type(e).__name__}: {e}"
        ) from e

    # Resolve symlinks and check boundary
    try:
        resolved = file_path.resolve()
        repo_resolved = repo_root.resolve() if repo_root is not None else None
    except OSError as e:
        raise CodebaseReadError(
            f"cannot resolve {file_path}: {type(e).__name__}: {e}"
        ) from e
    if repo_resolved is not None and not resolved.is_relative_to(repo_resolved):
        raise CodebaseReadError(
            f"symlink escape: {file_path} resolves to {resolved}, outside the "
            f"repo {repo_resolved}; refusing to read it"
        )

    # Check binary extensions
    if file_path.suffix.lower() in BINARY_EXTENSIONS:
        logger.debug("Skipping binary file: %s", file_path)
        return _no_text(file_path, "skipped_binary")

    # Read file content
    try:
        max_chars = max_tokens * 4
        content = file_path.read_text(encoding=encoding)

        truncated = False
        if len(content) > max_chars:
            content = content[:max_chars]
            truncated = True

        token_estimate = _estimate_tokens(content)

        return FileReadResult(
            path=str(file_path),
            content=content,
            truncated=truncated,
            token_estimate=token_estimate,
            outcome="read",
        )
    except (UnicodeDecodeError, OSError) as e:
        # A binary extension never reaches here; this file was taken to be
        # text, so a decode failure is a failure to read it.
        raise CodebaseReadError(
            f"cannot read {file_path} as {encoding}: {type(e).__name__}: {e}"
        ) from e


def read_files_within_budget(
    file_paths: list[Path],
    total_budget: int = 15000,
    per_file_budget: int = 3000,
    repo_root: Path | None = None,
) -> list[FileReadResult]:
    """Read multiple files respecting per-file and total token budgets.

    Files are read in order; stops when total budget is exhausted.
    Skips files that match SENSITIVE_PATTERNS or have a binary extension, at
    debug: those are policy. A listed path that is missing or is not a regular
    file is left out too, and one WARNING names every such path (#2935), so a
    shorter list is never a silent one.

    Args:
        file_paths: List of file paths to read, in priority order.
        total_budget: Maximum total tokens across all files (default 15000).
        per_file_budget: Maximum tokens per individual file (default 3000).
        repo_root: Optional repo root path for symlink boundary validation.

    Returns:
        List of FileReadResult for files that were actually read, each with
        outcome ``read`` (excluding missing, not-a-file, binary, sensitive and
        empty files).

    Raises:
        CodebaseReadError: a listed file exists but cannot be read; the batch
            stops rather than return a context that silently lacks it.
    """
    results: list[FileReadResult] = []
    not_read: list[str] = []
    tokens_used = 0

    for file_path in file_paths:
        # Skip sensitive files early
        if is_sensitive_file(file_path):
            logger.debug("Skipping sensitive file in batch: %s", file_path)
            continue

        # Check remaining budget
        remaining = total_budget - tokens_used
        if remaining <= 0:
            logger.debug(
                "Total token budget exhausted (%d/%d), stopping reads",
                tokens_used,
                total_budget,
            )
            break

        # Use the smaller of per-file budget and remaining total budget
        effective_budget = min(per_file_budget, remaining)

        result = read_file_with_budget(
            file_path,
            max_tokens=effective_budget,
            repo_root=repo_root,
        )

        # Only include files that were actually read (non-empty content).
        # A missing path or a non-file is recorded; a policy skip (binary)
        # was logged at debug by the reader.
        outcome = result["outcome"]
        if outcome == "read":
            if result["content"]:
                results.append(result)
                tokens_used += result["token_estimate"]
        elif outcome in ("missing", "not_a_file"):
            not_read.append(f"{file_path} ({outcome})")

    if not_read:
        logger.warning(
            "Codebase reader: %d listed path(s) not read and left out: %s",
            len(not_read),
            ", ".join(not_read),
        )

    return results


def parse_project_metadata(repo_path: Path) -> dict[str, str]:
    """Parse pyproject.toml or package.json to extract project metadata.

    Tries pyproject.toml first (using tomllib), falls back to package.json
    only when there is no pyproject.toml. Returns an empty dict when neither
    exists.

    Args:
        repo_path: Path to the repository root.

    Returns:
        Dict with keys: 'name', 'version', 'description', 'dependencies'
        where 'dependencies' is a comma-separated string of package names.

    Raises:
        CodebaseReadError: a config file exists but cannot be read or parsed.
            It used to read as "no metadata", which the drafter cannot tell
            from a repo that declares none.
    """
    # Try pyproject.toml first
    pyproject_path = repo_path / "pyproject.toml"
    if pyproject_path.exists():
        try:
            with open(pyproject_path, "rb") as f:
                data = tomllib.load(f)

            result: dict[str, str] = {}

            # Extract from [project] (PEP 621) or [tool.poetry] sections
            project = data.get("project", {})
            poetry = data.get("tool", {}).get("poetry", {})

            # Name
            name = project.get("name") or poetry.get("name", "")
            if name:
                result["name"] = str(name)

            # Version
            version = project.get("version") or poetry.get("version", "")
            if version:
                result["version"] = str(version)

            # Description
            description = project.get("description") or poetry.get(
                "description", ""
            )
            if description:
                result["description"] = str(description)

            # Dependencies
            deps: list[str] = []

            # PEP 621 dependencies
            if "dependencies" in project:
                for dep in project["dependencies"]:
                    # Parse "package>=1.0" style version specifiers
                    dep_str = str(dep)
                    dep_name = (
                        dep_str.split(">=")[0]
                        .split("<=")[0]
                        .split("==")[0]
                        .split("!=")[0]
                        .split("<")[0]
                        .split(">")[0]
                        .split("[")[0]
                        .split(";")[0]
                        .strip()
                    )
                    if dep_name:
                        deps.append(dep_name)

            # Poetry dependencies
            poetry_deps = poetry.get("dependencies", {})
            if isinstance(poetry_deps, dict):
                for dep_name in poetry_deps:
                    if dep_name.lower() != "python":
                        deps.append(str(dep_name))

            if deps:
                result["dependencies"] = ", ".join(deps)

            return result

        # A real file reaches each: unreadable or a directory (OSError), not
        # TOML (TOMLDecodeError), not UTF-8 (UnicodeDecodeError), and a table
        # of the wrong shape, ``project = "x"`` (AttributeError) or
        # ``dependencies = 5`` (TypeError). #2935
        except (
            OSError,
            tomllib.TOMLDecodeError,
            UnicodeDecodeError,
            AttributeError,
            TypeError,
        ) as e:
            raise CodebaseReadError(
                f"cannot parse {pyproject_path}: {type(e).__name__}: {e}"
            ) from e

    # Fall back to package.json
    package_json_path = repo_path / "package.json"
    if package_json_path.exists():
        try:
            with open(package_json_path, encoding="utf-8") as f:
                data = json.load(f)

            result = {}

            if "name" in data:
                result["name"] = str(data["name"])
            if "version" in data:
                result["version"] = str(data["version"])
            if "description" in data:
                result["description"] = str(data["description"])

            deps = []
            for section in ("dependencies", "devDependencies"):
                if section in data and isinstance(data[section], dict):
                    deps.extend(str(k) for k in data[section])

            if deps:
                result["dependencies"] = ", ".join(deps)

            return result

        # A real file reaches each: unreadable or a directory (OSError), not
        # JSON (JSONDecodeError), not UTF-8 (UnicodeDecodeError), and a top
        # level that is not an object, ``5`` or ``null`` (TypeError). A
        # non-object ``dependencies`` is guarded above. #2935
        except (OSError, json.JSONDecodeError, UnicodeDecodeError, TypeError) as e:
            raise CodebaseReadError(
                f"cannot parse {package_json_path}: {type(e).__name__}: {e}"
            ) from e

    return {}