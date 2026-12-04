"""Unified audit trail utilities for Requirements Workflow.

Issue #101: Unified Requirements Workflow

Provides functions for:
- Unified audit directory creation (issue and LLD workflows)
- Sequential file numbering (001, 002, 003...)
- Saving audit files (brief/issue, draft, feedback, verdict)
- Path resolution (assemblyzero_root vs target_repo)
- Finalization (issue filing or LLD saving)
- LLD status tracking

CRITICAL PATH RULES:
- Templates and prompts are loaded from assemblyzero_root
- Outputs (LLDs, audit trails, status files) are written to target_repo
- Never use "" (empty string) for paths - it causes auto-detection bugs
- All functions receive explicit paths - no fallback auto-detection

#3585 (ADR 0236, standard 0034): a repo structure that cannot be read raises
rather than handing the drafter a placeholder; a lineage move that cannot
happen alerts and raises; a context file the operator named and the workflow
cannot use raises; an approval cache that cannot be read alerts and raises
before a save can overwrite it; a review row that cannot be embedded raises.
"""

import json
import logging
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, TypedDict

from assemblyzero.core import alert


logger = logging.getLogger(__name__)


class LLDStatusCacheError(ValueError):
    """The LLD approval cache exists and cannot be read or understood (#3585).

    Raised before anything is written: the next save rewrites the whole file,
    so reading a broken file as empty used to destroy every repo's approvals.
    """


# Base directories relative to repo root
AUDIT_ACTIVE_DIR = Path("docs/lineage/active")
AUDIT_DONE_DIR = Path("docs/lineage/done")
LLD_ACTIVE_DIR = Path("docs/lld/active")
LLD_DONE_DIR = Path("docs/lld/done")
# Where the LLD approval cache lives, RELATIVE TO THE TARGET REPO (#1970).
#
# History, because the wrong answer here was deliberate and survived review:
# #1151 saw that a repo-relative cache dirtied every worktree the moment a run
# wrote an approval, and "fixed" it by moving the file to
# `~/.claude/assemblyzero/lld-status.json` -- outside every repo. That traded a
# visible problem for four hidden ones. The file was shared by every target
# repo, invisible to the operator, outside version control, and untouched by
# every cleanup tool including speedrun_reset.
#
# The damage was real. #1160 found entries keyed by bare issue number, so two
# repos' issue #4 shared one entry and every entry outlived every repo reset.
# #1970 found 42 slices in the live file, all pytest temp directories, because
# test isolation depended on each test file remembering to monkeypatch a
# constant -- and before repo-scoping those writes had been OVERWRITING real
# approvals, leaving fixture issue numbers (42, 50, 77, 99, 100, 200, 300) in a
# production cache.
#
# The universal CLAUDE.md already mandated the right answer: the repo's
# gitignored `data/`. Operator-visible, per-repo, wiped by repo cleanup, and
# incapable of colliding. `~/.claude/**` is sanctioned for HARNESS state; an
# application's approval cache was wearing that exception as a costume.
#
# Test isolation now falls out of the design instead of being remembered: a
# test whose target repo is `tmp_path` writes under `tmp_path`.
LLD_STATUS_RELATIVE = Path("data") / "assemblyzero" / "lld-status.json"

# What git writes on stderr, under LC_ALL=C, when a directory is in no
# repository: "fatal: not a git repository (or any of the parent directories)",
# or "(or any parent up to mount point ...)". The one git failure that is an
# answer rather than a failure (#3585).
_NOT_A_REPOSITORY = "not a git repository"

# Schema version of the shared cache file. "1.0" is the pre-#1160 flat layout
# whose entries cannot be attributed to a repo.
LLD_STATUS_CACHE_VERSION = "2.0"
IDEAS_ACTIVE_DIR = Path("ideas/active")
IDEAS_DONE_DIR = Path("ideas/done")

# Directories to exclude from repo structure listings
EXCLUDED_DIRS = {
    ".git",
    ".github",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "node_modules",
    ".venv",
    "venv",
    ".env",
    ".tox",
    "dist",
    "build",
    "*.egg-info",
    ".assemblyzero",
    ".claude",
    ".idea",
    ".vscode",
}


# =============================================================================
# Repository Structure
# =============================================================================


def get_repo_structure(
    repo_path: str | Path,
    max_depth: int = 3,
    focus_dirs: list[str] | None = None,
) -> str:
    """Generate a tree view of repository directory structure.

    Used to provide context to the drafter when validation fails,
    so it can see what directories actually exist.

    Args:
        repo_path: Path to the repository root.
        max_depth: Maximum depth to traverse (default 3).
        focus_dirs: If provided, only show these top-level directories
                   (e.g., ["src", "tests"]). If None, shows all.

    Returns:
        Tree-formatted string showing directory structure, or "(No relevant
        directories found)" for a repo with none, which is an answer.

    Raises:
        FileNotFoundError: the repo does not exist (#3585). Its placeholder
            text used to be spliced into the drafter's prompt as the structure.
        OSError: a directory in the tree cannot be listed, after an ERROR
            line naming it (#3585); the subtree used to be left out silently.

    Example output:
        src/
          __init__.py
          main.py
          elementizer/
            __init__.py
          output/
            __init__.py
        tests/
          __init__.py
          fixtures/
          unit/
    """
    repo = Path(repo_path)
    if not repo.exists():
        raise FileNotFoundError(
            f"cannot list the repository structure: {repo_path} does not exist"
        )

    lines: list[str] = []

    def list_dir(path: Path) -> list[Path]:
        try:
            return sorted(path.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except OSError as exc:
            logger.error(
                "cannot list %s for the repository structure of %s: %s: %s",
                path, repo_path, type(exc).__name__, exc,
            )
            raise

    def should_exclude(name: str) -> bool:
        """Check if directory/file should be excluded."""
        if name.startswith("."):
            return name in EXCLUDED_DIRS or name.startswith(".")
        return name in EXCLUDED_DIRS or name.endswith(".egg-info")

    def add_tree(path: Path, prefix: str = "", depth: int = 0) -> None:
        """Recursively add directory tree."""
        if depth > max_depth:
            return

        entries = list_dir(path)

        # Separate dirs and files
        dirs = [e for e in entries if e.is_dir() and not should_exclude(e.name)]
        files = [e for e in entries if e.is_file() and not should_exclude(e.name)]

        # Show directories first
        for d in dirs:
            lines.append(f"{prefix}{d.name}/")
            add_tree(d, prefix + "  ", depth + 1)

        # Show key files (only at depth 0-1 to avoid noise)
        if depth <= 1:
            # Show Python files and important config files
            important_files = [
                f for f in files
                if f.suffix in (".py", ".toml", ".yaml", ".yml", ".json", ".md")
                and f.name not in ("poetry.lock", "package-lock.json")
            ]
            # Limit to avoid overwhelming output
            for f in important_files[:10]:
                lines.append(f"{prefix}{f.name}")
            if len(important_files) > 10:
                lines.append(f"{prefix}... and {len(important_files) - 10} more files")

    # Get top-level entries
    top_entries = list_dir(repo)

    top_dirs = [e for e in top_entries if e.is_dir() and not should_exclude(e.name)]

    # Filter to focus dirs if specified
    if focus_dirs:
        top_dirs = [d for d in top_dirs if d.name in focus_dirs]

    # If no focus dirs specified, prioritize src/tests but include others
    if not focus_dirs:
        priority = {"src", "tests", "lib", "app", "pkg"}
        priority_dirs = [d for d in top_dirs if d.name in priority]
        other_dirs = [d for d in top_dirs if d.name not in priority]

        # Show priority dirs first, then up to 3 others
        top_dirs = priority_dirs + other_dirs[:3]

    for d in top_dirs:
        lines.append(f"{d.name}/")
        add_tree(d, "  ", 1)

    if not lines:
        return "(No relevant directories found)"

    return "\n".join(lines)


# =============================================================================
# Path Resolution
# =============================================================================


def resolve_roots(
    assemblyzero_root: str,
    target_repo: str,
) -> tuple[Path, Path]:
    """Resolve and validate assemblyzero_root and target_repo paths.

    Args:
        assemblyzero_root: Path to AssemblyZero installation.
        target_repo: Path to target repository.

    Returns:
        Tuple of (assemblyzero_root, target_repo) as resolved Path objects.

    Raises:
        ValueError: If either path is empty.
    """
    if not assemblyzero_root or not assemblyzero_root.strip():
        raise ValueError("assemblyzero_root must be set and non-empty")
    if not target_repo or not target_repo.strip():
        raise ValueError("target_repo must be set and non-empty")

    return Path(assemblyzero_root).resolve(), Path(target_repo).resolve()


def get_audit_dir_path(
    workflow_type: Literal["issue", "lld"],
    target_repo: Path,
    slug: str = "",
    issue_number: int = 0,
    run_id: str = "",
) -> Path:
    """Get the audit directory path for a workflow.

    Args:
        workflow_type: Either "issue" or "lld".
        target_repo: Path to target repository.
        slug: Workflow slug (for issue workflow).
        issue_number: GitHub issue number (for LLD workflow).
        run_id: Optional per-run subdirectory. When non-empty, files for
            this run land under {issue}-{type}/{run_id}/ so successive
            runs against the same issue don't interleave their lineage.
            Closes #1467.

    Returns:
        Path to audit directory.
    """
    if workflow_type == "issue":
        base = target_repo / AUDIT_ACTIVE_DIR / slug
    else:
        base = target_repo / AUDIT_ACTIVE_DIR / f"{issue_number}-lld"
    return base / run_id if run_id else base


# =============================================================================
# Audit Directory Creation
# =============================================================================


def create_audit_dir(
    target_repo: Path,
    workflow_type: Literal["issue", "lld"],
    slug: str = "",
    issue_number: int | None = None,
    run_id: str = "",
) -> Path:
    """Create audit directory for a workflow.

    Args:
        target_repo: Path to target repository.
        workflow_type: Either "issue" or "lld".
        slug: Workflow slug (for issue workflow).
        issue_number: GitHub issue number (for LLD workflow).
        run_id: Optional per-run subdirectory. When empty (default), behaves
            as before. When non-empty, creates and returns
            {issue}-{type}/{run_id}/ so this run's lineage doesn't interleave
            with prior runs against the same issue. Closes #1467.

    Returns:
        Path to created directory.
    """
    audit_dir = get_audit_dir_path(
        workflow_type=workflow_type,
        target_repo=target_repo,
        slug=slug,
        issue_number=issue_number or 0,
        run_id=run_id,
    )

    audit_dir.mkdir(parents=True, exist_ok=True)
    return audit_dir


def make_run_id() -> str:
    """Filesystem-safe ISO8601-ish timestamp for run-scoped audit dirs.

    Format: YYYY-MM-DDTHH-MM-SSZ (UTC, with ':' replaced by '-' so the value
    is valid in a path on every supported OS). Closes #1467.
    """
    from datetime import datetime, timezone
    now = datetime.now(tz=timezone.utc)
    return now.strftime("%Y-%m-%dT%H-%M-%SZ")


# =============================================================================
# Lineage Active → Done
# =============================================================================


class LineageSourceError(ValueError):
    """What `move_lineage_to_done` was given is not a run's lineage (#4303)."""


def _lineage_relative_path(audit_dir: Path, target_repo: Path) -> Path:
    """`audit_dir` relative to the target's active/ root, or LineageSourceError.

    `shutil.move` falls back to copy-then-delete, so a wrong source is not a
    misplaced file: `Path("")` is the working directory, and moving it deletes
    the checkout the run was started from (#4303). Only a directory strictly
    inside `<target>/docs/lineage/active/` is a lineage, and nothing that holds
    the working directory or the target repository ever is.
    """
    active_root = (target_repo / AUDIT_ACTIVE_DIR).resolve()
    source = audit_dir.resolve()
    if not source.is_dir():
        raise LineageSourceError(f"{audit_dir} is not a directory")
    if active_root not in source.parents:
        raise LineageSourceError(
            f"{audit_dir} resolves to {source}, which is not strictly inside "
            f"the lineage root {active_root}"
        )
    for kept in (Path.cwd().resolve(), target_repo.resolve()):
        if source == kept or source in kept.parents:
            raise LineageSourceError(
                f"{audit_dir} resolves to {source}, which holds {kept}"
            )
    return source.relative_to(active_root)


def _next_noncolliding_path(dst_dir: Path, entry: Path) -> Path:
    """Return a non-colliding destination path inside ``dst_dir`` (#4259).

    Preserves every pre-existing file under ``done/`` untouched by appending
    ``-dup1``, ``-dup2``, ... to a colliding entry's stem (or directory name).
    """
    candidate = dst_dir / entry.name
    if not candidate.exists():
        return candidate

    counter = 1
    while True:
        if entry.is_dir():
            name = f"{entry.name}-dup{counter}"
        else:
            name = f"{entry.stem}-dup{counter}{entry.suffix}"
        candidate = dst_dir / name
        if not candidate.exists():
            return candidate
        counter += 1


def _merge_tree_into_done(src_dir: Path, dst_dir: Path) -> None:
    """Recursively merge ``src_dir`` into an existing ``dst_dir`` (#4259).

    Merge rule (non-destructive, never modifies existing files under ``done/``):
    - Subdirectories that exist in both trees merge recursively.
    - Non-colliding entries move directly into ``dst_dir``.
    - Colliding filenames move beside the existing file with a deterministic
      ``-dup{N}`` suffix so neither historical ``done/`` content nor new
      ``active/`` content is lost.
    - After all entries move out, ``src_dir`` is removed with ``rmdir()``, so
      ``active/`` never remains behind after a successful move.
    """
    for entry in sorted(src_dir.iterdir(), key=lambda p: p.name):
        target = dst_dir / entry.name
        if entry.is_dir() and target.is_dir():
            _merge_tree_into_done(entry, target)
            continue
        dest = _next_noncolliding_path(dst_dir, entry)
        shutil.move(str(entry), str(dest))
    src_dir.rmdir()


def move_lineage_to_done(audit_dir: Path, target_repo: Path) -> Path:
    """Move a lineage directory from active/ to done/ on workflow completion.

    Issue #100: All 4 workflows create docs/lineage/active/{id}/ and save
    artifacts there, but none moved to done/ on completion.

    When ``done/`` already exists as a directory (for example, an earlier run
    for the same issue or ``_archive_workflow_artifacts`` moving ``001-lld.md``
    ahead of lineage archival), ``audit_dir`` is merged non-destructively into
    ``done_dir`` (#4259): existing files under ``done/`` are never overwritten,
    colliding filenames land beside them with a ``-dup{N}`` suffix, and the
    emptied ``audit_dir`` is removed so ``active/`` never remains on success.

    Args:
        audit_dir: The active lineage directory (e.g., target_repo/docs/lineage/active/42-lld).
        target_repo: Target repository root.

    Returns:
        Path to the done/ directory where the lineage was moved or merged.

    Raises:
        FileNotFoundError: the lineage directory does not exist (#3585). Every
            caller checks for it first, so reaching here without one is a
            failure; it used to be an INFO "skipping" and None.
        FileExistsError: the destination under ``done/`` already exists as a
            non-directory file (#4259), naming both paths.
        LineageSourceError: `audit_dir` is not a directory strictly inside
            `<target_repo>/docs/lineage/active/`, or it holds the working
            directory or the target repository (#4303). Raised before anything
            on disk changes. It used to fall back to `audit_dir.name`, which
            for `Path(".")` is empty, so `done/` itself became the destination.
        OSError: the move or merge failed (#3585); it used to be logged without
            the repo and returned None, and the caller went on.

    Every failure alerts the operator, naming the directory and the repo.
    """
    def _alert(exc: Exception, consequence: str) -> None:
        alert.alert_operator(
            what=f"move the lineage {audit_dir} from active/ to done/",
            where="assemblyzero.workflows.requirements.audit.move_lineage_to_done",
            cause=f"{type(exc).__name__}: {exc}",
            consequence=consequence,
            repo=str(target_repo),
        )

    if not audit_dir.exists():
        missing = FileNotFoundError(
            f"cannot move the lineage to done/: {audit_dir} does not exist "
            f"(repo {target_repo})"
        )
        _alert(missing, "the workflow stops at finalize; nothing is moved")
        raise missing

    try:
        relative = _lineage_relative_path(audit_dir, target_repo)
    except LineageSourceError as exc:
        _alert(exc, "the workflow stops at finalize; nothing is moved")
        raise

    # Build destination by mirroring the structure under active/ to done/.
    # Previously this used audit_dir.name (last segment only), which threw
    # away the parent {issue}-{type}/ when the run-scoped subdirectory layout
    # introduced an extra path segment. Closes #1467.
    done_dir = target_repo / AUDIT_DONE_DIR / relative
    done_dir.parent.mkdir(parents=True, exist_ok=True)

    # #4259: never report success while active/ remains behind. When done_dir
    # already exists as a directory, merge active/ into it non-destructively
    # and remove active/. If done_dir is not a directory, raise naming both.
    if done_dir.exists():
        if not done_dir.is_dir():
            collision = FileExistsError(
                f"cannot move lineage {audit_dir} to {done_dir}: destination "
                f"exists and is not a directory (repo {target_repo})"
            )
            _alert(
                collision,
                "the workflow stops at finalize; active/ was not moved and done/ was not modified",
            )
            raise collision
        try:
            _merge_tree_into_done(audit_dir, done_dir)
        except OSError as exc:
            _alert(exc, "the lineage merge stopped partway; active/ still remains")
            raise
        logger.info("Merged lineage into existing done: %s -> %s", audit_dir.name, done_dir)
        return done_dir

    try:
        shutil.move(str(audit_dir), str(done_dir))
    except OSError as exc:
        _alert(exc, "the lineage stays in active/ and the workflow stops at finalize")
        raise
    logger.info("Moved lineage to done: %s -> %s", audit_dir.name, done_dir)
    return done_dir


# =============================================================================
# File Numbering and Saving
# =============================================================================


def next_file_number(audit_dir: Path) -> int:
    """Get next sequential file number.

    Scans audit_dir for NNN-*.* files and returns max + 1.

    Args:
        audit_dir: Path to the audit directory.

    Returns:
        Next file number (starts at 1 if directory is empty).
    """
    if not audit_dir.exists():
        return 1

    max_num = 0
    for f in audit_dir.iterdir():
        if f.is_file():
            match = re.match(r"^(\d{3})-", f.name)
            if match:
                num = int(match.group(1))
                max_num = max(max_num, num)

    return max_num + 1


def save_audit_file(
    audit_dir: Path,
    number: int,
    suffix: str,
    content: str,
) -> Path:
    """Save an audit file with sequential numbering.

    Args:
        audit_dir: Path to the audit directory.
        number: File number (1-999).
        suffix: File suffix (e.g., "draft.md", "verdict.md", "issue.md").
        content: File content.

    Returns:
        Path to the saved file.
    """
    filename = f"{number:03d}-{suffix}"
    file_path = audit_dir / filename
    file_path.write_text(content, encoding="utf-8")
    return file_path


# =============================================================================
# Template Loading (from AssemblyZero root)
# =============================================================================


def load_template(
    template_path: Path,
    assemblyzero_root: Path,
) -> str:
    """Load a template file from AssemblyZero root.

    Templates are part of AssemblyZero, not the target repo. This function
    enforces loading from assemblyzero_root to prevent path confusion.

    Args:
        template_path: Relative path to template (e.g., "docs/templates/0102...").
        assemblyzero_root: Path to AssemblyZero installation.

    Returns:
        Template content.

    Raises:
        FileNotFoundError: If template doesn't exist.
    """
    full_path = assemblyzero_root / template_path

    if not full_path.exists():
        raise FileNotFoundError(
            f"Template not found: {full_path}\n"
            f"Expected template at: {template_path}"
        )

    return full_path.read_text(encoding="utf-8")


def load_review_prompt(
    prompt_path: Path,
    assemblyzero_root: Path,
) -> str:
    """Load a review prompt from AssemblyZero root.

    Review prompts are part of AssemblyZero, not the target repo.

    Args:
        prompt_path: Relative path to prompt (e.g., "docs/skills/0702c...").
        assemblyzero_root: Path to AssemblyZero installation.

    Returns:
        Prompt content.

    Raises:
        FileNotFoundError: If prompt doesn't exist.
    """
    full_path = assemblyzero_root / prompt_path

    if not full_path.exists():
        raise FileNotFoundError(
            f"Review prompt not found: {full_path}\n"
            f"Expected prompt at: {prompt_path}"
        )

    return full_path.read_text(encoding="utf-8")


# =============================================================================
# Context Assembly
# =============================================================================


def validate_context_path(context_path: str, target_repo: Path) -> Path | None:
    """Validate and resolve a context file path.

    Security check: Reject paths outside target_repo.

    Args:
        context_path: User-provided path (may be relative or absolute).
        target_repo: Target repository root.

    Returns:
        Resolved absolute Path if valid, None if invalid.
    """
    path = Path(context_path)

    # Resolve to absolute path
    if not path.is_absolute():
        path = (target_repo / path).resolve()
    else:
        path = path.resolve()

    # Security check: must be under target_repo
    try:
        path.relative_to(target_repo)
    except ValueError:
        return None  # Path is outside target_repo

    # Existence check
    if not path.exists():
        return None

    return path


def assemble_context(
    context_files: list[str],
    target_repo: Path,
) -> str:
    """Assemble context content from multiple files.

    Args:
        context_files: List of paths to context files.
        target_repo: Target repository root.

    Returns:
        Assembled context as a single string with file headers; "" when no
        context file was named.

    Raises:
        ValueError: a named path is outside the target repo or does not exist
            (#3585). It used to be dropped, so the draft was built without the
            context the operator asked for and nobody was told.
        OSError: a named file cannot be read, after an ERROR line naming it
            (#3585); it used to be skipped, giving partial context.
    """
    if not context_files:
        return ""

    context_parts = []

    for ctx_path in context_files:
        path = validate_context_path(ctx_path, target_repo)
        if path is None:
            raise ValueError(_rejected_context_reason(ctx_path, target_repo))

        try:
            if path.is_file():
                content = path.read_text(encoding="utf-8", errors="replace")
                rel_path = path.relative_to(target_repo)
                context_parts.append(
                    f"## Reference: {rel_path}\n\n```\n{content}\n```"
                )
            elif path.is_dir():
                # Read all text files in directory
                for f in sorted(path.iterdir()):
                    if f.is_file() and f.suffix in (".md", ".py", ".json", ".yaml", ".txt"):
                        content = f.read_text(encoding="utf-8", errors="replace")
                        rel_path = f.relative_to(target_repo)
                        context_parts.append(
                            f"## Reference: {rel_path}\n\n```\n{content}\n```"
                        )
        except (OSError, UnicodeDecodeError) as exc:
            logger.error(
                "cannot read the context file %s (named as %s) in %s: %s: %s; "
                "the draft is not built on partial context",
                path, ctx_path, target_repo, type(exc).__name__, exc,
            )
            raise

    return "\n\n".join(context_parts)


def _rejected_context_reason(context_path: str, target_repo: Path) -> str:
    """Why ``validate_context_path`` rejected a path, in words, for the raise."""
    path = Path(context_path)
    resolved = path.resolve() if path.is_absolute() else (target_repo / path).resolve()
    if not resolved.is_relative_to(target_repo):
        return (
            f"context file {context_path} resolves to {resolved}, outside the "
            f"target repo {target_repo}; context must come from the repo"
        )
    return (
        f"context file {context_path} does not exist (looked for {resolved} "
        f"in the target repo {target_repo})"
    )


# =============================================================================
# LLD Status Tracking
# =============================================================================


GEMINI_REVIEW_HEADING = "### Gemini Review"


def _fence_marker(line: str) -> str:
    """The run of fence characters that opens or closes a code fence on
    ``line`` (three or more backticks or tildes after at most three spaces of
    indent), or "" when the line is not a fence line."""
    stripped = line.lstrip(" ")
    if len(line) - len(stripped) > 3 or not stripped:
        return ""
    char = stripped[0]
    if char not in "`~":
        return ""
    run = len(stripped) - len(stripped.lstrip(char))
    return char * run if run >= 3 else ""


def detect_gemini_review(lld_content: str) -> bool:
    """Detect whether an LLD contains a Gemini review section.

    A review section is the heading '### Gemini Review' as a line of its own:
    at the start of the line, outside any code fence, with nothing after it
    but whitespace (#2965). A document that only mentions the heading, quotes
    it in a fence, indents it into a code block or uses it as the start of a
    longer heading was not reviewed.

    This function has no production caller: the requirements workflow takes
    the flag from its own state (``nodes/finalize.py``, ``verdict_count``).

    Args:
        lld_content: The LLD markdown content to inspect.

    Returns:
        True if a '### Gemini Review' heading line is found outside a fence,
        False otherwise.
    """
    open_fence = ""
    for line in lld_content.splitlines():
        marker = _fence_marker(line)
        if open_fence:
            closes = (
                marker[:1] == open_fence[:1]
                and len(marker) >= len(open_fence)
                and not line.strip()[len(marker):]
            )
            if closes:
                open_fence = ""
            continue
        if marker:
            open_fence = marker
            continue
        if line.rstrip() == GEMINI_REVIEW_HEADING:
            return True
    return False


class LLDStatusEntry(TypedDict):
    """Schema for a single LLD status entry."""

    lld_path: str
    status: str  # "draft", "approved", "blocked"
    has_gemini_review: bool
    final_verdict: str | None
    last_review_date: str | None
    review_count: int


class LLDStatusCache(TypedDict):
    """Schema for lld-status.json cache file."""

    version: str
    last_updated: str
    issues: dict[str, LLDStatusEntry]


def _repo_key(target_repo: Path) -> str:
    """Stable identity for a target repo inside the shared cache file (#1160).

    The resolved absolute path, POSIX-normalised so the same repo reached via
    different separators or a relative path lands on one key. The cache is
    machine-local, so an absolute path is the right identity — repo *names*
    collide across the fleet, which is the collision this fix exists to end.

    A root that cannot be resolved raises, after an ERROR line (#3585). It
    used to fall back to the unresolved path, a different key, under which an
    approval was filed or looked up where no other run would find it.
    """
    try:
        return _main_worktree_root(target_repo).resolve().as_posix()
    except OSError as exc:
        logger.error(
            "cannot resolve the LLD approval cache key for %s: %s: %s",
            target_repo, type(exc).__name__, exc,
        )
        raise


def lld_status_path(target_repo: Path) -> Path:
    """Where THIS repo's approval cache lives: inside it, gitignored (#1970).

    Resolved against the MAIN worktree, not the calling one. A repo's worktrees
    are separate directories, and the pipeline runs stages from `{repo}-{issue}`
    worktrees; without this, each worktree would keep its own cache and an
    approval recorded in one would be invisible to the next.

    `data/` is the destination the universal CLAUDE.md names for agent-written
    state, and is gitignored fleet-wide, so writing here neither dirties the
    repo nor hides from the operator.
    """
    return _main_worktree_root(target_repo) / LLD_STATUS_RELATIVE


def _main_worktree_root(path: Path) -> Path:
    """The repo's MAIN worktree root, or ``path`` when it is not a git tree.

    Both the cache file's location and its repo key must agree on this. They
    did not at first: the path resolved to the main worktree while the key
    resolved to the calling tree, so an approval written from `{repo}-{issue}`
    landed under a key the repo itself never read -- caught by the worktree
    test below.

    A directory git reports is not a repository is its own root: that is an
    answer. Git is run under ``LC_ALL=C`` so that report reads the same on
    every machine. Any other failure, or an answer with nothing in it, raises
    ``GitOperationError`` with the rc and stderr (#3585): a dubious-ownership
    refusal, a corrupt repository. Every failure used to read as "not a git
    tree", so a worktree caller silently kept a cache of its own.
    """
    root = Path(path)
    common = subprocess.run(
        ["git", "rev-parse", "--git-common-dir"],
        cwd=str(root), capture_output=True, text=True,
        env={**os.environ, "LC_ALL": "C"},
    )
    if common.returncode != 0 and _NOT_A_REPOSITORY in common.stderr:
        return root
    if common.returncode != 0 or not common.stdout.strip():
        from assemblyzero.workflows.requirements.git_operations import GitOperationError

        raise GitOperationError(
            f"cannot find the main worktree of {root}: git rev-parse "
            f"--git-common-dir rc={common.returncode}, stdout "
            f"{common.stdout.strip()!r}, stderr: {common.stderr.strip() or '(empty)'}"
        )
    git_dir = Path(common.stdout.strip())
    if not git_dir.is_absolute():
        git_dir = (root / git_dir).resolve()
    return git_dir.parent


def _empty_status_file() -> dict:
    return {
        "version": LLD_STATUS_CACHE_VERSION,
        "last_updated": datetime.now(timezone.utc).isoformat(),
        "repos": {},
    }


def _read_status_file(target_repo: Path) -> dict:
    """The whole shared cache file, migrated forward to the repo-scoped layout.

    A pre-#1160 file is flat: ``issues`` keyed by bare issue number, with no
    record of which repo each entry came from. Those entries genuinely cannot
    be attributed, so they are moved aside under ``legacy_unscoped`` — kept on
    disk, never served to a repo. An approval whose provenance is unknown must
    not be trusted, which is #279's rule ("a stale approval must be
    invalidated") applied to provenance rather than to age. The cost of
    dropping them is one extra review per issue; the cost of honouring them is
    skipping a review the workflow was told to perform.

    No file is an answer: nothing was ever approved here. A file that exists
    and cannot be read, is not a JSON object, or has a ``repos`` field that is
    not an object alerts the operator and raises ``LLDStatusCacheError``
    naming it (#3585). Each used to read as an empty cache, and the next save,
    which rewrites the whole file, then destroyed every repo's approvals.
    """
    status_file = lld_status_path(target_repo)
    if not status_file.exists():
        return _empty_status_file()

    def _refuse(problem: str, cause: str) -> LLDStatusCacheError:
        alert.alert_operator(
            what=f"read the LLD approval cache {status_file}",
            where="assemblyzero.workflows.requirements.audit._read_status_file",
            cause=cause,
            consequence=(
                "the cache is neither read nor rewritten, so the approvals it "
                "holds survive; the workflow stops until the file is repaired"
            ),
            repo=str(target_repo),
        )
        return LLDStatusCacheError(f"the LLD approval cache {status_file} {problem}")

    try:
        data = json.loads(status_file.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        cause = f"{type(exc).__name__}: {exc}"
        raise _refuse(f"cannot be read: {cause}", cause) from exc

    if not isinstance(data, dict):
        raise _refuse(
            f"is not a JSON object (it holds {type(data).__name__})",
            f"top-level JSON value is {type(data).__name__}, not an object",
        )

    if "repos" not in data:
        legacy = data.get("issues")
        return {
            "version": LLD_STATUS_CACHE_VERSION,
            "last_updated": data.get(
                "last_updated", datetime.now(timezone.utc).isoformat()
            ),
            "repos": {},
            "legacy_unscoped": legacy if isinstance(legacy, dict) else {},
        }

    if not isinstance(data.get("repos"), dict):
        kind = type(data.get("repos")).__name__
        raise _refuse(
            f"has a 'repos' field that is not an object (it holds {kind})",
            f"'repos' is {kind}, not an object",
        )
    return data


def _prune_dead_repo_slices(raw: dict, *, keep: str) -> list[str]:
    """Drop slices whose repo path no longer exists. Returns what was pruned.

    #1160 scoped entries per repo and fixed the collision, but nothing ever
    removed a slice, so a deleted, renamed or moved repo left its approvals on
    disk permanently and the file grew without bound. A path that is gone cannot
    be the target of a future run, so its approvals can never be consulted
    again -- pruning them loses nothing.

    Two deliberate choices:

    **A missing path is not always a dead repo.** An unmounted drive or a
    temporarily-renamed checkout is pruned too, and its approvals are lost,
    costing one re-review. That is the affordable direction -- the opposite
    error is a cache that grows forever -- but it is a chosen tradeoff, not an
    accident.

    **``legacy_unscoped`` is never pruned.** It has no path to test, and it is
    deliberately retained history rather than live cache state.

    The slice being written is never pruned either: it is the repo the caller is
    running against, and a target that somehow fails an existence check mid-run
    should not have this run's own result discarded underneath it.
    """
    repos = raw.get("repos")
    if not isinstance(repos, dict):
        return []

    pruned = []
    for repo_key in list(repos):
        if repo_key == keep:
            continue
        if not Path(repo_key).exists():
            del repos[repo_key]
            pruned.append(repo_key)

    for repo_key in pruned:
        # Logged, not silent: an operator who notices a re-review they did not
        # expect needs to be able to find out why without reading this source.
        logger.info(
            "LLD status cache: pruned slice for %s (path no longer exists)", repo_key
        )
    return pruned


def load_lld_tracking(target_repo: Path) -> LLDStatusCache:
    """Load THIS target repo's slice of the shared LLD status cache.

    Args:
        target_repo: Target repository root. Now actually honoured — before
            #1160 it was discarded by path-joining against an absolute constant, so every
            repo read every other repo's entries.

    Returns:
        LLDStatusCache dict. Empty cache when the file is missing or carries
        nothing for this repo.

    Raises:
        LLDStatusCacheError: the file exists and cannot be read or understood
            (#3585), after alerting the operator.
    """
    raw = _read_status_file(target_repo)
    slice_ = raw.get("repos", {}).get(_repo_key(target_repo), {})
    issues = slice_.get("issues") if isinstance(slice_, dict) else None
    return {
        "version": LLD_STATUS_CACHE_VERSION,
        "last_updated": raw.get(
            "last_updated", datetime.now(timezone.utc).isoformat()
        ),
        "issues": issues if isinstance(issues, dict) else {},
    }


def save_lld_tracking(tracking: LLDStatusCache, target_repo: Path) -> None:
    """Write THIS target repo's slice back into the shared cache file.

    Read-modify-write of the whole file: other repos' slices are preserved
    untouched, so two target repos no longer overwrite each other (#1160).

    Args:
        tracking: LLDStatusCache dict for this repo.
        target_repo: Target repository root.
    """
    raw = _read_status_file(target_repo)
    raw.setdefault("repos", {})[_repo_key(target_repo)] = {
        "issues": tracking.get("issues", {}),
    }
    _prune_dead_repo_slices(raw, keep=_repo_key(target_repo))
    raw["version"] = LLD_STATUS_CACHE_VERSION
    raw["last_updated"] = datetime.now(timezone.utc).isoformat()

    status_file = lld_status_path(target_repo)
    status_file.parent.mkdir(parents=True, exist_ok=True)
    # #2964: write a sibling temp file and rename it over the live cache, so
    # an interrupted write can never leave a partial cache for the next read.
    staging = status_file.with_name(status_file.name + ".tmp")
    try:
        staging.write_text(
            json.dumps(raw, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(staging, status_file)
    except OSError:
        if staging.exists():
            staging.unlink()
        raise


def update_lld_status(
    issue_number: int,
    lld_path: str,
    review_info: dict,
    target_repo: Path,
) -> None:
    """Update tracking for a single issue.

    Args:
        issue_number: GitHub issue number.
        lld_path: Path to LLD file (relative or absolute).
        review_info: Dict with has_gemini_review, final_verdict, etc.
        target_repo: Target repository root.
    """
    # Make path relative to repo root for storage
    lld_path_obj = Path(lld_path)
    if lld_path_obj.is_absolute():
        try:
            lld_path = str(lld_path_obj.relative_to(target_repo))
        except ValueError:
            pass  # Keep as-is if not under target_repo

    # Load existing cache
    tracking = load_lld_tracking(target_repo)

    # Determine status
    if review_info.get("has_gemini_review"):
        if review_info.get("final_verdict") == "APPROVED":
            status = "approved"
        else:
            status = "blocked"
    else:
        status = "draft"

    # Update entry
    tracking["issues"][str(issue_number)] = {
        "lld_path": lld_path,
        "status": status,
        "has_gemini_review": review_info.get("has_gemini_review", False),
        "final_verdict": review_info.get("final_verdict"),
        "last_review_date": review_info.get("last_review_date"),
        "review_count": review_info.get("review_count", 0),
    }

    # Save
    save_lld_tracking(tracking, target_repo)


def _reset_lld_status_entry(issue_number: int, target_repo: Path) -> None:
    """Reset lld-status.json entry when regenerating an LLD.

    Issue #279: When an LLD is regenerated, the old approval status is stale
    and must be invalidated. The new LLD must go through fresh Gemini review.

    Args:
        issue_number: GitHub issue number.
        target_repo: Target repository root.
    """
    tracking = load_lld_tracking(target_repo)
    issue_key = str(issue_number)

    if issue_key in tracking["issues"]:
        # Reset to draft status, clear approval
        tracking["issues"][issue_key] = {
            "lld_path": f"docs\\lld\\active\\LLD-{issue_number:03d}.md",
            "status": "draft",
            "has_gemini_review": False,
            "final_verdict": None,
            "last_review_date": None,
            "review_count": 0,
        }
        save_lld_tracking(tracking, target_repo)


# =============================================================================
# Stage finality (#2609)
# =============================================================================
#
# The settlement record rides INSIDE this cache's per-issue entry rather than
# in a store of its own, because this file already has every property stage
# finality needs and had been missing only a reader: it is repo-scoped (#1160),
# lives in the repo's gitignored `data/` (#1970), survives arc rotation and
# `--fresh` because no branch carries it, and cleanup is documented never to
# delete it (`stages.py::_delete_landed_working_copies`).
#
# One consequence falls out for free and is correct: `_reset_lld_status_entry`
# (#279) rewrites the entry from scratch, so an explicit LLD regeneration drops
# the settlement for BOTH stages. Regenerating the LLD unsettles the spec
# derived from it, which is the downstream-chain rule #2609 asks for.


def load_settlement(
    issue_number: int, stage: str, target_repo: Path
) -> dict | None:
    """This issue's settlement record for ``stage``, or None."""
    tracking = load_lld_tracking(target_repo)
    entry = tracking["issues"].get(str(issue_number))
    if not isinstance(entry, dict):
        return None
    settlement = entry.get("settlement")
    if not isinstance(settlement, dict):
        return None
    record = settlement.get(stage)
    return record if isinstance(record, dict) else None


def save_settlement(
    issue_number: int, stage: str, record: dict, target_repo: Path
) -> None:
    """Record ``stage`` as settled, preserving every other field of the entry.

    Read-modify-write of the issue's entry, not a replacement: the approval
    fields this cache already carried are what a human reads, and a settlement
    write must not quietly drop them.
    """
    tracking = load_lld_tracking(target_repo)
    key = str(issue_number)
    entry = tracking["issues"].get(key)
    if not isinstance(entry, dict):
        entry = {}
    settlement = entry.get("settlement")
    if not isinstance(settlement, dict):
        settlement = {}
    settlement[stage] = record
    entry["settlement"] = settlement
    tracking["issues"][key] = entry
    save_lld_tracking(tracking, target_repo)


def unsettle(issue_number: int, stage: str, target_repo: Path) -> bool:
    """Drop ``stage``'s settlement. True when one was actually removed."""
    tracking = load_lld_tracking(target_repo)
    key = str(issue_number)
    entry = tracking["issues"].get(key)
    if not isinstance(entry, dict):
        return False
    settlement = entry.get("settlement")
    if not isinstance(settlement, dict) or stage not in settlement:
        return False
    del settlement[stage]
    entry["settlement"] = settlement
    tracking["issues"][key] = entry
    save_lld_tracking(tracking, target_repo)
    return True


def settled_stages(issue_number: int, target_repo: Path) -> list[str]:
    """Stages this issue has a settlement record for, in a stable order."""
    tracking = load_lld_tracking(target_repo)
    entry = tracking["issues"].get(str(issue_number))
    if not isinstance(entry, dict):
        return []
    settlement = entry.get("settlement")
    if not isinstance(settlement, dict):
        return []
    return sorted(k for k, v in settlement.items() if isinstance(v, dict))


# =============================================================================
# LLD Finalization
# =============================================================================


def save_final_lld(
    issue_number: int,
    lld_content: str,
    target_repo: Path,
) -> Path:
    """Save approved LLD to target_repo/docs/lld/active/.

    CRITICAL: This writes to target_repo, NOT assemblyzero_root.

    Args:
        issue_number: GitHub issue number.
        lld_content: Final LLD content.
        target_repo: Target repository root.

    Returns:
        Path to saved LLD file.
    """
    lld_dir = target_repo / LLD_ACTIVE_DIR
    lld_dir.mkdir(parents=True, exist_ok=True)

    lld_path = lld_dir / f"LLD-{issue_number:03d}.md"
    lld_path.write_text(lld_content, encoding="utf-8")
    return lld_path


# =============================================================================
# Slug Generation (Issue workflow)
# =============================================================================


def generate_slug(brief_file: str) -> str:
    """Generate slug from brief filename.

    Args:
        brief_file: Path to the brief file.

    Returns:
        Slug string (filename without extension, lowercase, hyphens for spaces).

    Examples:
        "governance-notes.md" -> "governance-notes"
        "My Feature Ideas.md" -> "my-feature-ideas"
    """
    filename = Path(brief_file).stem
    # Lowercase, replace spaces and underscores with hyphens
    slug = filename.lower().replace(" ", "-").replace("_", "-")
    # Remove any non-alphanumeric except hyphens
    slug = re.sub(r"[^a-z0-9-]", "", slug)
    # Collapse multiple hyphens
    slug = re.sub(r"-+", "-", slug)
    return slug.strip("-")


# =============================================================================
# Lineage Versioning (Standard 0012)
# =============================================================================


class ExistingLLDInfo(TypedDict):
    """Information about existing LLD and lineage for an issue.

    Note: lineage_path is always returned (even if directory doesn't exist yet)
    so that validation can create it to save error files. Use lineage_exists
    to check if the directory already exists.
    """

    lld_exists: bool
    lineage_exists: bool
    lld_path: Path | None
    lineage_path: Path  # Always returned - Issue #341


def check_existing_lld(issue_number: int, target_repo: Path) -> ExistingLLDInfo:
    """Check if LLD and/or lineage already exist for an issue.

    Per Standard 0012, before regenerating an LLD we must check for:
    - Existing LLD file: docs/lld/active/LLD-{issue}.md
    - Existing lineage directory: docs/lineage/active/{issue}-lld/

    Args:
        issue_number: GitHub issue number.
        target_repo: Target repository root.

    Returns:
        ExistingLLDInfo dict with existence flags and paths.
    """
    lld_path = target_repo / LLD_ACTIVE_DIR / f"LLD-{issue_number:03d}.md"
    lineage_path = target_repo / AUDIT_ACTIVE_DIR / f"{issue_number}-lld"

    return {
        "lld_exists": lld_path.exists(),
        "lineage_exists": lineage_path.exists(),
        "lld_path": lld_path if lld_path.exists() else None,
        # Issue #341: Always return lineage_path so validation can create
        # the directory and save error files for new LLDs
        "lineage_path": lineage_path,
    }


def shift_lineage_versions(issue_number: int, target_repo: Path) -> list[str]:
    """Shift existing lineage directories to preserve history.

    Per Standard 0012, when regenerating an LLD:
    1. Shift lineage: {issue}-lld-n1 -> {issue}-lld-n2 (if n1 exists)
    2. Rename current: {issue}-lld -> {issue}-lld-n1

    #3510: this no longer deletes the checkout's LLD or resets its
    ``lld-status.json`` entry. Both are tracked files in the operator's
    checkout, and a regeneration writes the new LLD and status into the LLD
    worktree (see ``git_operations.lld_write_root``), which overwrites both
    there. Deleting them here left the checkout dirty for nothing. Lineage is
    workflow audit data that target repos gitignore (#1458), so shifting it
    changes nothing tracked.

    Args:
        issue_number: GitHub issue number.
        target_repo: Target repository root.

    Returns:
        List of operations performed (for logging).
    """
    operations: list[str] = []
    active_dir = target_repo / AUDIT_ACTIVE_DIR

    # Paths
    lineage_current = active_dir / f"{issue_number}-lld"
    lineage_n1 = active_dir / f"{issue_number}-lld-n1"
    lineage_n2 = active_dir / f"{issue_number}-lld-n2"

    # Step 1: Shift n1 -> n2 (if n1 exists)
    if lineage_n1.exists():
        if lineage_n2.exists():
            # #3518: n2 is a lineage record, and lineage records are not
            # deleted. The oldest generation leaves the n-chain for
            # docs/lineage/discarded/, stamped, rather than the bin.
            from datetime import datetime

            discarded = (
                target_repo / "docs" / "lineage" / "discarded"
                / f"{issue_number}-lld-n2-{datetime.now().strftime('%Y%m%dT%H%M%S')}"
            )
            discarded.parent.mkdir(parents=True, exist_ok=True)
            lineage_n2.rename(discarded)
            operations.append(
                f"Moved aside: {lineage_n2.relative_to(target_repo)} -> "
                f"{discarded.relative_to(target_repo)} (oldest)"
            )
        lineage_n1.rename(lineage_n2)
        operations.append(
            f"Shifted: {lineage_n1.relative_to(target_repo)} -> "
            f"{lineage_n2.relative_to(target_repo)}"
        )

    # Step 2: Shift current -> n1 (if current exists)
    if lineage_current.exists():
        lineage_current.rename(lineage_n1)
        operations.append(
            f"Shifted: {lineage_current.relative_to(target_repo)} -> "
            f"{lineage_n1.relative_to(target_repo)}"
        )

    return operations


# =============================================================================
# Review Evidence Embedding
# =============================================================================


def embed_review_evidence(
    lld_content: str,
    verdict: str,
    review_date: str,
    review_count: int,
    reviewer_model: str = "",
    reviewer_spec: str = "",
) -> str:
    """Embed review evidence in LLD content.

    Adds/updates:
    1. Status field: "* **Status:** Approved ({reviewer model id}, {date})"
    2. Review Summary table entry
    3. Final Status marker at end of document

    Args:
        lld_content: Original LLD content.
        verdict: Review verdict ("APPROVED", "BLOCKED").
        review_date: ISO8601 date of review.
        review_count: Review iteration number.
        reviewer_model: The reviewer seat's resolved model id, from the
            run's resolution (#3565). Empty means the active profile's
            `requirements.review` seat. ``REVIEWER_MODEL`` is not read here:
            it stamped a model whatever reviewer had actually run.
        reviewer_spec: The reviewer seat's spec, beside the id in the table.

    Returns:
        Updated LLD content with embedded evidence.

    Raises:
        ValueError: the LLD has a Review Summary heading whose table is not in
            the expected form, so the evidence row cannot be added (#3585).
    """
    if not reviewer_model:
        from assemblyzero.core.seats import resolve_active

        seat = resolve_active("requirements.review")
        reviewer_model, reviewer_spec = seat.resolved_model_id, reviewer_spec or seat.spec
    reviewer_cell = f"`{reviewer_model}`" + (f" (`{reviewer_spec}`)" if reviewer_spec else "")
    # Update Status field if present
    # Pattern: * **Status:** Draft -> * **Status:** Approved (Gemini Review, date)
    status_pattern = re.compile(
        r"(\*\s*\*\*Status:\*\*)\s*\w+(?:\s*\([^)]*\))?",
        re.IGNORECASE,
    )
    new_status = f"\\1 {verdict.capitalize()} ({reviewer_model}, {review_date})"
    lld_content = status_pattern.sub(new_status, lld_content, count=1)

    # Update or create Review Summary table in Appendix
    review_entry = f"| {review_count} | {review_date} | {verdict} | {reviewer_cell} |"

    # Check if Review Summary table exists
    if "### Review Summary" in lld_content:
        # Find the table and add/update entry (supports both old 3-col and new 4-col format)
        table_pattern = re.compile(
            r"(### Review Summary\s*\n\n\| Review \| Date \| Verdict[^\n]*\|\n\|[^\n]+\|)\n",
            re.MULTILINE,
        )
        if table_pattern.search(lld_content):
            # Add new row after header
            lld_content = table_pattern.sub(
                f"\\1\n{review_entry}\n",
                lld_content,
            )
        else:
            # #3585: the evidence row used to be left out without a word, so
            # a finalized LLD carried no record of the review that passed it.
            raise ValueError(
                "the LLD has a '### Review Summary' heading but no table under "
                "it in the form '| Review | Date | Verdict ... |' with a "
                f"separator row, so the review evidence row {review_entry!r} "
                "cannot be embedded"
            )
    else:
        # Create Review Summary section before Final Status
        review_section = f"""

### Review Summary

| Review | Date | Verdict | Model |
|--------|------|---------|-------|
{review_entry}
"""
        # Add before Final Status or at end
        if "**Final Status:**" in lld_content:
            lld_content = lld_content.replace(
                "**Final Status:**",
                f"{review_section}\n**Final Status:**",
            )
        else:
            lld_content += review_section

    # Update Final Status
    final_status_pattern = re.compile(
        r"\*\*Final Status:\*\*\s*\w+",
        re.IGNORECASE,
    )
    if final_status_pattern.search(lld_content):
        lld_content = final_status_pattern.sub(
            f"**Final Status:** {verdict}",
            lld_content,
        )
    else:
        lld_content += f"\n\n**Final Status:** {verdict}\n"

    return lld_content
