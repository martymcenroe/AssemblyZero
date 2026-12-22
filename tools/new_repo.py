#!/usr/bin/env python3
"""
New Repository Setup Script

Scaffolds a complete new repository with the canonical AssemblyZero structure,
creates it on GitHub, and configures it for agent-driven development.

Usage:
    # Basic usage (private repo)
    python tools/new_repo.py MyNewProject

    # Public repo
    python tools/new_repo.py MyNewProject --public

    # Audit existing structure (no creation)
    python tools/new_repo.py MyNewProject --audit

    # Local only (skip GitHub creation)
    python tools/new_repo.py MyNewProject --no-github

See: docs/standards/0009-canonical-project-structure.md
"""

import argparse
import base64
import copy
import json
import logging
import os
import subprocess
import sys
import time
import tomllib
import urllib.parse
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

# Every Projects root the fleet keeps (#4773). A new repository's name is
# refused when any root already holds it, and --audit looks under each root
# (#4765, #4778). Called through the module, so a test's roots take effect.
from assemblyzero.core import alert as _alert
from assemblyzero.core import projects_root as fleet_roots


def alert_operator(*args: Any, **kwargs: Any) -> Any:
    """Dispatch operator alerts through assemblyzero.core.alert (#4083)."""
    return _alert.alert_operator(*args, **kwargs)

# Import AssemblyZero config for path resolution
try:
    from assemblyzero_config import _spellings, config
except ImportError:
    # Fallback if running from a different directory
    sys.path.insert(0, str(Path(__file__).parent))
    from assemblyzero_config import _spellings, config

# Dependabot enablement (#1331) — runs at step 20, inside the same
# classic_pat_session as steps 13-19 so it shares the in-process PAT.
# The dependabot.yml lanes (#5106) are named there too, so the enable tool's
# dry-run line and the rendered file read the same constants.
try:
    from enable_dependabot import (
        DEPENDABOT_PRIVATE_INTERVAL,
        DEPENDABOT_PRIVATE_PR_LIMIT,
        DEPENDABOT_PUBLIC_INTERVAL,
        DEPENDABOT_PUBLIC_PR_LIMIT,
        dependabot_lane,
        enable_dependabot_for_repo,
    )
except ImportError:
    sys.path.insert(0, str(Path(__file__).parent))
    from enable_dependabot import (
        DEPENDABOT_PRIVATE_INTERVAL,
        DEPENDABOT_PRIVATE_PR_LIMIT,
        DEPENDABOT_PUBLIC_INTERVAL,
        DEPENDABOT_PUBLIC_PR_LIMIT,
        dependabot_lane,
        enable_dependabot_for_repo,
    )

# #2182: npm manifest inspection, shared so the enabling side and any later
# audit agree on what "has a runnable test script" means.
try:
    from _npm_manifest import dirs_missing_test_script
except ImportError:
    sys.path.insert(0, str(Path(__file__).parent))
    from _npm_manifest import dirs_missing_test_script

# #3222: standard 0016's `required_status_checks.strict`, held once and shared
# with every tool that PUTs a branch-protection body.
try:
    from _branch_protection import REQUIRED_STATUS_CHECKS_STRICT
except ImportError:
    sys.path.insert(0, str(Path(__file__).parent))
    from _branch_protection import REQUIRED_STATUS_CHECKS_STRICT

# The App JWT the pr-sentinel installation check sends (#1822). One copy of
# the minting code, shared with tools/store_pr_sentinel_app_key.py (#4791).
# Called through the module, so a test patches it in one place.
try:
    import _github_app_jwt
except ImportError:
    sys.path.insert(0, str(Path(__file__).parent))
    import _github_app_jwt

# In-process classic PAT for privileged REST calls (ADR-0216).
# Branch protection PUT and repo settings PATCH used to shell out to
# `gh api` which reads GH_TOKEN from the env block (snoopable by sibling
# same-user processes); the PAT now lives only in the Python heap via
# classic_pat_session(). gh repo create --source . --push still reads
# GH_TOKEN for the workflow-scoped initial push — tracked in #1000.
import requests

_REQUEST_EXCEPTION = requests.RequestException
_TRANSIENT_HTTP_RETRY_DELAYS_S: tuple[float, ...] = (1.0, 2.0, 4.0)
_SENTINEL_RETRY_DELAYS_S: tuple[float, ...] = (1.0, 2.0)

try:
    from _pat_session import (
        DEFAULT_PAT_PATH,
        SECRET_CLASSIC_PAT,
        SECRET_PR_SENTINEL_APP,
        PinentryUnavailable,
        classic_pat_session,
        pr_sentinel_app_session,
    )
except ImportError:
    sys.path.insert(0, str(Path(__file__).parent))
    from _pat_session import (
        DEFAULT_PAT_PATH,
        SECRET_CLASSIC_PAT,
        SECRET_PR_SENTINEL_APP,
        PinentryUnavailable,
        classic_pat_session,
        pr_sentinel_app_session,
    )


# ---------------------------------------------------------------------------
# Schema types and exceptions
# ---------------------------------------------------------------------------

class SchemaValidationError(Exception):
    """Raised when schema structure is invalid."""


# ---------------------------------------------------------------------------
# Schema-driven structure functions (Issue #99 / LLD-099)
# ---------------------------------------------------------------------------

# Default schema location: co-located with standard 0009
_DEFAULT_SCHEMA_PATH = Path(__file__).parent.parent / "docs" / "standards" / "0009-structure-schema.json"

# No Cerberus PEM at all (#4724, #4728). The per-repository Cerberus secrets
# are read by nothing since Auto Review's retirement (#3663), so the scaffolder
# deploys none: the --cerberus-pem and --cerberus-pem-gpg flags went with the
# retired Cerberus deploy tool, whose helpers they called, and the #1543
# fallback to ~/.secrets/cerberus-pem.gpg went with the #1206 gate.

# Canonical location for the encrypted pr-sentinel App credential bundle
# (App ID on line 1, private-key PEM after), used by the installation
# check (#1822). Absent file => the check fails and is counted (#4785):
# a check that never ran is never folded into a pass.
# tools/store_pr_sentinel_app_key.py creates the file.
DEFAULT_PR_SENTINEL_APP_GPG = Path.home() / ".secrets" / "pr-sentinel-app.gpg"

# How _pat_session words a cancelled passphrase prompt (#4785). The only
# failure to decrypt that is the operator's own decision, and so the only
# pr-sentinel outcome kept out of the GitHub-side count.
PINENTRY_DECLINED = "decrypt declined by operator"

# Operator-owned list of post-create hook modules (#3588, ADR-0216 section 8):
# one absolute path per line, '#' starts a comment. Lives outside every repo,
# so this public script never names what the hooks do or which repos they
# serve. Empty file => no hooks, on purpose. Absent file => a GitHub run fails
# (#4186): the list lives under each side's own home, so a run from the side
# without one would skip every hook and still report success.
DEFAULT_POST_CREATE_HOOKS = Path.home() / ".claude" / "new-repo-post-create-hooks.txt"


def load_structure_schema(schema_path: Path | None = None) -> dict:
    """Load and validate the project structure schema from JSON file.

    Args:
        schema_path: Path to schema file. Defaults to standard location.

    Returns:
        Parsed and validated schema dictionary.

    Raises:
        FileNotFoundError: If schema file doesn't exist.
        json.JSONDecodeError: If schema is invalid JSON.
        SchemaValidationError: If schema structure is invalid.
    """
    path = schema_path or _DEFAULT_SCHEMA_PATH
    if not path.exists():
        raise FileNotFoundError(f"Schema file not found: {path}")

    text = path.read_text(encoding="utf-8")
    schema = json.loads(text)

    # Validate required top-level keys
    for key in ("version", "directories", "files"):
        if key not in schema:
            raise SchemaValidationError(
                f"Schema missing required key: '{key}'"
            )

    # Security validation
    validate_paths_no_traversal(schema)

    return schema


def _flatten_dirs_recursive(
    entries: dict, prefix: str = "", required_only: bool = False
) -> list[str]:
    """Recursively flatten nested directory entries into path list."""
    result = []
    for name, entry in entries.items():
        path = f"{prefix}{name}" if not prefix else f"{prefix}/{name}"
        if required_only and not entry.get("required", True):
            continue
        result.append(path)
        children = entry.get("children")
        if children:
            result.extend(
                _flatten_dirs_recursive(children, path, required_only)
            )
    return result


def flatten_directories(
    schema: dict, required_only: bool = False
) -> list[str]:
    """Flatten nested directory structure into list of paths.

    Args:
        schema: The loaded project structure schema.
        required_only: If True, only return required directories.

    Returns:
        List of directory paths relative to project root.
    """
    return _flatten_dirs_recursive(
        schema.get("directories", {}), "", required_only
    )


def flatten_files(
    schema: dict, required_only: bool = False
) -> list[dict[str, Any]]:
    """Flatten file definitions into list of file configs.

    Args:
        schema: The loaded project structure schema.
        required_only: If True, only return required files.

    Returns:
        List of file configurations with path and metadata.
    """
    result = []
    for path, entry in schema.get("files", {}).items():
        if required_only and not entry.get("required", True):
            continue
        result.append({"path": path, **entry})
    return result


def validate_paths_no_traversal(schema: dict) -> None:
    """Validate that no paths in schema contain traversal sequences.

    Raises:
        SchemaValidationError: If any path contains '..' or is absolute.
    """
    all_paths = flatten_directories(schema) + [
        f["path"] for f in flatten_files(schema)
    ]
    for p in all_paths:
        if ".." in p:
            raise SchemaValidationError(
                f"Path traversal detected in schema path: '{p}'"
            )
        if p.startswith(("/", "\\")):
            raise SchemaValidationError(
                f"Absolute path detected in schema path: '{p}'"
            )


def validate_template_files_exist(
    schema: dict, template_dir: Path
) -> None:
    """Validate that all referenced template files exist.

    Raises:
        SchemaValidationError: If any referenced template file doesn't exist.
    """
    for path, entry in schema.get("files", {}).items():
        template = entry.get("template")
        if template:
            template_path = template_dir / template
            if not template_path.exists():
                raise SchemaValidationError(
                    f"Referenced template file not found: '{template}' "
                    f"(for file '{path}', looked in {template_dir})"
                )


def create_structure(
    root: Path,
    schema: dict,
    force: bool = False,
    logger: logging.Logger | None = None,
) -> dict:
    """Create project directory structure from schema.

    Args:
        root: Root directory where structure should be created.
        schema: The loaded project structure schema.
        force: If True, overwrite existing files. If False, skip existing.
        logger: Optional logger for progress output.

    Returns:
        Dict with created_dirs, created_files, skipped_files lists.
    """
    result = {"created_dirs": [], "created_files": [], "skipped_files": []}

    # Create directories
    for dir_path in flatten_directories(schema):
        full = root / dir_path
        full.mkdir(parents=True, exist_ok=True)
        result["created_dirs"].append(dir_path)
        if logger:
            logger.info("Created directory: %s", dir_path)

    # Create files (empty placeholders unless template specified)
    for file_info in flatten_files(schema):
        path = file_info["path"]
        full = root / path
        full.parent.mkdir(parents=True, exist_ok=True)

        if full.exists() and not force:
            result["skipped_files"].append(path)
            if logger:
                logger.info("Skipped (exists): %s", path)
            continue

        # Create empty file (templates handled by the main workflow,
        # not the schema create_structure — the main() function writes
        # actual content for CLAUDE.md, README.md, etc.)
        full.touch()
        result["created_files"].append(path)
        if logger:
            logger.info("Created file: %s", path)

    return result


def audit_project_structure(
    project_root: Path, schema: dict
) -> dict:
    """Validate project structure against schema.

    Args:
        project_root: Root directory of project to audit.
        schema: The loaded project structure schema.

    Returns:
        Dict with missing_required_dirs, missing_required_files,
        missing_optional_dirs, missing_optional_files, and valid flag.
    """
    result = {
        "missing_required_dirs": [],
        "missing_required_files": [],
        "missing_optional_dirs": [],
        "missing_optional_files": [],
        "valid": True,
    }

    # Check all directories
    all_dirs = flatten_directories(schema)
    required_dirs = set(flatten_directories(schema, required_only=True))

    for d in all_dirs:
        if not (project_root / d).exists():
            if d in required_dirs:
                result["missing_required_dirs"].append(d)
                result["valid"] = False
            else:
                result["missing_optional_dirs"].append(d)

    # Check all files
    all_files = flatten_files(schema)
    required_file_paths = {
        f["path"] for f in flatten_files(schema, required_only=True)
    }

    for f in all_files:
        path = f["path"]
        if not (project_root / path).exists():
            if path in required_file_paths:
                result["missing_required_files"].append(path)
                result["valid"] = False
            else:
                result["missing_optional_files"].append(path)

    return result


def validate_name(name: str) -> tuple[bool, str]:
    """
    Validate repository name.

    Args:
        name: The proposed repository name

    Returns:
        Tuple of (is_valid, error_message)
    """
    if not name:
        return False, "Name cannot be empty"

    if not (
        name[0].isascii()
        and name[0].isalpha()
        and all(ch.isascii() and (ch.isalnum() or ch in "_-") for ch in name[1:])
    ):
        return False, "Name must start with a letter and contain only letters, numbers, hyphens, and underscores"

    if len(name) > 100:
        return False, "Name cannot exceed 100 characters"

    return True, ""


def detach_stdin() -> bool:
    """
    Replace this process's stdin with the null device (#1806).

    During a run, gpg's pinentry may fail to steal window focus. If the
    operator types or pastes the passphrase while focus is wrong, those
    keystrokes land on whatever holds the terminal -- which must never be
    this process. After this call, anything typed at the controlling
    terminal never reaches this process: it cannot be read, echoed, or
    logged here.

    The passphrase belongs to pinentry, which reads from its own handle,
    never from this process's stdin: a dialog on Windows, and on Ubuntu
    pinentry-curses, which opens the terminal itself. gpg tells pinentry
    which terminal from GPG_TTY, or failing that from its own stdin, which
    after this call is the null device. So the terminal's name goes into
    GPG_TTY first (#4179). It names a device and carries no secret. A run
    with no terminal at all (cron, a pipe) records nothing, and gpg fails
    loudly rather than accept a secret through the wrong channel.

    Returns:
        True if stdin was detached, False if there was no real stdin to
        detach (already closed, or no file descriptor -- e.g. under a test
        harness that captures output).
    """
    try:
        fd = sys.stdin.fileno()
    except (AttributeError, ValueError, OSError):
        # No real stdin -- nothing can be typed into it, so nothing to do.
        return False

    # os.ttyname does not exist on Windows, where pinentry is a dialog and
    # needs no terminal.
    if hasattr(os, "ttyname") and os.isatty(fd):
        try:
            os.environ["GPG_TTY"] = os.ttyname(fd)
        except OSError as e:
            print(
                f"ERROR: could not determine controlling tty for GPG_TTY: {e}",
                file=sys.stderr,
            )

    try:
        with open(os.devnull, "rb") as devnull:
            os.dup2(devnull.fileno(), fd)
    except OSError as e:
        msg = f"failed to detach stdin (security requirement #1806): {e}"
        print(f"ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what="detach stdin before pinentry",
            where="tools/new_repo.py, detach_stdin",
            cause=msg,
            consequence="stopped startup; refusing to run while stdin could capture passphrase keystrokes",
            repo="AssemblyZero",
        )
        raise RuntimeError(msg) from e
    return True


def get_github_username() -> str:
    """Get the authenticated GitHub username."""
    result = subprocess.run(
        ["gh", "api", "user", "-q", ".login"],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
    )
    return result.stdout.strip()


def check_remote_repo_exists(github_user: str, name: str) -> dict[str, Any] | None:
    """
    Look up <github_user>/<name> on GitHub before anything local is written.

    Runs through the `gh` CLI, which uses the already-configured
    fine-grained PAT. That matters: this is a pre-flight check, and it must
    not trigger a pinentry prompt for the classic PAT before the operator
    even knows whether the run can proceed.

    Args:
        github_user: The authenticated GitHub account name.
        name: The repository name being requested.

    Returns:
        The repo's JSON metadata if it exists, or None if GitHub reports it
        does not.

    Raises:
        RuntimeError: If existence could not be determined -- an auth
            failure, a network error, or a missing `gh`. The caller must
            treat this as "unknown", never as "does not exist"; proceeding
            on an unverified name is what #1805 is about.
    """
    try:
        result = subprocess.run(
            ["gh", "api", f"repos/{github_user}/{name}"],
            capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL,
            check=False,
        )
    except FileNotFoundError as e:
        raise RuntimeError("`gh` CLI not found on PATH") from e
    except subprocess.TimeoutExpired as e:
        raise RuntimeError("timed out querying GitHub") from e

    if result.returncode == 0:
        try:
            return json.loads(result.stdout)
        except json.JSONDecodeError as e:
            raise RuntimeError(f"unparseable response from GitHub: {e}") from e

    # A 404 is the answer we want: the name is free.
    stderr = (result.stderr or "").lower()
    if "404" in stderr or "not found" in stderr:
        return None

    raise RuntimeError(result.stderr.strip() or f"gh exited {result.returncode}")


def _poetry_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """Environment for nested Poetry calls: shed caller's VIRTUAL_ENV (#4809)."""
    env = dict(os.environ if base is None else base)
    env.pop("VIRTUAL_ENV", None)
    env.pop("POETRY_ACTIVE", None)
    return env


DEFAULT_COMMAND_TIMEOUT_SECONDS = 60
POETRY_ADD_TIMEOUT_SECONDS = 300


def run_command(
    cmd: list[str],
    cwd: Path | None = None,
    check: bool = True,
    env: dict[str, str] | None = None,
    timeout: int = DEFAULT_COMMAND_TIMEOUT_SECONDS,
) -> subprocess.CompletedProcess:
    """
    Run a shell command.

    Nested Poetry invocations strip the caller's ``VIRTUAL_ENV`` and
    ``POETRY_ACTIVE`` so ``poetry init`` / ``poetry add`` never act on
    AssemblyZero's own environment (#4809).

    Args:
        cmd: Command as list of strings
        cwd: Working directory
        check: Whether to raise on non-zero exit
        env: Optional explicit environment mapping
        timeout: Subprocess timeout in seconds (default: 60)

    Returns:
        CompletedProcess result
    """
    effective_env = env
    if effective_env is None and cmd and Path(cmd[0]).name.lower().startswith("poetry"):
        effective_env = _poetry_env()
    return subprocess.run(
        cmd, cwd=cwd, capture_output=True, text=True, check=check, timeout=timeout,
        stdin=subprocess.DEVNULL, env=effective_env,
    )


def _detect_poetry_env(project_path: Path) -> str | None:
    """Return the Poetry environment path created for project_path, or None (#4809)."""
    try:
        r = run_command(["poetry", "env", "info", "--path"], cwd=project_path, check=False)
    except (subprocess.TimeoutExpired, OSError):
        return None
    if r.returncode != 0:
        return None
    path_str = (r.stdout or "").strip()
    return path_str or None


def create_directory_structure(project_path: Path) -> list[str]:
    """
    Create the canonical directory structure from schema.

    Args:
        project_path: Path to the project root

    Returns:
        List of created directories
    """
    schema = load_structure_schema()
    all_dirs = flatten_directories(schema)
    created = []

    for dir_path in all_dirs:
        full_path = project_path / dir_path
        full_path.mkdir(parents=True, exist_ok=True)

        # Add .gitkeep to empty directories
        gitkeep = full_path / ".gitkeep"
        if not any(full_path.iterdir()):
            gitkeep.touch()

        created.append(str(dir_path))

    return created


def create_project_json(project_path: Path, name: str, github_user: str) -> None:
    """
    Create the .claude/project.json file.

    Args:
        project_path: Path to the project root
        name: Project name
        github_user: GitHub username
    """
    project_json = project_json_content(project_path, name, github_user)
    project_json_path = project_path / ".claude" / "project.json"
    project_json_path.write_text(json.dumps(project_json, indent=2) + "\n", encoding='utf-8')


def windows_spelling(path: Path) -> str:
    """How Windows names `path`, for PROJECT_ROOT_WINDOWS (#4180, #4763).

    A path on a Windows drive has its `C:\\...` spelling. A path on Ubuntu's own
    disk has none of its own: Windows reaches it through the WSL share,
    `\\\\wsl.localhost\\<distro>\\home\\...`, for the distro this runs in. With
    WSL_DISTRO_NAME unset there is no such share, and the POSIX path is kept.
    """
    spelled = _spellings(path)["windows"]
    posix = path.as_posix()
    distro = os.environ.get("WSL_DISTRO_NAME", "")
    if spelled != posix or not distro or not posix.startswith("/"):
        return spelled
    return "\\\\wsl.localhost\\" + distro + posix.replace("/", "\\")


def project_json_content(project_path: Path, name: str, github_user: str) -> dict:
    """What create_project_json writes, built without touching the disk."""
    # Every path naming the repository comes from where it is (#4763), never
    # from the Projects root: a repository on ext4 is not under that root.
    project_unix = _spellings(project_path)["unix"]
    # #4806: never write AssemblyZero's absolute location into a new
    # repository's tracked project.json; assemblyzero-generate resolves the
    # logical name "AssemblyZero" from the per-machine setting at run time.
    return {
        "variables": {
            "PROJECT_ROOT": project_unix,
            # The Windows spelling whichever side runs this: from Ubuntu,
            # project_path is /mnt/c/... (#4180), or on ext4 the WSL share (#4763).
            "PROJECT_ROOT_WINDOWS": windows_spelling(project_path),
            "PROJECT_NAME": name,
            "GITHUB_REPO": f"{github_user}/{name}",
            "TOOLS_DIR": f"{project_unix}/tools",
            "WORKTREE_PATTERN": f"{name}-{{ID}}"
        },
        "inherit_from": "AssemblyZero",
        # Whose spelling PROJECT_ROOT and TOOLS_DIR hold (#4180). Git Bash
        # writes /c/..., Ubuntu writes /mnt/c/..., and Ubuntu opens both
        # through its /c symlink (ADR-0004).
        "unix_paths_from": "git-bash" if os.name == "nt" else "linux",
    }


PROJECT_TYPES = ("minimal", "python", "chrome-extension", "pypi", "cf-worker", "web")

# ---------------------------------------------------------------------------
# Python versions the fleet actually runs (#2274)
# ---------------------------------------------------------------------------
#
# The scaffolder stamped `^3.10` into every new repo's pyproject and `"3.10"`
# into its release workflow. That is the #2185 defect class built into the
# generator: a floor nothing in the fleet runs pushes the resolver toward
# package versions with no cp314 wheels, and on a machine with no C compiler
# the source build fails, so `poetry install` exits nonzero forever.
#
# These are TWO values on purpose, and the difference is not drift.
#
# The FLOOR is a claim about compatibility: the oldest interpreter the project
# says it supports. It bounds what the resolver may choose.
#
# The CI version is what a workflow actually installs and runs on. Testing and
# building on the version the fleet really uses is what catches the breakage
# operators hit; a workflow pinned to the floor would go green on an
# interpreter nobody runs, which is the same blindness #2185 was about, only
# pointed the other way.
#
# Both track AssemblyZero's own configuration, and `tests/unit/test_new_repo_python_version.py`
# asserts that rather than trusting this comment -- if the parent repo's floor
# or CI version moves, the scaffolder is failed until it follows.
FLEET_PYTHON_FLOOR = "3.12"
FLEET_PYTHON_CI = "3.14"

#: Substituted into the release workflow template. A sentinel rather than an
#: f-string because GitHub Actions templates carry `${{ }}`, which an f-string
#: would force every future editor to double.
_PYTHON_CI_SENTINEL = "__FLEET_PYTHON_CI__"


def _project_specific_context(project_type: str, name: str) -> str:
    """Return the "## Project-Specific Context" section for the given project type.

    Each stub:
      - Names the stack concretely so the next agent doesn't have to guess
      - Leaves a TODO for project-specific additions
      - References ADR 0219 explicitly so the boundary stays load-bearing

    Stubs MUST be ADDITIVE only — no restating of universal CLAUDE.md content
    (merge sequence, Closes #N rules, branch protection, banned commands,
    GitHub CLI safety). Verified by tests/test_new_repo.py.

    Per #1291: default 'minimal' on operator silence — better to emit a blank
    that the operator fills in than guess wrong for unrecognized types.
    """
    if project_type == "minimal":
        return (
            "## Project-Specific Context\n"
            "\n"
            "_TODO: Add tech stack, architecture, file map, project-type-specific notes,\n"
            "and any workflow overrides specific to this project. The universal\n"
            "CLAUDE.md (auto-loaded by Claude Code's parent-directory traversal) covers\n"
            "fleet-wide rules -- this file only adds what's true for THIS repo\n"
            "specifically. Restating universal content here creates drift on every\n"
            "universal-CLAUDE.md edit (ADR 0219)._\n"
        )
    if project_type == "python":
        return (
            "## Project-Specific Context\n"
            "\n"
            "**Stack:** Python (Poetry); pytest suite at `tests/`. Layout details in\n"
            "the TODO block below.\n"
            "\n"
            f"_TODO: Add source layout (single-package under `src/{name}/`, script\n"
            "collection in `tools/`, or another shape), architecture notes, key modules,\n"
            "project-specific gotchas, and any workflow overrides. The universal CLAUDE.md\n"
            "(auto-loaded) covers fleet-wide rules -- only add what's true for THIS repo\n"
            "specifically (ADR 0219)._\n"
        )
    if project_type == "chrome-extension":
        return (
            "## Project-Specific Context\n"
            "\n"
            "**Stack:** Chrome extension, Manifest V3. Source under `extensions/` (or `src/`).\n"
            "Tests via jest + jsdom. Build/bundle via the project's chosen tooling (esbuild,\n"
            "webpack, or vite -- confirm in `package.json` scripts).\n"
            "\n"
            "_TODO: Add MV3 service-worker entry point, content-script layout,\n"
            "message-passing notes, and the manifest version. The universal CLAUDE.md\n"
            "(auto-loaded) covers fleet-wide rules -- only add what's true for THIS\n"
            "repo specifically (ADR 0219)._\n"
        )
    if project_type == "pypi":
        return (
            "## Project-Specific Context\n"
            "\n"
            f"**Stack:** Python (Poetry), published to PyPI. Source under `src/{name}/`,\n"
            "entry points in `[project.scripts]`, release via\n"
            "`.github/workflows/release.yml` on tag push. Pending-publisher registration\n"
            "on PyPI documented in runbook 0934.\n"
            "\n"
            "_TODO: Add public-API stability notes, versioning policy, and any\n"
            "release-time checks the project requires. The universal CLAUDE.md\n"
            "(auto-loaded) covers fleet-wide rules -- only add what's true for THIS\n"
            "repo specifically (ADR 0219)._\n"
        )
    if project_type == "cf-worker":
        return (
            "## Project-Specific Context\n"
            "\n"
            "**Stack:** Cloudflare Worker. Source under `src/`. Deploy via `wrangler`\n"
            "(config in `wrangler.toml`). Local dev: `wrangler dev`. Secrets / env\n"
            "via `wrangler secret put`.\n"
            "\n"
            "_TODO: Add the Worker's route map, KV/D1/R2 bindings, observability\n"
            "notes, and the staging-vs-prod environment split. The universal\n"
            "CLAUDE.md (auto-loaded) covers fleet-wide rules -- only add what's true\n"
            "for THIS repo specifically (ADR 0219)._\n"
        )
    if project_type == "web":
        return (
            "## Project-Specific Context\n"
            "\n"
            "**Stack:** Web (static or SPA). Confirm the framework in `package.json`.\n"
            "Deploy target documented in the project's own README (commonly Cloudflare\n"
            "Pages, GitHub Pages, or Netlify for this fleet).\n"
            "\n"
            "_TODO: Add the routing structure, asset pipeline, and any deploy hooks\n"
            "specific to this repo. The universal CLAUDE.md (auto-loaded) covers\n"
            "fleet-wide rules -- only add what's true for THIS repo specifically\n"
            "(ADR 0219)._\n"
        )
    raise ValueError(
        f"Unknown project_type: {project_type!r}. "
        f"Choose one of: {', '.join(PROJECT_TYPES)}"
    )


def create_claude_md(
    project_path: Path,
    name: str,
    github_user: str,
    project_type: str = "minimal",
) -> None:
    """Create the project CLAUDE.md file, holding claude_md_content()."""
    claude_md_path = project_path / "CLAUDE.md"
    claude_md_path.write_text(
        claude_md_content(project_path, name, github_user, project_type), encoding='utf-8')


def claude_md_content(
    project_path: Path,
    name: str,
    github_user: str,
    project_type: str = "minimal",
) -> str:
    """
    What create_claude_md writes, built without touching the disk.

    Emits the lean per-repo template per ADR 0219 (#1258): identifiers plus
    a project-type-specific Project-Specific Context stub (per #1291).
    Everything else (merge sequence, PR rules, branch protection, GitHub CLI
    safety) lives in the universal CLAUDE.md auto-loaded by Claude Code's
    parent-directory traversal -- NOT restated here, to avoid drift on every
    universal-CLAUDE.md edit.

    Args:
        project_path: Path to the project root
        name: Project name
        github_user: GitHub username
        project_type: One of PROJECT_TYPES. Default 'minimal' on operator
            silence -- better to emit a TODO than guess wrong (#1291).

    See: #1266 (minimum-viable slice), #1291 (project-type branching),
    #1292 (test coverage), #1258 (ADR 0219).
    """
    # From where the repository is, not the Projects root (#4763).
    project_unix = _spellings(project_path)["unix"]
    # The line labelled Windows holds a path Windows opens (#4777): from Ubuntu,
    # C:\... for a drive path and the WSL share for an ext4 one.
    project_windows = windows_spelling(project_path)
    context_block = _project_specific_context(project_type, name)

    # Footer: invitation to document workflow overrides explicitly. Pushes
    # the minimal-type emission over the lint stub threshold AND signals to
    # the next agent where overrides belong (per ADR 0219). Cheap content,
    # high signal — "no overrides yet" is itself a useful claim.
    overrides_footer = (
        "## Workflow Overrides\n"
        "\n"
        "_None yet. If this project needs to override any universal CLAUDE.md\n"
        "rule (e.g., a custom merge tool, a special test convention), document\n"
        "the override here with explicit language (\"override\") per ADR 0219._\n"
    )

    content = f"""# CLAUDE.md - {name} Project

You are a team member on the {name} project, not a tool.

## Project Identifiers

- **Repository:** `{github_user}/{name}`
- **Project Root (Windows):** `{project_windows}`
- **Project Root (Unix):** `{project_unix}`
- **Worktree Pattern:** `{name}-{{IssueID}}` (e.g., `{name}-45`)

{context_block}
## Data Directories

Three of them, and only one is committed.

- `data/`: ephemeral session artifacts (transcripts, run logs, pickup state). Not committed.
- `data-dl/`: downloaded material (papers, drafts, exports, recordings). Not committed -- ignored by this repo's own `.gitignore`, not merely by the machine's global one. See `data-dl/README.md`. (AssemblyZero #2485.)
- `data-g/`: source-of-truth data the runtime treats as authoritative (rosters, corpora, configs). Git-tracked for durability. See `data-g/README.md`. (AssemblyZero #1563.)

The `-g` is for git-tracked. If a file is here because you downloaded it, it belongs in `data-dl/`.

{overrides_footer}"""
    return content


_LICENSE_DISPLAY = {
    "polyform": "PolyForm Noncommercial 1.0.0",
    "mit": "MIT",
}


def create_readme(
    project_path: Path,
    name: str,
    license_id: str = "polyform",
    lang: str = "python",
) -> None:
    """
    Create the README.md file.

    Args:
        project_path: Path to the project root
        name: Project name
        license_id: License choice ("polyform" or "mit")
        lang: Project language bootstrap ("python" or "none")
    """
    license_label = _LICENSE_DISPLAY.get(license_id, "PolyForm Noncommercial 1.0.0")
    if lang == "none":
        quick_start = """## Quick Start

Add setup and run instructions for this project here."""
    else:
        quick_start = """## Quick Start

```bash
# Installation
poetry install

# Tests
poetry run pytest
```"""
    content = f"""# {name}

> One-line description of what this project does.

## Overview

Brief (2-3 sentence) description of the project's purpose and value.

## Status

| Aspect | Status |
|--------|--------|
| Development | Active |
| Documentation | In Progress |
| Tests | None |

{quick_start}

## Project Structure

```
{name}/
├── src/            # Application source code
├── tests/          # Test suites
├── docs/           # Documentation
└── tools/          # Development utilities
```

## Documentation

- [Architecture](docs/adrs/) - Architecture Decision Records
- [Standards](docs/standards/) - Coding and process standards
- [Runbooks](docs/runbooks/) - Operational procedures

## Development

This project follows [AssemblyZero](https://github.com/martymcenroe/AssemblyZero) conventions:
- Worktree isolation for all code changes
- Pre-merge gates (implementation + test reports)
- Session logging for agent continuity

## License

{license_label} - See LICENSE file.

---

*Managed under [AssemblyZero](https://github.com/martymcenroe/AssemblyZero) governance.*
"""
    readme_path = project_path / "README.md"
    readme_path.write_text(content, encoding='utf-8')


def create_license(project_path: Path, github_user: str) -> None:
    """
    Create the PolyForm Noncommercial LICENSE file.

    Args:
        project_path: Path to the project root
        github_user: GitHub username for copyright notice
    """
    year = datetime.now(tz=UTC).year
    content = f"""# PolyForm Noncommercial License 1.0.0

<https://polyformproject.org/licenses/noncommercial/1.0.0>

## Acceptance

In order to get any license under these terms, you must agree
to them as both strict obligations and conditions to all
your licenses.

## Copyright License

The licensor grants you a copyright license for the
software to do everything you might do with the software
that would otherwise infringe the licensor's copyright
in it for any permitted purpose.  However, you may
only distribute the software according to [Distribution
License](#distribution-license) and make changes or new works
based on the software according to [Changes and New Works
License](#changes-and-new-works-license).

## Distribution License

The licensor grants you an additional copyright license
to distribute copies of the software.  Your license
to distribute covers distributing the software with
changes and new works permitted by [Changes and New Works
License](#changes-and-new-works-license).

## Notices

You must ensure that anyone who gets a copy of any part of
the software from you also gets a copy of these terms or the
URL for them above, as well as copies of any plain-text lines
beginning with `Required Notice:` that the licensor provided
with the software.  For example:

> Required Notice: Copyright {github_user} (https://github.com/{github_user})

## Changes and New Works License

The licensor grants you an additional copyright license to
make changes and new works based on the software for any
permitted purpose.

## Patent License

The licensor grants you a patent license for the software that
covers patent claims the licensor can license, or becomes able
to license, that you would infringe by using the software.

## Noncommercial Purposes

Any noncommercial purpose is a permitted purpose.

## Personal Uses

Personal use for research, experiment, and testing for
the benefit of public knowledge, personal study, private
entertainment, hobby projects, amateur pursuits, or religious
observance, without any anticipated commercial application,
is use for a permitted purpose.

## Noncommercial Organizations

Use by any charitable organization, educational institution,
public research organization, public safety or health
organization, environmental protection organization,
or government institution is use for a permitted purpose
regardless of the source of funding or obligations resulting
from the funding.

## Fair Use

You may have "fair use" rights for the software under the
law. These terms do not limit them.

## No Other Rights

These terms do not allow you to sublicense or transfer any of
your licenses to anyone else, or prevent the licensor from
granting licenses to anyone else.  These terms do not imply
any other licenses.

## Patent Defense

If you make any written claim that the software infringes or
contributes to infringement of any patent, your patent license
for the software granted under these terms ends immediately. If
your company makes such a claim, your patent license ends
immediately for work on behalf of your company.

## Violations

The first time you are notified in writing that you have
violated any of these terms, or done anything with the software
not covered by your licenses, your licenses can nonetheless
continue if you come into full compliance with these terms,
and take practical steps to correct past violations, within
32 days of receiving notice.  Otherwise, all your licenses
end immediately.

## No Liability

***As far as the law allows, the software comes as is, without
any warranty or condition, and the licensor will not be liable
to you for any damages arising out of these terms or the use
or nature of the software, under any kind of legal claim.***

## Definitions

The **licensor** is the individual or entity offering these
terms, and the **software** is the software the licensor makes
available under these terms.

**You** refers to the individual or entity agreeing to these
terms.

**Your company** is any legal entity, sole proprietorship,
or other kind of organization that you work for, plus all
organizations that have control over, are under the control of,
or are under common control with that organization.  **Control**
means ownership of substantially all the assets of an entity,
or the power to direct its management and policies by vote,
contract, or otherwise.  Control can be direct or indirect.

**Your licenses** are all the licenses granted to you for the
software under these terms.

**Use** means anything you do with the software requiring one
of your licenses.

---

Required Notice: Copyright (c) {year} {github_user} (https://github.com/{github_user})
"""
    license_path = project_path / "LICENSE"
    license_path.write_text(content, encoding='utf-8')


def create_mit_license(project_path: Path, github_user: str) -> None:
    """Create MIT LICENSE file.

    Issue #755: Alternative license for open-source projects.
    """
    year = datetime.now(tz=UTC).year
    content = f"""MIT License

Copyright (c) {year} {github_user}

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""
    license_path = project_path / "LICENSE"
    license_path.write_text(content, encoding='utf-8')


# The canonical .gitignore every scaffolded repo receives. Module-level rather
# than inline in create_gitignore() so tools/audit_gitignore_drift.py can diff an
# existing repo against it without scaffolding anything (#1618). One definition,
# two consumers -- a second copy would drift from this one the first time either
# changed, which is the defect that audit exists to find.
GITIGNORE_TEMPLATE = """# Claude Code local settings (machine-specific)
.claude/settings.local.json

# Claude Code temporary files
tmpclaude-*

# Python
__pycache__/
*.pyc
*.pyo
*.egg-info/
dist/
build/
.eggs/
*.egg
.venv/
venv/
ENV/

# Node.js
node_modules/
npm-debug.log
yarn-error.log

# IDE
.idea/
.vscode/
*.swp
*.swo

# OS
.DS_Store
Thumbs.db

# Environment & Secrets
.env
.env.*
.dev.vars
*.pem
*.key
credentials.json
secrets.json

# Logs
*.log
logs/

# Coverage
.coverage
htmlcov/
coverage.xml

# Test artifacts
.pytest_cache/
.tox/

# Build artifacts
*.generated.json

# Scratch / working data directory (#5155). Repeated here rather than relying
# solely on a machine-local global gitignore so a clone onto any host ignores
# repo-local working data (including data/unleashed/ and data/scratch-*/).
# Does NOT match data-g/ or data-dl/ because of the trailing slash.
/data/

# Unleashed session transcripts (auto-generated, untracked)
data/unleashed/

# Downloaded material (#2485). Papers, drafts, exports, recordings -- bulk that
# is usually binary and usually re-fetchable, so git is the wrong store and the
# cost is permanent. Ignored in THIS file rather than left to the machine's
# global gitignore, so the rule survives a clone onto any other machine.
#
# `data-dl/*` plus the negation, NOT a bare `data-dl/`: git cannot re-include a
# file underneath an ignored directory, so the bare form would swallow the README
# that explains the convention. Each un-ignored subdirectory also carries its
# own `<subdir>/*` rule before `!<subdir>/.gitkeep`, because un-ignoring a
# directory without re-ignoring its contents lets files inside it be committed.
data-dl/*
!data-dl/README.md
!data-dl/audio/
data-dl/audio/*
!data-dl/audio/.gitkeep
!data-dl/transcripts/
data-dl/transcripts/*
!data-dl/transcripts/.gitkeep
!data-dl/reference/
data-dl/reference/*
!data-dl/reference/.gitkeep

# NOT ignored, deliberately: data-g/ is source-of-truth the runtime depends on
# and is meant to be committed. Do not "tidy" this into a `data-*/` glob -- that
# would match data-g/ and silently stop tracking the one directory that wants it.

# Agent-parked files (mv $file $file.bak / $file.parked-{timestamp})
# CLAUDE.md "Destroying uncommitted state" principle: the agent uses
# mv-to-bak instead of rm to preserve recoverability. Ignored here so
# the parked artifacts don't pollute git status across the fleet.
*.bak
*.parked-*

# Office owner / lock files (#1912). Word, Excel and PowerPoint create a `~$`
# companion for EVERY open document and orphan it whenever the app or machine
# dies rather than closing cleanly. An orphan looks like ordinary content to
# `git add <dir>`, which is how IEEE-IC25-004 committed three of them, and once
# tracked they churn on every open and close. Also covered on this machine by
# the fleet-wide global gitignore; repeated here so a repo scaffolded on a
# machine without that file is still protected.
~$*
.~lock.*#
"""


def create_gitignore(project_path: Path) -> None:
    """
    Create the .gitignore file.

    Args:
        project_path: Path to the project root
    """
    gitignore_path = project_path / ".gitignore"
    gitignore_path.write_text(GITIGNORE_TEMPLATE, encoding='utf-8')


DATA_SPLIT_TABLE = """\
| Path      | Tracked? | Use for |
|-----------|----------|---------|
| `data/`   | No       | Ephemeral session artifacts: transcripts, run logs, pickup state |
| `data-dl/`| No       | Downloaded and fetched material: papers, drafts, exports, recordings |
| `data-g/` | **Yes**  | Source-of-truth the runtime depends on: rosters, corpora, configs |
"""


def create_data_g_readme(project_path: Path) -> None:
    """Create data-g/ and data-dl/ with READMEs documenting the three-way split.

    Three data directories, because two were not enough and the gap was filled
    by guessing (#1563 established data-g/; #2485 added data-dl/).

    - `data/`     ephemeral session artifacts. Never committed.
    - `data-dl/`  downloaded material. Never committed.
    - `data-g/`   source-of-truth the runtime depends on. Committed.

    WHY data-dl/ EXISTS
    -------------------
    Until #2485 there was nowhere for downloaded material to go, so it went into
    `data-g/` -- the tracked one. That is backwards: a paper, an export or a
    meeting recording is bulk that should never be committed, and it was landing
    in the directory whose entire purpose is durability.

    The cause was the name. `-g` is one letter, and the only place it was
    explained was a README *inside the directory it explains*, which nobody
    reads before deciding where to put a download. The convention was documented
    and still failed, for months, for the person who commissioned it. So both
    READMEs now carry the full three-way table rather than each describing only
    itself.

    WHY data-dl/ IS IGNORED IN THE REPO'S OWN .gitignore
    ----------------------------------------------------
    Not left to the machine's global gitignore. A global ignore protects only
    the machine it is configured on; clone anywhere else and the rule is gone.
    The repo carries its own rule so it protects itself on any clone.

    Removes the schema-created .gitkeep from both -- each README makes its
    directory non-empty on its own.

    Note the ignore pattern this pairs with is `data-dl/*` plus a negation for
    the README, NOT a bare `data-dl/`. Git cannot re-include a file underneath an
    ignored *directory*, so `data-dl/` alone would ignore the README too and the
    explanation would never reach the repo.
    """
    data_g = project_path / "data-g"
    data_g.mkdir(parents=True, exist_ok=True)
    gitkeep = data_g / ".gitkeep"
    if gitkeep.exists():
        gitkeep.unlink()
    readme = f'''\
# data-g/ -- git-tracked data

Source-of-truth data files that must persist in GitHub live here.

This repo has three data directories. Only this one is committed.

{DATA_SPLIT_TABLE}
The `-g` is for **git-tracked**. That is the whole distinction, and it is the
one that gets missed: if you are putting a file here because you downloaded it,
it belongs in `data-dl/` instead.

Rule of thumb: if losing the file on a machine wipe would hurt **and** it is
something this project produces or depends on rather than something you fetched,
it goes in `data-g/`. (Convention established in AssemblyZero #1563; the
three-way split in #2485.)
'''
    (data_g / "README.md").write_text(readme, encoding="utf-8", newline="")

    data_dl = project_path / "data-dl"
    data_dl.mkdir(parents=True, exist_ok=True)
    dl_gitkeep = data_dl / ".gitkeep"
    if dl_gitkeep.exists():
        dl_gitkeep.unlink()
    dl_readme = f'''\
# data-dl/ -- downloaded material, never committed

Anything fetched from somewhere else lives here: papers, report drafts,
spreadsheets, exports, images, meeting recordings.

**This directory is gitignored.** Nothing in it is committed except this README and the empty substructure `.gitkeep` files.

Please organize your downloads into the appropriate subfolders:
- `audio/` (for .m4a, .mp3, etc.)
- `transcripts/` (for raw Whisper outputs)
- `reference/` (for heavy PDFs, spreadsheets, and reference materials)
That is deliberate -- downloaded material is usually bulk, usually binary, and
usually reproducible by downloading it again. Git is a poor store for it and the
cost is permanent, because every clone pays for it forever.

{DATA_SPLIT_TABLE}
If something you downloaded genuinely needs to be durable -- it cannot be fetched
again, or the project depends on it as canonical input -- move it to `data-g/`
deliberately, rather than committing it from here. That move should be a decision
someone made, not a side effect of where a file happened to land.

(Convention established in AssemblyZero #2485, after `data-g/` spent months
absorbing downloads because this directory did not exist.)
'''
    (data_dl / "README.md").write_text(dl_readme, encoding="utf-8", newline="")


def create_file_inventory(
    project_path: Path, name: str, license_id: str = "polyform"
) -> None:
    """
    Create the docs/00003-file-inventory.md file.

    Per 0009 standard, this file is REQUIRED for all projects.

    Args:
        project_path: Path to the project root
        name: Project name
        license_id: License choice ("polyform" or "mit")
    """
    license_label = _LICENSE_DISPLAY.get(license_id, "PolyForm Noncommercial 1.0.0")
    today = datetime.now(tz=UTC).strftime('%Y-%m-%d')
    content = f"""# 00003 - {name} File Inventory

**Status:** Active
**Created:** {today}
**Last Updated:** {today}

---

## Purpose

This document provides a complete inventory of files in the {name} project, organized by directory. It serves as a quick reference for agents and developers to understand the project structure.

---

## Directory Structure

```
{name}/
├── .claude/                    # Claude Code configuration
├── data/                       # Ephemeral data (not committed)
├── data-dl/                    # Downloaded material (not committed; see data-dl/README.md)
├── data-g/                     # Git-tracked source-of-truth data (see data-g/README.md)
├── docs/                       # All documentation
│   ├── adrs/                   # Architecture Decision Records
│   ├── standards/              # Project-specific standards
│   ├── templates/              # Document templates
│   ├── lld/                    # Low-Level Designs
│   │   ├── active/             # In-progress LLDs
│   │   └── done/               # Completed LLDs
│   ├── reports/                # Implementation & test reports
│   │   ├── active/             # In-progress reports
│   │   └── done/               # Completed reports
│   ├── runbooks/               # Operational procedures
│   ├── session-logs/           # Agent session context
│   ├── audit-results/          # Historical audit outputs
│   ├── media/                  # Artwork, videos, tutorials
│   ├── legal/                  # ToS, privacy policy, regulatory
│   └── design/                 # UI mockups, style guides
├── src/                        # Application source code
├── tests/                      # Test suites
│   ├── unit/                   # Fast, isolated tests
│   ├── integration/            # Multiple components together
│   ├── e2e/                    # End-to-end tests
│   ├── smoke/                  # Quick sanity/environment tests
│   ├── contract/               # API contract tests
│   ├── visual/                 # Visual regression tests
│   ├── benchmark/              # Performance tests
│   ├── security/               # Security tests
│   ├── accessibility/          # Accessibility tests
│   ├── compliance/             # Compliance tests
│   ├── fixtures/               # Test data
│   └── harness/                # Test utilities
├── tools/                      # Development utilities
├── CLAUDE.md                   # Claude agent instructions
├── README.md                   # Project overview
├── LICENSE                     # {license_label}
├── .gitignore                  # Git ignore rules
└── .unleashed.json             # Unleashed wrapper config
```

---

## Key Files

| File | Purpose |
|------|---------|
| `CLAUDE.md` | Instructions for Claude agents working on this project |
| `README.md` | Project overview and quick start guide |
| `.claude/project.json` | Project variables for AssemblyZero template generation |

---

## Documentation Numbering

This project uses the AssemblyZero numbering scheme:

| Range | Category | Location |
|-------|----------|----------|
| `0xxxx` | Foundational (ADRs, standards) | `docs/adrs/`, `docs/standards/` |
| `1xxxx` | Issue-specific (LLDs, reports) | `docs/lld/`, `docs/reports/` |
| `3xxxx` | Runbooks | `docs/runbooks/` |
| `4xxxx` | Media | `docs/media/` |

---

## Maintenance

This inventory should be updated when:
- New directories are added
- Significant new files are created
- Project structure changes

Use `/audit` to verify structure compliance with AssemblyZero standards.
"""
    inventory_path = project_path / "docs" / "00003-file-inventory.md"
    inventory_path.write_text(content, encoding='utf-8')


def create_unleashed_json(project_path: Path) -> None:
    """Create .unleashed.json with standard wrapper configuration.

    No "claude" block is emitted (#1727 model, #1732 effort): the Claude
    wrapper retired --model and --effort injection entirely, so session
    shaping belongs to Claude Code's native settings hierarchy — the
    operator's /model and effortLevel user defaults, or a committed
    .claude/settings.json for a deliberate per-repo pin. Any claude.*
    scaffold value would be inert config that misleads readers. The wrapper
    reads config.get('claude', {}), so absence is handled; fleet
    permission-mode tooling creates the block on demand when it sets
    permissionMode. (History: the old scaffold hardcoded
    "claude-opus-4-7[1M]", which forced every new repo onto Opus 4.7 once
    4.8 shipped; the interim scaffold wrote the bare "opus" alias plus
    effort=max, both retired since.)

    `assemblyZero` defaults to True (#1059): repos created by this tool
    are by definition AssemblyZero-managed, so /onboard should load
    AssemblyZero's CLAUDE.md when a session starts here.

    `pickupThresholdMinutes` is intentionally NOT emitted (#1060): the
    /onboard skill is event-ordered now and explicitly ignores this
    field, so writing it just confuses future readers tuning the value.

    Args:
        project_path: Path to the project root.
    """
    content = json.dumps({
        "profile": "default",
        "assemblyZero": True,
        "onboard": {
            "auto": True,
            "guide": None,
            "plan": None
        }
    }, indent=2) + "\n"
    unleashed_path = project_path / ".unleashed.json"
    unleashed_path.write_text(content, encoding='utf-8')


_PYTEST_INI_BLOCK = """
[tool.pytest.ini_options]
testpaths = ["tests"]
python_files = ["test_*.py"]
python_classes = ["Test*"]
python_functions = ["test_*"]
addopts = "-ra --strict-markers"
"""

_CONFTEST_BODY = '''"""Project test bootstrap.

Adds `src/` to `sys.path` so test files can import the project's
package without a full Poetry package install. Mirrors the pattern
used across the AssemblyZero fleet.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
'''

# License IDs accepted by `poetry init --license`. Matches the values
# of the existing --license CLI flag.
_POETRY_LICENSE_MAP = {
    "polyform": "PolyForm-Noncommercial-1.0.0",
    "mit": "MIT",
}

# PyPI publishing extension (#1074, #5151). Appended to pyproject.toml when
# --pypi is passed AND github_user is known. Wires:
#   - [tool.poetry] packages directive (src-layout — matches conftest's sys.path)
#   - PEP 621 [project.scripts] entry point so `pip install <pkg> && <pkg>` runs
#   - PEP 621 [project.urls] for the PyPI page (zero Poetry 2.x deprecation warnings)
# Placeholders {module} and {github_user_repo} are .format()ed in.
_PYPROJECT_PYPI_BLOCK = """
[project.scripts]
{module} = "{module}.__main__:main"

[project.urls]
Homepage = "https://github.com/{github_user_repo}"
Source = "https://github.com/{github_user_repo}"
Issues = "https://github.com/{github_user_repo}/issues"
"""

# Package files for the entry-point target. Created at src/<module>/.
_PACKAGE_INIT_BODY = '''"""{module} package."""
'''

_PACKAGE_MAIN_BODY = '''"""Entry point for `python -m {module}` and the {module} CLI script."""
from __future__ import annotations


def main() -> int:
    """Run {module} as a CLI. Returns process exit code."""
    print("{module}: replace this with the real entry point.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


def _split_line_ending(line: str) -> tuple[str, str]:
    """Split a line into (body, eol) preserving CRLF, LF, or empty ending."""
    if line.endswith("\r\n"):
        return line[:-2], "\r\n"
    if line.endswith("\n"):
        return line[:-1], "\n"
    return line, ""


def _parse_quoted_literal(raw: str) -> str | None:
    """Return the unquoted value of a single- or double-quoted TOML string, or None."""
    if len(raw) < 2 or raw[0] not in ('"', "'") or raw[-1] != raw[0]:
        return None
    quote = raw[0]
    inner = raw[1:-1]
    if quote in inner:
        return None
    return inner


def _parse_license_table_value(stripped: str) -> str | None:
    """Parse `license = { text = "<id>" }` without regex; return <id> or None."""
    if not stripped.startswith("license"):
        return None
    rest = stripped[len("license"):]
    if rest and rest[0] not in (" ", "\t", "="):
        return None
    rest = rest.lstrip(" \t")
    if not rest.startswith("="):
        return None
    rest = rest[1:].lstrip(" \t")
    if not (rest.startswith("{") and rest.endswith("}")):
        return None
    inner = rest[1:-1].strip(" \t")
    if not inner.startswith("text"):
        return None
    after_text = inner[len("text"):]
    if after_text and after_text[0] not in (" ", "\t", "="):
        return None
    after_text = after_text.lstrip(" \t")
    if not after_text.startswith("="):
        return None
    return _parse_quoted_literal(after_text[1:].strip(" \t"))


def _parse_license_string_value(stripped: str) -> str | None:
    """Parse `license = "<id>"` without regex; return <id> or None."""
    if not stripped.startswith("license"):
        return None
    rest = stripped[len("license"):]
    if rest and rest[0] not in (" ", "\t", "="):
        return None
    rest = rest.lstrip(" \t")
    if not rest.startswith("="):
        return None
    return _parse_quoted_literal(rest[1:].strip(" \t"))


def _is_license_files_line(stripped: str) -> bool:
    """Return True when a stripped TOML line assigns `license-files`."""
    if not stripped.startswith("license-files"):
        return False
    rest = stripped[len("license-files"):]
    if rest and rest[0] not in (" ", "\t", "="):
        return False
    return rest.lstrip(" \t").startswith("=")


def _normalize_requires_python(pyproject_text: str) -> str:
    """Rewrite a Poetry-style caret requires-python to valid PEP 440 (#1573, #5151).

    `poetry init` writes `requires-python = "^X.Y"` into the PEP 621 [project]
    table -- `^` plus whatever floor it was handed, `FLEET_PYTHON_FLOOR` here
    (#2274). The caret is valid Poetry dependency syntax but INVALID PEP 440 for
    this field, so ruff and other strict PEP 621 consumers refuse to parse
    pyproject.toml at all. `^X.Y` means `>=X.Y,<(X+1).0`, so rewrite to that
    faithful, valid form. An already-valid specifier is returned unchanged.
    """
    out: list[str] = []
    for line in pyproject_text.splitlines(keepends=True):
        body, eol = _split_line_ending(line)
        key = "requires-python"
        idx = body.find(key)
        if idx != -1:
            after_key = body[idx + len(key):]
            ws1_len = len(after_key) - len(after_key.lstrip(" \t"))
            after_ws1 = after_key[ws1_len:]
            if after_ws1.startswith("="):
                after_eq = after_ws1[1:]
                ws2_len = len(after_eq) - len(after_eq.lstrip(" \t"))
                after_ws2 = after_eq[ws2_len:]
                if after_ws2.startswith('"'):
                    close_q = after_ws2.find('"', 1)
                    if close_q != -1:
                        spec = after_ws2[1:close_q]
                        if spec.startswith("^"):
                            parts = spec[1:].split(".")
                            if (
                                len(parts) in (2, 3)
                                and all(p.isascii() and p.isdigit() for p in parts)
                            ):
                                major = int(parts[0])
                                minor = parts[1]
                                prefix = body[: idx + len(key) + ws1_len + 1 + ws2_len + 1]
                                suffix = after_ws2[close_q:]
                                body = f"{prefix}>={major}.{minor},<{major + 1}.0{suffix}"
        out.append(body + eol)
    return "".join(out)


def _normalize_license(pyproject_text: str) -> str:
    """Rewrite Poetry's deprecated [project.license] table to SPDX string + license-files (#4818, #5151).

    Older Poetry 2.x writes `license = {text = "<id>"}` into [project], which
    Poetry 2.5+ warns is deprecated. Rewrites the table form to `license = "<id>"`
    and ensures `license-files = ["LICENSE"]` sits beneath it. Idempotent.
    """
    rewritten: list[str] = []
    for line in pyproject_text.splitlines(keepends=True):
        body, eol = _split_line_ending(line)
        indent_len = len(body) - len(body.lstrip(" \t"))
        indent = body[:indent_len]
        stripped = body[indent_len:].rstrip(" \t")
        table_val = _parse_license_table_value(stripped)
        if table_val is not None:
            rewritten.append(f'{indent}license = "{table_val}"{eol}')
        else:
            rewritten.append(line)

    has_license_files = any(
        _is_license_files_line(_split_line_ending(line)[0].strip(" \t"))
        for line in rewritten
    )
    if has_license_files:
        return "".join(rewritten)

    inserted = False
    final_lines: list[str] = []
    for line in rewritten:
        if not inserted:
            body, eol = _split_line_ending(line)
            indent_len = len(body) - len(body.lstrip(" \t"))
            indent = body[:indent_len]
            stripped = body[indent_len:].rstrip(" \t")
            str_val = _parse_license_string_value(stripped)
            if str_val is not None:
                final_lines.append(
                    f'{indent}license = "{str_val}"\n'
                    f'{indent}license-files = ["LICENSE"]{eol}'
                )
                inserted = True
                continue
        final_lines.append(line)
    return "".join(final_lines)


def _inject_poetry_packages(pyproject_text: str, module_name: str) -> str | None:
    """Place `packages = [{include = "<module>", from = "src"}]` under [tool.poetry] (#5151).

    Poetry 2.x `poetry init` emits a PEP 621 `[project]` table with no
    `[tool.poetry]` table. Injecting `packages` into `[project]` produces
    invalid PEP 621 metadata; placing it under `[tool.poetry]` works on both
    Poetry 1.x and Poetry 2.x.

    Returns None when neither `[tool.poetry]` nor `[project]` is present so the
    caller fails loud on a malformed pyproject.toml.
    """
    packages_line = f'packages = [{{include = "{module_name}", from = "src"}}]'
    if packages_line in pyproject_text:
        return pyproject_text

    lines = pyproject_text.splitlines(keepends=True)
    tool_poetry_idx = next(
        (i for i, line in enumerate(lines) if line.strip() == "[tool.poetry]"),
        None,
    )
    if tool_poetry_idx is not None:
        header_body, header_eol = _split_line_ending(lines[tool_poetry_idx])
        sep = header_eol or "\n"
        lines[tool_poetry_idx] = header_body + sep
        lines.insert(tool_poetry_idx + 1, packages_line + sep)
        return "".join(lines)

    has_project = any(line.strip() == "[project]" for line in lines)
    if not has_project:
        return None

    return pyproject_text.rstrip() + f"\n\n[tool.poetry]\n{packages_line}\n"


def _ensure_package_mode_false(pyproject_text: str) -> str | None:
    """Set `package-mode = false` under `[tool.poetry]` for non-PyPI projects (#5155).

    Poetry 2.x `poetry init` emits a PEP 621 `[project]` table with no
    `package-mode` override, which defaults to `package-mode = true`. Without a
    matching `src/<pkg>/` package directory (skipped when `enable_pypi=False`),
    `poetry install` fails immediately with "No file/folder found for package".

    Idempotent: preserves any explicit `package-mode` line already inside
    `[tool.poetry]`. Returns None when neither `[tool.poetry]` nor `[project]`
    exists so the caller fails loud on a malformed pyproject.toml.
    """
    lines = pyproject_text.splitlines(keepends=True)
    tool_poetry_idx = next(
        (i for i, line in enumerate(lines) if line.strip() == "[tool.poetry]"),
        None,
    )
    if tool_poetry_idx is not None:
        for line in lines[tool_poetry_idx + 1:]:
            stripped = line.strip()
            if stripped.startswith("["):
                break
            if not stripped or stripped.startswith("#"):
                continue
            if "=" in stripped and stripped.split("=", 1)[0].strip() == "package-mode":
                return pyproject_text
        header_body, header_eol = _split_line_ending(lines[tool_poetry_idx])
        sep = header_eol or "\n"
        lines[tool_poetry_idx] = header_body + sep
        lines.insert(tool_poetry_idx + 1, "package-mode = false" + sep)
        return "".join(lines)

    has_project = any(line.strip() == "[project]" for line in lines)
    if not has_project:
        return None

    return pyproject_text.rstrip() + "\n\n[tool.poetry]\npackage-mode = false\n"


def create_python_project(
    project_path: Path,
    name: str,
    license_id: str,
    enable_pypi: bool = True,
    github_user: str = "owner",
) -> bool:
    """Bootstrap a Python project: pyproject.toml, dev deps, pytest config,
    tests/conftest.py, and optional PyPI publishing scaffold.

    Required for repos that will host the AssemblyZero implementation
    workflow (TDD-driven, runs pytest). Without this bootstrap, fresh
    repos fail in the workflow's red phase with "pytest: command not
    found". (#1058)

    Steps:
      1. `poetry init --no-interaction` produces pyproject.toml.
      2. `poetry add --group dev pytest pytest-cov` adds dev deps and
         creates poetry.lock as a side effect.
      3. Append `[tool.pytest.ini_options]` to pyproject.toml for
         deterministic test discovery across the canonical 12 test
         subdirs.
      4. Write `tests/conftest.py` so `from <package> import ...` works
         in test files without a full Poetry install.
      5. (#1074) If enable_pypi: create src/<module>/__init__.py and
         src/<module>/__main__.py with a no-op main() entry point.
      6. (#1074) If enable_pypi: inject `packages = [...]` into
         [tool.poetry] (src-layout) and append [tool.poetry.scripts]
         + [tool.poetry.urls] blocks. Steps 5–6 wire the entry point
         so `pip install <pkg> && <pkg>` runs the app, and populate
         the PyPI page URLs from {github_user}/{repo}. Skipped under
         --no-pypi.

    Best-effort: each step is wrapped in try/except. Failure prints a
    warning but does not abort the overall repo creation. The user can
    re-run `poetry init` / `poetry add` manually if needed.

    Args:
        project_path: Path to the project root.
        name: Project name (used as the Poetry package name).
        license_id: Either "polyform" or "mit"; mapped to a Poetry
                    --license value.
        enable_pypi: When True (default), install the PyPI publishing
                     scaffold (steps 5–6). When False, only steps 1–4
                     run (pure-internal package, no publish target).
        github_user: GitHub username, used to populate [tool.poetry.urls]
                     in step 6. Ignored when enable_pypi is False or
                     when github_user is the placeholder "owner"
                     (which means --no-github mode — caller must hand-
                     edit URLs later).

    Returns:
        True iff all enabled steps succeeded.
    """
    poetry_license = _POETRY_LICENSE_MAP.get(license_id, "MIT")
    package_name = name.lower().replace("_", "-")
    module_name = name.lower().replace("-", "_")

    def _bootstrap_fail(step: str, cause: str, *, stdout_msg: str | None = None) -> bool:
        if stdout_msg:
            print(stdout_msg)
        print(f"  ERROR: Python bootstrap ({step}): {cause}", file=sys.stderr)
        alert_operator(
            what=f"bootstrap Python project {name} ({step})",
            where="tools/new_repo.py, create_python_project",
            cause=cause,
            consequence="Python bootstrap aborted; repository setup will fail",
            repo=name,
        )
        return False

    # Step 1: poetry init
    init_cmd = [
        "poetry", "init",
        "--no-interaction",
        "--name", package_name,
        "--description", "",
        # #2274: the ruled fleet floor, not a literal. `_normalize_requires_python`
        # below rewrites the caret to valid PEP 440.
        "--python", f"^{FLEET_PYTHON_FLOOR}",
        "--license", poetry_license,
    ]
    try:
        r = run_command(init_cmd, cwd=project_path, check=False)
        if r.returncode != 0:
            detail = (r.stderr or r.stdout or f"exit {r.returncode}").strip()
            return _bootstrap_fail("poetry init", detail)
    except (subprocess.TimeoutExpired, OSError) as e:
        return _bootstrap_fail("poetry init", f"{type(e).__name__}: {e}")

    # Step 1b: normalize requires-python and license before poetry add so the
    # lock file matches the normalized pyproject.toml and poetry prints no
    # deprecation warning (#1573, #4818). For non-PyPI projects (#5155), also
    # set package-mode = false before poetry add / poetry install so Poetry 2.x
    # does not require a src/<pkg>/ package directory.
    pyproject = project_path / "pyproject.toml"
    if pyproject.exists():
        try:
            current = pyproject.read_text(encoding="utf-8")
            fixed = _normalize_license(_normalize_requires_python(current))
            if not enable_pypi:
                ensured = _ensure_package_mode_false(fixed)
                if ensured is None:
                    return _bootstrap_fail(
                        "set package-mode = false",
                        "pyproject.toml has neither [project] nor [tool.poetry] section for package-mode",
                    )
                fixed = ensured
            if fixed != current:
                pyproject.write_text(fixed, encoding="utf-8")
        except OSError as e:
            return _bootstrap_fail("normalize pyproject.toml", str(e))

    # Step 2: poetry add dev deps (also generates poetry.lock).
    # Uses POETRY_ADD_TIMEOUT_SECONDS (not run_command's 60s default) so a cold
    # cache or slow resolver finishes (#4810).
    add_cmd = ["poetry", "add", "--group", "dev", "pytest", "pytest-cov"]
    try:
        r = run_command(
            add_cmd, cwd=project_path, check=False, timeout=POETRY_ADD_TIMEOUT_SECONDS,
        )
        if r.returncode != 0:
            detail = (r.stderr or r.stdout or f"exit {r.returncode}").strip()
            return _bootstrap_fail("poetry add dev deps", detail)
    except subprocess.TimeoutExpired:
        timeout_msg = (
            f"  ERROR: poetry add timed out after {POETRY_ADD_TIMEOUT_SECONDS}s "
            f"(limit: {POETRY_ADD_TIMEOUT_SECONDS}s); scaffold preserved — run "
            f"`poetry --directory '{project_path.resolve()}' add --group dev pytest pytest-cov` manually"
        )
        return _bootstrap_fail(
            "poetry add dev deps",
            f"timed out after {POETRY_ADD_TIMEOUT_SECONDS}s",
            stdout_msg=timeout_msg,
        )
    except OSError as e:
        return _bootstrap_fail("poetry add dev deps", f"{type(e).__name__}: {e}")

    # Step 3: append pytest config
    if pyproject.exists():
        try:
            current = pyproject.read_text(encoding="utf-8")
            if "[tool.pytest.ini_options]" not in current:
                pyproject.write_text(
                    current.rstrip() + "\n" + _PYTEST_INI_BLOCK,
                    encoding="utf-8",
                )
        except OSError as e:
            return _bootstrap_fail("append pytest config", str(e))

    # Step 3b: normalize requires-python to valid PEP 440 (#1573) and rewrite
    # deprecated [project.license] table to SPDX string + license-files (#4818).
    if pyproject.exists():
        try:
            current = pyproject.read_text(encoding="utf-8")
            fixed = _normalize_license(_normalize_requires_python(current))
            if fixed != current:
                pyproject.write_text(fixed, encoding="utf-8")
                print("  Normalized requires-python and license in pyproject.toml")
        except OSError as e:
            return _bootstrap_fail("normalize pyproject.toml", str(e))

    # Step 4: tests/conftest.py
    conftest = project_path / "tests" / "conftest.py"
    try:
        conftest.parent.mkdir(parents=True, exist_ok=True)
        if not conftest.exists():
            conftest.write_text(_CONFTEST_BODY, encoding="utf-8")
    except OSError as e:
        return _bootstrap_fail("write tests/conftest.py", str(e))

    # Steps 5–6 are the PyPI publishing scaffold (#1074). They are
    # opt-out: --no-pypi skips them entirely. Without them, repos
    # created here have no entry point and no PyPI URLs — fine for
    # internal-only packages, broken for "pip install <pkg> && <pkg>"
    # workflows like the boostgauge speed-run.
    if enable_pypi:
        # Step 5: src/<module>/__init__.py + __main__.py
        package_dir = project_path / "src" / module_name
        try:
            package_dir.mkdir(parents=True, exist_ok=True)
            init_file = package_dir / "__init__.py"
            if not init_file.exists():
                init_file.write_text(
                    _PACKAGE_INIT_BODY.format(module=module_name),
                    encoding="utf-8",
                )
            main_file = package_dir / "__main__.py"
            if not main_file.exists():
                main_file.write_text(
                    _PACKAGE_MAIN_BODY.format(module=module_name),
                    encoding="utf-8",
                )
        except OSError as e:
            return _bootstrap_fail(f"write src/{module_name}/ skeleton", str(e))

        # Step 6: inject packages directive + append PyPI blocks. Three
        # mutations to the freshly-poetry-init'd pyproject.toml:
        #   (a) inject `packages = [{include = "<module>", from = "src"}]`
        #       into [tool.poetry] so `poetry build` finds the src-layout
        #       package.
        #   (b) append [tool.poetry.scripts] mapping <module> -> main().
        #   (c) append [tool.poetry.urls] populated from {github_user}/{repo}.
        # When github_user == "owner" (--no-github mode), the URLs use the
        # placeholder; the caller must hand-edit them before the first
        # tag push, but the structural scaffold is in place either way.
        try:
            current = pyproject.read_text(encoding="utf-8")

            # (a) Place `packages = [{include = "<module>", from = "src"}]`
            # under [tool.poetry] (creating that section on Poetry 2.x PEP 621
            # output rather than injecting an invalid key into [project], #5151).
            injected = _inject_poetry_packages(current, module_name)
            if injected is None:
                return _bootstrap_fail(
                    "inject packages directive",
                    "pyproject.toml has neither [project] nor [tool.poetry] section for packages directive",
                )
            current = injected

            # (b) + (c) Append PEP 621 scripts + urls blocks with case-preserved
            # repository name (#5151).
            github_user_repo = f"{github_user}/{name}"
            block = _PYPROJECT_PYPI_BLOCK.format(
                module=module_name,
                github_user_repo=github_user_repo,
            )
            if "[project.scripts]" not in current and "[tool.poetry.scripts]" not in current:
                current = current.rstrip() + "\n" + block

            pyproject.write_text(current, encoding="utf-8")
        except OSError as e:
            return _bootstrap_fail("write PyPI pyproject.toml additions", str(e))
    elif pyproject.exists():
        # Non-PyPI project (#5155): ensure package-mode = false survived poetry add
        # before regenerating poetry.lock.
        try:
            current = pyproject.read_text(encoding="utf-8")
            ensured = _ensure_package_mode_false(current)
            if ensured is None:
                return _bootstrap_fail(
                    "set package-mode = false",
                    "pyproject.toml has neither [project] nor [tool.poetry] section for package-mode",
                )
            if ensured != current:
                pyproject.write_text(ensured, encoding="utf-8")
        except OSError as e:
            return _bootstrap_fail("set package-mode = false", str(e))

    # Step 7: regenerate poetry.lock after the last pyproject.toml mutation
    # (#4518) so `poetry check --lock` exits 0 on the repo's initial commit,
    # both with and without the PyPI scaffold.
    lock_cmd = ["poetry", "lock"]
    try:
        r = run_command(
            lock_cmd, cwd=project_path, check=False, timeout=POETRY_ADD_TIMEOUT_SECONDS,
        )
        if r.returncode != 0:
            detail = (r.stderr or r.stdout or f"exit {r.returncode}").strip()
            return _bootstrap_fail("poetry lock", detail)
    except subprocess.TimeoutExpired:
        return _bootstrap_fail(
            "poetry lock",
            f"timed out after {POETRY_ADD_TIMEOUT_SECONDS}s",
        )
    except OSError as e:
        return _bootstrap_fail("poetry lock", f"{type(e).__name__}: {e}")

    return True


def create_github_workflows(project_path: Path, enable_pypi: bool = True) -> None:
    """Create the GitHub Actions workflow files a new repository carries.

    One workflow at most:
    - release.yml (#1074): tag-triggered, OIDC-auth to PyPI, runs poetry
      build + poetry publish. Written only when enable_pypi is True.

    No Auto Review caller (`auto-reviewer.yml`) is written (#4719). The
    reusable workflow it called is retired (#3663: every job `if: false`),
    and the pr-sentinel Worker approves as Cerberus once `issue-reference`
    passes, so the caller only ever ran a skipped job.
    tests/unit/test_new_repo_no_auto_review_caller.py holds this.

    pr-sentinel check is posted by the Cloudflare Worker (pr-sentinel-mm
    GitHub App, installed in "All repositories" mode fleet-wide). The
    Worker covers the issue-reference check on every new repo
    automatically — no per-repo Actions workflow needed. Branch protection
    gates on context "pr-sentinel / issue-reference" (the Worker's check
    name), set by configure_branch_protection().

    No workflow that runs tests or a linter, by the operator's order of
    2026-11-11 (#4712): "shut it off fleet-wide. i simply do NOT understand
    why i ever did it. and even AZ. why take the extra time and tokens." A
    repository's tests run on his machine before a branch lands; a GitHub
    job repeating them takes runner time and holds every merge.
    tests/unit/test_new_repo_no_test_workflow.py holds this.

    Args:
        project_path: Path to the project root.
        enable_pypi: When True (default), deploy release.yml. When False,
                     no workflow file is written and .github/workflows/ is
                     not created. Mirrors the --no-pypi flag wired through
                     main().
    """
    workflows_dir = project_path / ".github" / "workflows"

    # release.yml (#1074): tag-triggered PyPI publish via OIDC Trusted
    # Publisher. The first tag push only succeeds AFTER the human runs
    # runbook 0934 to register the pending publisher on PyPI's side
    # (browser-only step, not automatable). Skipped under --no-pypi.
    if enable_pypi:
        release_yml = '''\
name: Release to PyPI

# Tag-triggered publish to PyPI via OIDC Trusted Publisher (no token in
# secrets). Configure the publisher per runbook 0934 BEFORE the first
# tag push — pre-#0934 tag pushes will fail at the publish step with a
# "no pending publisher" error from PyPI.

on:
  push:
    tags:
      - "v*.*.*"

permissions:
  id-token: write  # Required for OIDC trust handshake with PyPI.
  contents: read

jobs:
  release:
    runs-on: ubuntu-latest
    environment: pypi  # Must match the environment registered on PyPI.
    steps:
      - uses: actions/checkout@v7

      - name: Set up Python
        uses: actions/setup-python@v7
        with:
          python-version: "__FLEET_PYTHON_CI__"

      - name: Install Poetry
        run: pipx install poetry

      - name: Build distributions
        run: poetry build

      - name: Publish to PyPI
        uses: pypa/gh-action-pypi-publish@release/v1
        # No password / token — OIDC Trusted Publisher handles auth.
'''
        # #2274: the workflow builds on the version the fleet runs, not on a
        # floor no machine has. newline="" disables Python's Windows LF→CRLF
        # translation, so the file lands with LF, matching what the Contents
        # API upload sends.
        workflows_dir.mkdir(parents=True, exist_ok=True)
        (workflows_dir / "release.yml").write_text(
            release_yml.replace(_PYTHON_CI_SENTINEL, FLEET_PYTHON_CI),
            encoding="utf-8",
            newline="",
        )


# Dependabot version-update ecosystems, detected by marker-file presence.
# (marker filename, package-ecosystem, ecosystem label). github-actions is
# always added on top, so a workflow added later is covered from the start.
_DEPENDABOT_ECOSYSTEMS: list[tuple[str, str, str]] = [
    ("pyproject.toml", "pip", "python"),
    ("package.json", "npm", "javascript"),
    ("Dockerfile", "docker", "docker"),
]


def ecosystems_for_markers(present_markers: set[str]) -> list[tuple[str, str]]:
    """Map a set of present marker filenames to ordered (ecosystem, label) pairs.

    Pure helper shared by the filesystem-based scaffolder detector
    (detect_dependabot_ecosystems, which checks a local checkout) and the
    API-based fleet backfill (tools/generate_dependabot_yml.py, #1569, which
    probes marker existence over the GitHub Contents API). Order follows
    _DEPENDABOT_ECOSYSTEMS; github-actions is always appended last, so a
    workflow added later is covered from the start.
    """
    ecosystems = [
        (eco, label)
        for marker, eco, label in _DEPENDABOT_ECOSYSTEMS
        if marker in present_markers
    ]
    ecosystems.append(("github-actions", "github-actions"))
    return ecosystems


def detect_dependabot_ecosystems(project_path: Path) -> list[tuple[str, str]]:
    """Return the (package-ecosystem, label) pairs that apply to project_path.

    Detection is by marker-file presence (pyproject.toml -> pip, package.json
    -> npm, Dockerfile -> docker). github-actions is always appended last,
    so a workflow added later is covered from the start.
    Keeping detection file-based (not arg-based) lets the fleet-backfill
    follow-up reuse this logic against existing repos via
    ecosystems_for_markers().
    """
    present = {
        marker
        for marker, _eco, _label in _DEPENDABOT_ECOSYSTEMS
        if (project_path / marker).exists()
    }
    return ecosystems_for_markers(present)


# Two lanes by repository visibility (#5106). The schedule and PR-limit
# constants and dependabot_lane() live in enable_dependabot.py (imported at
# the top of this file), with the reasons for each lane.


def _dependabot_block(package_ecosystem: str, label: str, *, private: bool) -> str:
    """Render one `updates:` block in the fleet-standard format.

    Both lanes: 09:00 America/Chicago, chore(deps) commit prefix,
    dependencies + per-ecosystem label.
    Private lane (#5106): monthly (Dependabot runs on the first of the
    month), open-pull-requests-limit 2, one group batching minor+patch
    version updates, and one group with `applies-to: security-updates`
    batching every security update for the ecosystem. GitHub has no REST
    endpoint for the "Grouped security updates" Settings-page switch; this
    group is how the private lane groups security updates.
    Public lane (#5106): weekly on Monday, open-pull-requests-limit 5,
    no `groups:` key, so each version and security update is its own PR.
    """
    if private:
        schedule = (
            f'      interval: "{DEPENDABOT_PRIVATE_INTERVAL}"\n'
            '      time: "09:00"\n'
            '      timezone: "America/Chicago"\n'
        )
        limit = DEPENDABOT_PRIVATE_PR_LIMIT
    else:
        schedule = (
            f'      interval: "{DEPENDABOT_PUBLIC_INTERVAL}"\n'
            '      day: "monday"\n'
            '      time: "09:00"\n'
            '      timezone: "America/Chicago"\n'
        )
        limit = DEPENDABOT_PUBLIC_PR_LIMIT
    block = (
        f'  - package-ecosystem: "{package_ecosystem}"\n'
        '    directory: "/"\n'
        '    schedule:\n'
        f'{schedule}'
        f'    open-pull-requests-limit: {limit}\n'
        '    labels:\n'
        '      - "dependencies"\n'
        f'      - "{label}"\n'
        '    commit-message:\n'
        '      prefix: "chore(deps)"\n'
    )
    if private:
        block += (
            '    groups:\n'
            f'      {label}-minor:\n'
            '        patterns:\n'
            '          - "*"\n'
            '        update-types:\n'
            '          - "minor"\n'
            '          - "patch"\n'
            f'      {label}-security:\n'
            '        applies-to: security-updates\n'
            '        patterns:\n'
            '          - "*"\n'
        )
    return block


def render_dependabot_yml(ecosystems: list[tuple[str, str]], *, private: bool) -> str:
    """Render a complete .github/dependabot.yml for the given ecosystems.

    `private` picks the lane (#5106) and has no default, so no caller gets
    a lane it did not ask for.
    """
    header = (
        "# Dependabot version-update configuration.\n"
        "# https://docs.github.com/code-security/dependabot/dependabot-version-updates\n"
        "# Generated by AssemblyZero new_repo.py (#1334). Repo-level\n"
        "# Dependabot alerts + security updates are enabled separately by\n"
        "# enable_dependabot.py; this file is what makes version-update PRs fire.\n"
        f"# {dependabot_lane(private)} (#5106).\n"
        "version: 2\n"
        "updates:\n"
    )
    return header + "\n".join(
        _dependabot_block(eco, label, private=private) for eco, label in ecosystems
    )


def create_dependabot_config(project_path: Path, *, private: bool) -> list[str]:
    """Write .github/dependabot.yml with version-update config (#1334).

    Without this file a repo emits only Dependabot *security* PRs (after
    enable_dependabot.py flips the API toggles) -- never *version-update* PRs.
    Detects ecosystems by marker-file presence; github-actions is always
    included. `private` picks the lane (#5106). Returns the
    package-ecosystems written.

    The file lands under .github/ (NOT .github/workflows/), so it needs no
    `workflow` PAT scope and rides the normal initial commit -- unlike the
    workflow files, which require the Contents API (step 16).
    """
    ecosystems = detect_dependabot_ecosystems(project_path)
    github_dir = project_path / ".github"
    github_dir.mkdir(parents=True, exist_ok=True)
    # newline="" keeps LF on Windows, matching the rest of the fleet.
    (github_dir / "dependabot.yml").write_text(
        render_dependabot_yml(ecosystems, private=private), encoding="utf-8", newline="",
    )
    warn_npm_dirs_without_test_script(project_path)
    return [eco for eco, _label in ecosystems]


def warn_npm_dirs_without_test_script(project_path: Path) -> list[str]:
    """#2182: name every npm directory whose PRs could never be merged.

    The review gate (#1839) refuses to merge an npm PR whose directory has no
    runnable `test` script. Nothing on the enabling side checked for one, so a
    repo could be born receiving PRs it was structurally incapable of passing
    review on -- every one of them deferring, forever, for a reason visible
    only in a harvest log.

    Scans the repo rather than the dependabot.yml just written, because the
    two sets differ. Security updates fire on any lockfile regardless of
    version-update config: AssemblyZero declares npm for `/sentinel` only and
    has never declared `/dashboard`, yet `/dashboard` received npm PRs (#2111)
    and deferred on every harvest until a test script was added. Checking only
    what we configured would have missed exactly that case.

    Warns rather than refuses. A repo may legitimately be scaffolded before
    its test story exists, and blocking creation over a script that can be
    added in a minute trades a real capability for a hypothetical tidiness.
    The diagnostic names each directory so the choice is informed, and
    `dirs_missing_test_script` stays importable so an audit can find the
    condition later in repos that already exist.

    Returns the directories warned about, so callers and tests can assert.
    """
    missing = dirs_missing_test_script(project_path)
    if not missing:
        return []
    print(
        f"  WARNING: {len(missing)} npm director"
        f"{'y' if len(missing) == 1 else 'ies'} with a lockfile but no "
        f"runnable `test` script: {', '.join(missing)}"
    )
    print(
        "    Dependabot can open npm PRs against these (security updates do "
        "not require a dependabot.yml entry), and the review gate will refuse "
        "to merge them unverified (#1839) -- so they would defer on every "
        "harvest. Add a real `test` script to each. `npm init`'s "
        "\"no test specified\" placeholder does not count."
    )
    cause = f"npm directories lack runnable test script: {', '.join(missing)}"
    print(f"  ERROR: {cause}", file=sys.stderr)
    alert_operator(
        what=f"validate npm test scripts in {project_path.name}",
        where="tools/new_repo.py, warn_npm_dirs_without_test_script",
        cause=cause,
        consequence="Dependabot npm PRs for these directories will defer on every harvest until a runnable test script is added",
        repo=project_path.name,
    )
    return missing


# The tail of the repo-local guard's command, which this scaffolder used to
# register in every new repo (#4137). The guard is now registered centrally by
# the machine-wide managed settings; the repo-local copies were removed from
# the fleet on 2026-09-30 and from AssemblyZero in #3684.
_STALE_GUARD_SUFFIX = "/.claude/hooks/secret-file-guard.sh"


def _strip_stale_guard(existing: dict) -> dict:
    """Return `existing` without the repo-local guard registration (#4137).

    A registration whose script is missing makes Claude Code read the hook's
    error as a refusal, so Read, Write, Edit and Grep fail in that repo
    (#3684). This removes only that registration.

    #2113 still holds: re-running the scaffolder over an existing repo must
    not destroy what the repo added since. So every top-level key, every hook
    event, every other matcher and every sibling hook on the same matcher is
    kept. A PreToolUse entry is dropped only when the stale hook was its last
    hook, and PreToolUse itself only when that leaves it empty.

    Pure: mutates nothing, so the caller compares the result with `existing`.
    """
    cleaned = copy.deepcopy(existing)
    hooks = cleaned.get("hooks")
    if not isinstance(hooks, dict) or not isinstance(hooks.get("PreToolUse"), list):
        return cleaned

    kept = []
    for entry in hooks["PreToolUse"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("hooks"), list):
            kept.append(entry)
            continue
        entry_hooks = [
            h for h in entry["hooks"]
            if not (isinstance(h, dict)
                    and str(h.get("command", "")).endswith(_STALE_GUARD_SUFFIX))
        ]
        if entry_hooks or not entry["hooks"]:
            kept.append({**entry, "hooks": entry_hooks})
    if kept:
        hooks["PreToolUse"] = kept
    else:
        del hooks["PreToolUse"]
    return cleaned


def create_settings_json(project_path: Path) -> str:
    """
    Ensure .claude/settings.json exists and registers no repo-local guard.

    Every security hook, the secret-file guard included, is registered
    centrally by the machine-wide managed settings, so a new repo's settings
    are `{}`, as AssemblyZero's are (#4137, #3684).

    #2113: reads and merges rather than overwriting. Re-run over an existing
    repo, it removes only a stale registration of the repo-local guard.
    Returns what it did, so callers and tests assert on the outcome instead
    of inferring it from the file's contents.

    A file that does not parse as JSON is the one destructive path left. The
    original is copied to `<name>.bak` beside itself before canonical settings
    are written, and the outcome names that case; nothing is discarded quietly.

    Args:
        project_path: Path to the project root

    Returns:
        "created" | "unchanged" | "removed-stale-guard" | "replaced-unparseable"
    """
    canonical: dict = {}

    settings_path = project_path / ".claude" / "settings.json"

    if not settings_path.exists():
        settings_path.write_text(
            json.dumps(canonical, indent=2) + "\n", encoding='utf-8')
        return "created"

    raw = settings_path.read_text(encoding='utf-8')
    try:
        existing = json.loads(raw)
        if not isinstance(existing, dict):
            raise TypeError("settings.json is not a JSON object")
    except (json.JSONDecodeError, TypeError, ValueError) as e:
        backup = settings_path.with_suffix(settings_path.suffix + ".bak")
        backup.write_text(raw, encoding='utf-8')
        settings_path.write_text(
            json.dumps(canonical, indent=2) + "\n", encoding='utf-8')
        msg = (
            f"{settings_path} did not parse as a JSON object ({e}); "
            f"original preserved at {backup.name} and canonical settings written"
        )
        print(f"  ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what=f"parse .claude/settings.json for {project_path.name}",
            where="tools/new_repo.py, create_settings_json",
            cause=msg,
            consequence=f"existing settings backed up to {backup.name} and replaced with canonical settings",
            repo=project_path.name,
        )
        return "replaced-unparseable"

    cleaned = _strip_stale_guard(existing)
    if cleaned == existing:
        # #2113: a no-op run leaves the file untouched, so a catch-up sweep
        # over already-compliant repos produces no diff and no mtime churn.
        return "unchanged"

    settings_path.write_text(
        json.dumps(cleaned, indent=2) + "\n", encoding='utf-8')
    return "removed-stale-guard"


_GH_API = "https://api.github.com"

# Shared retry helper (#1052). Imported as _request_with_retry to keep
# existing call-sites unchanged. Loud-failure variant: retry exhaustion
# raises requests.HTTPError / ConnectionError / Timeout (all
# RequestException subclasses, so existing except handlers still catch).
try:
    from _gh_retry import request_with_retry as _request_with_retry
except ImportError:
    sys.path.insert(0, str(Path(__file__).parent))
    from _gh_retry import request_with_retry as _request_with_retry


def configure_branch_protection(github_user: str, repo_name: str, pat: str) -> bool:
    """
    Configure branch protection on the main branch via GitHub REST API.

    Both the branch-existence pre-check and the privileged PUT are issued via
    `_request_with_retry` using the in-process classic PAT (ADR-0216, #5155) so
    the token never enters subprocess argv or env and both calls get transient-
    error retries without depending on `gh` CLI fine-grained scopes.

    Sets: require PR, block force push, block deletion, enforce_admins,
    pr-sentinel / issue-reference required check.

    Args:
        github_user: GitHub username
        repo_name: Repository name
        pat: Classic PAT obtained via classic_pat_session().

    Returns:
        True if protection was configured.

    Raises:
        RuntimeError: On branch-check error, missing main branch, HTTP >= 300,
            or network failure (Standard 0034, #4083).
    """
    full_repo = f"{github_user}/{repo_name}"
    # Branch protection requires at least one commit on main.
    # Verify remote branch exists via classic PAT REST API before attempting (#5155).
    try:
        check = _request_with_retry(
            "GET",
            f"{_GH_API}/repos/{full_repo}/branches/main",
            pat,
        )
    except requests.RequestException as e:
        msg = f"branch-protection pre-check failed for {full_repo}: {type(e).__name__}: {e}"
        print(f"  ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what=f"verify main branch before protection on {full_repo}",
            where="tools/new_repo.py, configure_branch_protection",
            cause=msg,
            consequence="branch protection was not configured; stopped setup",
            repo=full_repo,
        )
        raise RuntimeError(msg) from e
    if check.status_code != 200:
        detail = f"HTTP {check.status_code}: {check.text[:200]}"
        msg = f"remote branch 'main' check failed for {full_repo}: {detail}"
        print(f"  ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what=f"verify main branch before protection on {full_repo}",
            where="tools/new_repo.py, configure_branch_protection",
            cause=msg,
            consequence="branch protection was not configured; stopped setup",
            repo=full_repo,
        )
        raise RuntimeError(msg)

    body = {
        "required_status_checks": {
            "strict": REQUIRED_STATUS_CHECKS_STRICT,
            "contexts": ["pr-sentinel / issue-reference"],
        },
        "enforce_admins": True,
        "required_pull_request_reviews": {
            "dismiss_stale_reviews": False,
            "require_code_owner_reviews": False,
            "required_approving_review_count": 1,
        },
        "restrictions": None,
        "allow_force_pushes": False,
        "allow_deletions": False,
    }
    try:
        resp = _request_with_retry(
            "PUT",
            f"{_GH_API}/repos/{full_repo}/branches/main/protection",
            pat,
            json=body,
        )
    except requests.RequestException as e:
        msg = f"branch protection PUT network error for {full_repo}: {type(e).__name__}: {e}"
        print(f"  ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what=f"configure branch protection on {full_repo}",
            where="tools/new_repo.py, configure_branch_protection",
            cause=msg,
            consequence="main branch left unprotected; stopped setup",
            repo=full_repo,
        )
        raise RuntimeError(msg) from e
    if resp.status_code >= 300:
        msg = (
            f"branch protection PUT rejected for {full_repo}: "
            f"HTTP {resp.status_code}: {resp.text[:300]}"
        )
        print(f"  ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what=f"configure branch protection on {full_repo}",
            where="tools/new_repo.py, configure_branch_protection",
            cause=msg,
            consequence="main branch left unprotected; stopped setup",
            repo=full_repo,
        )
        raise RuntimeError(msg)
    return True


def configure_repo_settings(github_user: str, repo_name: str, pat: str) -> bool:
    """
    Configure GitHub repo settings to match fleet standards via REST API
    using an in-process classic PAT (ADR-0216).

    Sets: wiki disabled, projects disabled, squash-only merge, delete branch on merge.

    Args:
        github_user: GitHub username
        repo_name: Repository name
        pat: Classic PAT obtained via classic_pat_session().

    Returns:
        True if settings were applied.

    Raises:
        RuntimeError: On HTTP >= 300 or network failure (Standard 0034, #4083).
    """
    full_repo = f"{github_user}/{repo_name}"
    body = {
        "has_wiki": False,
        "has_projects": False,
        "delete_branch_on_merge": True,
        "allow_squash_merge": True,
        "allow_merge_commit": False,
        "allow_rebase_merge": False,
    }
    try:
        resp = _request_with_retry(
            "PATCH",
            f"{_GH_API}/repos/{full_repo}",
            pat,
            json=body,
        )
    except requests.RequestException as e:
        msg = f"repo settings PATCH network error for {full_repo}: {type(e).__name__}: {e}"
        print(f"  ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what=f"configure repo settings on {full_repo}",
            where="tools/new_repo.py, configure_repo_settings",
            cause=msg,
            consequence="repository settings not applied; stopped setup",
            repo=full_repo,
        )
        raise RuntimeError(msg) from e
    if resp.status_code >= 300:
        msg = (
            f"repo settings PATCH rejected for {full_repo}: "
            f"HTTP {resp.status_code}: {resp.text[:300]}"
        )
        print(f"  ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what=f"configure repo settings on {full_repo}",
            where="tools/new_repo.py, configure_repo_settings",
            cause=msg,
            consequence="repository settings not applied; stopped setup",
            repo=full_repo,
        )
        raise RuntimeError(msg)
    return True


def _deploy_workflows_via_contents_api(
    project_path: Path,
    github_user: str,
    repo_name: str,
    pat: str,
    branch: str = "main",
    skip_existing: bool = False,
) -> tuple[bool, int]:
    """Upload all files under .github/workflows/ via the GitHub Contents API.

    Each PUT creates one commit on the remote. Fine-grained PATs cannot
    push workflow-file changes via git (they lack the `workflow` scope),
    so this path uses classic-PAT REST calls instead. Invoked after the
    non-workflow initial commit is already on the remote. (#1000 / ADR-0216.)

    When `skip_existing` is True (used by `--resume`), checks whether each
    workflow already exists on `branch` first so already-uploaded workflows
    are skipped cleanly without hitting 422 missing-sha or branch protection.

    Args:
        project_path: Local repo root.
        github_user: GitHub username (owner).
        repo_name: Repository name.
        pat: Classic PAT from classic_pat_session().
        branch: Target branch (default "main").
        skip_existing: Skip files already present on remote `branch`.

    Returns:
        (success, count) — success is True iff every workflow file was
        uploaded or already present (HTTP < 300). count is the number of
        files newly uploaded. If the workflows directory is missing or empty,
        returns (True, 0).
    """
    workflows_dir = project_path / ".github" / "workflows"
    if not workflows_dir.exists():
        return True, 0
    files = sorted(p for p in workflows_dir.iterdir() if p.is_file())
    if not files:
        return True, 0

    uploaded = 0
    for wf in files:
        rel_path = f".github/workflows/{wf.name}"
        if skip_existing:
            try:
                existing = _request_with_retry(
                    "GET",
                    f"{_GH_API}/repos/{github_user}/{repo_name}/contents/{rel_path}",
                    pat,
                    params={"ref": branch},
                )
            except requests.RequestException as e:
                msg = f"Contents API GET errored for {rel_path}: {type(e).__name__}: {e}"
                print(f"  ERROR: {msg}", file=sys.stderr)
                alert_operator(
                    what=f"check workflow {rel_path} on {github_user}/{repo_name}",
                    where="tools/new_repo.py, _deploy_workflows_via_contents_api",
                    cause=msg,
                    consequence=f"stopped workflow upload after {uploaded} file(s)",
                    repo=f"{github_user}/{repo_name}",
                )
                raise RuntimeError(msg) from e
            if existing.status_code == 200:
                print(f"  Already present on {branch}: {rel_path} (skipped)")
                continue
            if existing.status_code != 404:
                msg = (
                    f"Contents API GET failed for {rel_path}: "
                    f"HTTP {existing.status_code} — {existing.text[:200]}"
                )
                print(f"  ERROR: {msg}", file=sys.stderr)
                alert_operator(
                    what=f"check workflow {rel_path} on {github_user}/{repo_name}",
                    where="tools/new_repo.py, _deploy_workflows_via_contents_api",
                    cause=msg,
                    consequence=f"stopped workflow upload after {uploaded} file(s)",
                    repo=f"{github_user}/{repo_name}",
                )
                raise RuntimeError(msg)
        # CRLF normalize before base64 — Path.write_text on Windows
        # writes CRLF, and the Contents API stores bytes verbatim, so
        # without this the workflow lands on origin with CRLF where the
        # rest of the fleet uses LF. Per root CLAUDE.md gotcha (2026-04-30 #3).
        content_bytes = wf.read_bytes().replace(b"\r\n", b"\n")
        payload = {
            "message": f"chore: add {rel_path}",
            "content": base64.b64encode(content_bytes).decode("ascii"),
            "branch": branch,
        }
        try:
            resp = _request_with_retry(
                "PUT",
                f"{_GH_API}/repos/{github_user}/{repo_name}/contents/{rel_path}",
                pat,
                json=payload,
            )
        except requests.RequestException as e:
            msg = f"Contents API PUT errored for {rel_path}: {type(e).__name__}: {e}"
            print(f"  ERROR: {msg}", file=sys.stderr)
            alert_operator(
                what=f"upload workflow {rel_path} to {github_user}/{repo_name}",
                where="tools/new_repo.py, _deploy_workflows_via_contents_api",
                cause=msg,
                consequence=f"stopped workflow upload after {uploaded} file(s)",
                repo=f"{github_user}/{repo_name}",
            )
            raise RuntimeError(msg) from e
        if resp.status_code >= 300:
            msg = (
                f"Contents API PUT failed for {rel_path}: "
                f"HTTP {resp.status_code} — {resp.text[:200]}"
            )
            print(f"  ERROR: {msg}", file=sys.stderr)
            alert_operator(
                what=f"upload workflow {rel_path} to {github_user}/{repo_name}",
                where="tools/new_repo.py, _deploy_workflows_via_contents_api",
                cause=msg,
                consequence=f"stopped workflow upload after {uploaded} file(s)",
                repo=f"{github_user}/{repo_name}",
            )
            raise RuntimeError(msg)
        uploaded += 1
    return True, uploaded


# Canonical AZ labels (#1061). The metrics_aggregator counts the
# `implementation` label as the in-implementation classifier; `lld`
# is convention for issues with an approved LLD ready for the
# implementation workflow. Kept deliberately small — workflow
# CONFIG names like `lld-standard` belong in code, not GitHub labels.
_CANONICAL_LABELS: list[tuple[str, str, str]] = [
    ("implementation", "0E8A16",
     "Issue is in implementation or has a paired implementation PR"),
    ("lld", "5319E7",
     "Issue has an approved LLD in docs/lld/active/LLD-NNN.md"),
]


def create_canonical_labels(
    github_user: str, repo_name: str, pat: str,
) -> tuple[int, int]:
    """Create canonical AssemblyZero labels on the new repo via GitHub REST API (#5155).

    Uses the in-process classic PAT via `_request_with_retry` (ADR-0216) instead
    of shelling out to `gh label create`. Idempotent: if POST returns HTTP 422
    (label already exists), falls back to PATCH to update color/description.

    Args:
        github_user: GitHub username (owner).
        repo_name: Repository name.
        pat: Classic PAT obtained via classic_pat_session().

    Returns:
        (created, total) — count of labels successfully created/updated
        and total attempted.
    """
    repo = f"{github_user}/{repo_name}"
    created = 0
    for name, color, description in _CANONICAL_LABELS:
        payload = {"name": name, "color": color, "description": description}
        try:
            resp = _request_with_retry(
                "POST",
                f"{_GH_API}/repos/{repo}/labels",
                pat,
                json=payload,
            )
            if resp.status_code == 422:
                encoded_name = urllib.parse.quote(name, safe="")
                resp = _request_with_retry(
                    "PATCH",
                    f"{_GH_API}/repos/{repo}/labels/{encoded_name}",
                    pat,
                    json={"new_name": name, "color": color, "description": description},
                )
        except requests.RequestException as e:
            msg = f"error creating label '{name}' on {repo}: {type(e).__name__}: {e}"
            print(f"  ERROR: {msg}", file=sys.stderr)
            alert_operator(
                what=f"create canonical label '{name}' on {repo}",
                where="tools/new_repo.py, create_canonical_labels",
                cause=msg,
                consequence="stopped canonical label creation; repository setup failed",
                repo=repo,
            )
            raise RuntimeError(msg) from e

        if resp.status_code in (200, 201):
            created += 1
        else:
            detail = f"HTTP {resp.status_code}: {resp.text[:200]}"
            print(f"  WARNING: failed to create label '{name}': {detail}")
            print(f"  ERROR: failed to create label '{name}' on {repo}: {detail}", file=sys.stderr)
            alert_operator(
                what=f"create canonical label '{name}' on {repo}",
                where="tools/new_repo.py, create_canonical_labels",
                cause=detail,
                consequence="canonical labels incomplete; repository setup will fail",
                repo=repo,
            )
    return created, len(_CANONICAL_LABELS)


def audit_structure(project_path: Path, name: str) -> int:
    """
    Audit an existing project structure against the canonical schema.

    Uses the schema as primary source of truth, supplemented by 0011
    audit decisions for allowed-missing exemptions.

    Args:
        project_path: Path to the project root
        name: Project name

    Returns:
        Exit code (0 = pass, 1 = fail)
    """
    print(f"\nAuditing structure for: {project_path}")
    print("=" * 60)

    # Load schema
    schema = load_structure_schema()

    # Load audit decisions (allowed exceptions) from 0011
    assemblyzero_root = Path(config.assemblyzero_root(fmt='auto'))
    decisions_file = assemblyzero_root / "docs" / "standards" / "0011-audit-decisions.md"
    allowed_missing = set()

    if decisions_file.exists():
        content = decisions_file.read_text(encoding='utf-8')
        if "## Allowed Missing Directories" in content:
            section = content.split("## Allowed Missing Directories")[1].split("##")[0]
            for line in section.splitlines():
                if line.strip().startswith("- `"):
                    pattern = line.split("`")[1].rstrip("/")
                    allowed_missing.add(pattern)

    # Run schema-based audit
    audit_result = audit_project_structure(project_path, schema)

    # Filter out allowed-missing dirs from the required list
    missing = []
    for dir_path in audit_result["missing_required_dirs"]:
        is_allowed = dir_path in allowed_missing
        if not is_allowed:
            for pattern in allowed_missing:
                if pattern.endswith("/*"):
                    prefix = pattern[:-2]
                    if dir_path.startswith(prefix + "/") or dir_path == prefix:
                        is_allowed = True
                        break
        if not is_allowed:
            missing.append(dir_path)

    # Add missing required files
    missing.extend(audit_result["missing_required_files"])

    # Report results
    if missing:
        print("\nMISSING (required):")
        for item in sorted(missing):
            print(f"  - {item}")

    if not missing:
        print("\n[PASS] All required directories and files present")
        return 0
    else:
        print(f"\n[FAIL] Audit failed: {len(missing)} missing items")
        return 1


# ---------------------------------------------------------------------------
# Post-setup verification helpers (#1200, #1202)
#
# The pre-#1200 verification block only checked LOCAL filesystem state — same
# blind spot as the boostgauge #1193 incident, where file presence was OK
# but file CONTENT was wrong on origin. These helpers verify GitHub-side
# state end-to-end. Each returns (passed: bool, message: str) so the caller
# can decide how to format output.
# ---------------------------------------------------------------------------


def verify_branch_protection_on_origin(
    github_user: str, repo_name: str, pat: str,
) -> tuple[bool, str]:
    """Verify branch protection on origin matches fleet standard.

    Required for parity with configure_branch_protection(): enforce_admins
    enabled, required_approving_review_count == 1, pr-sentinel/issue-reference
    in required checks. Reading classic Branch Protection needs Admin scope
    so this requires the classic PAT, not the fine-grained one.
    """
    try:
        resp = _request_with_retry(
            "GET",
            f"{_GH_API}/repos/{github_user}/{repo_name}/branches/main/protection",
            pat,
        )
    except requests.RequestException as e:
        return False, f"network: {e}"
    if resp.status_code == 404:
        return False, "no branch protection set on origin"
    if resp.status_code != 200:
        return False, f"HTTP {resp.status_code}: {resp.text[:200]}"
    p = resp.json()
    failures: list[str] = []
    if not (p.get("enforce_admins") or {}).get("enabled"):
        failures.append("enforce_admins not enabled")
    reviews = p.get("required_pull_request_reviews") or {}
    if reviews.get("required_approving_review_count") != 1:
        actual = reviews.get("required_approving_review_count")
        failures.append(f"required_approving_review_count={actual!r}, want 1")
    status_checks = p.get("required_status_checks") or {}
    checks = status_checks.get("contexts") or []
    if "pr-sentinel / issue-reference" not in checks:
        failures.append(
            f"'pr-sentinel / issue-reference' not in required checks ({checks!r})"
        )
    if status_checks.get("strict") is not REQUIRED_STATUS_CHECKS_STRICT:
        failures.append(
            f"required_status_checks.strict={status_checks.get('strict')!r}, "
            f"want {REQUIRED_STATUS_CHECKS_STRICT!r}"
        )
    force_pushes_enabled = (p.get("allow_force_pushes") or {}).get("enabled")
    if force_pushes_enabled is not False:
        failures.append(f"allow_force_pushes.enabled={force_pushes_enabled!r}, want False")
    deletions_enabled = (p.get("allow_deletions") or {}).get("enabled")
    if deletions_enabled is not False:
        failures.append(f"allow_deletions.enabled={deletions_enabled!r}, want False")
    if failures:
        return False, "; ".join(failures)
    return (
        True,
        (
            "enforce_admins=on, 1 review, pr-sentinel check, "
            f"strict={str(REQUIRED_STATUS_CHECKS_STRICT).lower()}, "
            "force-push/deletion blocked"
        ),
    )


def verify_repo_settings_on_origin(
    github_user: str, repo_name: str, pat: str,
) -> tuple[bool, str]:
    """Verify repo settings match fleet standard (squash-only, no wiki/projects)."""
    try:
        resp = _request_with_retry(
            "GET",
            f"{_GH_API}/repos/{github_user}/{repo_name}",
            pat,
        )
    except requests.RequestException as e:
        return False, f"network: {e}"
    if resp.status_code != 200:
        return False, f"HTTP {resp.status_code}: {resp.text[:200]}"
    r = resp.json()
    expected = {
        "has_wiki": False,
        "has_projects": False,
        "allow_merge_commit": False,
        "allow_rebase_merge": False,
        "allow_squash_merge": True,
        "delete_branch_on_merge": True,
    }
    failures = [
        f"{k}={r.get(k)!r}, want {v!r}"
        for k, v in expected.items()
        if r.get(k) is not v
    ]
    if failures:
        return False, "; ".join(failures)
    return True, "squash-only, no wiki/projects, delete-branch-on-merge"


def _parse_sentinel_app_bundle(bundle: str) -> tuple[str, str]:
    """Split the decrypted sentinel App bundle into (app_id, pem).

    Bundle format (see pr_sentinel_app_session): App ID on line 1, the
    App's private-key PEM from line 2 onward.

    Raises:
        ValueError: Line 1 is not a numeric App ID, or no PEM follows.
    """
    lines = bundle.strip().splitlines()
    if len(lines) < 2:
        raise ValueError("bundle has fewer than 2 lines (App ID + PEM expected)")
    app_id = lines[0].strip()
    if not app_id.isdigit():
        raise ValueError("bundle line 1 is not a numeric App ID")
    pem = "\n".join(lines[1:]).strip() + "\n"
    if "PRIVATE KEY" not in pem:
        raise ValueError("bundle lines 2+ do not look like a private-key PEM")
    return app_id, pem


def verify_pr_sentinel_installation(
    github_user: str, repo_name: str, app_jwt: str,
) -> tuple[bool, str]:
    """Check that the pr-sentinel App is installed on this repo.

    The Worker delivers the `pr-sentinel / issue-reference` check that
    branch protection requires. If the App's installation scope has
    drifted from 'All repositories', the check never fires and every PR
    sits blocked. Catches that at creation time instead of when the
    first PR opens.

    Asks the question the honest way (#1822): authenticated AS the App
    (JWT), `GET /repos/{owner}/{repo}/installation` returns 200 iff this
    App is installed on the repo, 404 if it is not. The previous
    /user/installations approach was rejected 403 for ANY personal
    access token (auth-shape rejection — that endpoint requires a GitHub
    App user access token), so the check structurally could not pass on
    any run.

    Args:
        github_user: GitHub username (org or user account owning the repo).
        repo_name: Repository name (no owner prefix).
        app_jwt: RS256 App JWT from _github_app_jwt.mint_app_jwt(). Bearer
            header only; never reaches env or argv.
    """
    headers = {
        "Authorization": f"Bearer {app_jwt}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    full_name = f"{github_user}/{repo_name}"
    url = f"https://api.github.com/repos/{full_name}/installation"
    r = None
    for attempt in range(len(_SENTINEL_RETRY_DELAYS_S) + 1):
        try:
            r = requests.get(url, headers=headers, timeout=30)
        except _REQUEST_EXCEPTION as e:
            if attempt >= len(_SENTINEL_RETRY_DELAYS_S):
                return False, f"could not query repo installation: {e}"
            time.sleep(_SENTINEL_RETRY_DELAYS_S[attempt])
            continue
        if (r.status_code >= 500 or r.status_code == 429) and attempt < len(_SENTINEL_RETRY_DELAYS_S):
            time.sleep(_SENTINEL_RETRY_DELAYS_S[attempt])
            continue
        break
    if r.status_code == 200:
        try:
            inst_id = r.json().get("id")
        except ValueError:
            inst_id = None
        return True, f"App installation covers this repo (id {inst_id})"
    if r.status_code == 404:
        return False, (
            f"App is NOT installed on {full_name} -- installation scope "
            "may have drifted from 'All repositories'"
        )
    return False, (
        f"GET /repos/{full_name}/installation failed: "
        f"{r.status_code} {r.text[:200]}"
    )


def run_pr_sentinel_check(
    github_user: str, repo_name: str, bundle_path: Path,
) -> tuple[str, str]:
    """Three-state pr-sentinel installation check (#1822, #4785).

    Returns (outcome, message) with outcome one of:
        "pass"     -- App verified installed on the repo.
        "fail"     -- App NOT installed, the probe errored, or the check
                      could not run: key file missing, decrypt failed,
                      bundle malformed. Counted. A check that never ran is
                      never a pass (#4785).
        "declined" -- the operator cancelled the passphrase prompt. The only
                      outcome left out of the count, and the count line
                      says so.
    """
    try:
        with pr_sentinel_app_session(bundle_path) as bundle:
            app_id, pem = _parse_sentinel_app_bundle(bundle)
            app_jwt = _github_app_jwt.mint_app_jwt(app_id, pem)
    except FileNotFoundError:
        return "fail", (
            f"key file not found: {bundle_path}; create it with "
            "tools/store_pr_sentinel_app_key.py. The check did not run"
        )
    except RuntimeError as e:
        if not isinstance(e, PinentryUnavailable) and str(e).startswith(PINENTRY_DECLINED):
            return "declined", "you cancelled its passphrase prompt; the check did not run"
        return "fail", f"credential unavailable: {e}; the check did not run"
    except ValueError as e:
        return "fail", f"credential bundle malformed: {e}; the check did not run"
    ok, msg = verify_pr_sentinel_installation(github_user, repo_name, app_jwt)
    return ("pass" if ok else "fail"), msg


def read_post_create_hooks(list_path: Path = DEFAULT_POST_CREATE_HOOKS) -> list[Path]:
    """Return the hook module paths listed in the operator's hook file (#3588).

    Blank lines and '#' comments are ignored. A missing file returns [] here,
    but it does not mean no hooks: the run checks for the file first and
    reports a missing one as a failed step (#4186). An empty file is how a
    side runs no hooks on purpose. Paths are returned as written;
    run_post_create_hooks reports any that do not exist, so a typo fails
    loudly rather than vanishing here.
    """
    if not list_path.exists():
        return []
    hooks = []
    for line in list_path.read_text(encoding="utf-8").splitlines():
        entry = line.split("#", 1)[0].strip()
        if entry:
            hooks.append(Path(entry))
    return hooks


# What a post-create hook may import from tools/ (#4783): module name -> the
# names it may take from that module. Hooks live outside this repository, so
# nothing else here records that they depend on these; a unit test imports
# every entry, and removing or renaming one fails the suite instead of a run.
HOOK_IMPORTABLE: dict[str, tuple[str, ...]] = {
    "_pat_session": ("gpg_secret_session",),
    "gh_actions_secret": ("set_secret",),
}


class HookLoadError(Exception):
    """A post-create hook cannot be loaded (#4786); the message names the cause."""


@dataclass(frozen=True)
class LoadedHook:
    """One listed post-create hook, loaded once, before the run's first prompt (#4786).

    module is None, and error names the cause, when the hook cannot run.
    passphrases is the hook's PASSPHRASES, or None when it declares none.
    """

    path: Path
    module: ModuleType | None
    error: str | None
    passphrases: tuple[str, ...] | None


_UNDECLARED = object()


def _exec_hook_module(path: Path, index: int) -> ModuleType:
    """Execute the hook file at `path` as a module (#4786).

    Raises:
        HookLoadError: The file is not a Python module, or its top level
            raised; the message names the exception.
    """
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        f"_new_repo_post_create_hook_{index}", path,
    )
    if spec is None or spec.loader is None:
        raise HookLoadError("not importable as a Python module")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as e:
        raise HookLoadError(f"{type(e).__name__}: {e}") from e
    return module


def _declared_passphrases(module: ModuleType) -> tuple[str, ...] | None:
    """The hook's PASSPHRASES, or None when it has no such attribute (#4786).

    Raises:
        HookLoadError: PASSPHRASES is not a tuple of non-empty strings. The
            message names the wrong type, never the value.
    """
    declared = getattr(module, "PASSPHRASES", _UNDECLARED)
    if declared is _UNDECLARED:
        return None
    rule = "PASSPHRASES must be a tuple of non-empty strings"
    if not isinstance(declared, tuple):
        raise HookLoadError(f"{rule}, not a {type(declared).__name__}")
    for i, name in enumerate(declared):
        if not isinstance(name, str):
            raise HookLoadError(f"{rule}; item {i} is a {type(name).__name__}")
        if not name.strip():
            raise HookLoadError(f"{rule}; item {i} is empty")
    return declared


def _load_hook(path: Path, index: int) -> LoadedHook:
    """Load one hook: its module, its PASSPHRASES and its post_create (#4786)."""
    if not path.is_file():
        return LoadedHook(path, None, "hook file not found", None)
    try:
        module = _exec_hook_module(path, index)
        passphrases = _declared_passphrases(module)
    except HookLoadError as e:
        return LoadedHook(path, None, str(e), None)
    if not callable(getattr(module, "post_create", None)):
        return LoadedHook(path, None, "no post_create function", passphrases)
    return LoadedHook(path, module, None, passphrases)


def load_post_create_hooks(hook_paths: list[Path]) -> list[LoadedHook]:
    """Load each listed hook once, before the run asks for anything (#4786).

    The run lists the passphrases each hook declares before its first
    prompt, then runs these same modules: no hook module executes twice.
    A hook that cannot load comes back with its error, never dropped.
    """
    return [_load_hook(path, i) for i, path in enumerate(hook_paths)]


def passphrase_plan(
    pat_path: Path,
    hook_list: Path,
    hooks: list[LoadedHook] | None,
    sentinel_path: Path,
) -> tuple[list[str], list[str], list[str]]:
    """Every passphrase a GitHub run will ask for, worked out before the first (#4786).

    hooks is None when the hook list is missing. Returns (asked, not_asked,
    uncounted), one line each:
        asked     -- each prompt, in the order the run makes them: the
                     classic PAT, each hook's PASSPHRASES, the pr-sentinel
                     App credential.
        not_asked -- each passphrase the run expected to ask for and will
                     not, with the reason.
        uncounted -- each hook without PASSPHRASES; it may still ask.
    """
    asked = [f"{SECRET_CLASSIC_PAT}: file {pat_path}"]
    not_asked: list[str] = []
    uncounted: list[str] = []
    if hooks is None:
        not_asked.append(
            f"every hook's passphrases: the post-create hook list {hook_list} "
            "is missing, so no hook runs"
        )
    for hook in hooks or []:
        if hook.error is not None:
            named = f" ({', '.join(hook.passphrases)})" if hook.passphrases else ""
            not_asked.append(
                f"the hook {hook.path}{named} cannot load: {hook.error}"
            )
        elif hook.passphrases is None:
            uncounted.append(
                f"the hook {hook.path} declares no passphrases; it may still ask"
            )
        else:
            asked += [f"{name}: asked by the hook {hook.path}" for name in hook.passphrases]
    if sentinel_path.exists():
        asked.append(f"{SECRET_PR_SENTINEL_APP}: file {sentinel_path}")
    else:
        not_asked.append(
            f"{SECRET_PR_SENTINEL_APP}: its file {sentinel_path} is missing; "
            "create it with tools/store_pr_sentinel_app_key.py"
        )
    if not pat_path.exists():
        # The PAT session refuses before its prompt, and every step after it
        # runs inside that session: nothing is asked.
        not_asked = (
            [f"{SECRET_CLASSIC_PAT}: its file {pat_path} is missing, so no GitHub step runs"]
            + [f"{line} (not reached)" for line in asked[1:]]
            + not_asked
        )
        return [], not_asked, []
    return asked, not_asked, uncounted


def passphrase_block(
    pat_path: Path,
    hook_list: Path,
    hooks: list[LoadedHook] | None,
    sentinel_path: Path,
) -> str:
    """The list the run prints before its first prompt (#4786).

    On 2026-11-14 a run said "Single pinentry prompt" and asked for one
    passphrase where three were expected; nothing said the other two
    would not come. The count is the number of prompts the run makes
    when every step reaches its own, each passphrase typed right.
    """
    asked, not_asked, uncounted = passphrase_plan(
        pat_path, hook_list, hooks, sentinel_path,
    )
    lines = ["", "=" * 60, f"PASSPHRASES THIS RUN WILL ASK FOR: {len(asked)}", "=" * 60]
    lines += [f"  {n}. {entry}" for n, entry in enumerate(asked, 1)]
    lines += [f"  Not counted: {entry}" for entry in uncounted]
    if not_asked:
        lines.append(f"  Expected and NOT asked: {len(not_asked)}")
        lines += [f"    - {entry}" for entry in not_asked]
    lines.append("  A wrong passphrase is asked for again; a step that fails "
                 "before its prompt asks for nothing.")
    return "\n".join(lines)


def run_post_create_hooks(
    hooks: list[LoadedHook] | list[Path],
    owner: str,
    repo: str,
    pat: str,
) -> list[tuple[Path, str]]:
    """Call each hook's post_create(owner=, repo=, pat=) in this process (#3588).

    In-process on purpose: the classic PAT lives only in this heap (ADR-0216),
    and handing it to a separate program would put it in argv or the
    environment. A hook that decrypts a secret of its own uses
    _pat_session.gpg_secret_session.

    The contract: a hook may import from tools/ only what HOOK_IMPORTABLE
    names, which is _pat_session.gpg_secret_session and
    gh_actions_secret.set_secret(repo, name, value, pat, scope="actions")
    for setting a repository's Actions or Dependabot secret (#4783). A hook
    that asks for a passphrase names each secret it asks for in
    `PASSPHRASES: tuple[str, ...]`, so the run lists it before its first
    prompt (#4786). Anything else there is a load error; a hook without it
    is listed as declaring none, which it may still ask for.

    `hooks` are the hooks load_post_create_hooks returned, so each module
    has executed once; a path is loaded here.

    Returns (path, status) per hook. A missing file, a module that cannot
    load, a module without post_create, or an exception in the hook yields
    a status beginning "FAILED" that names the cause. Nothing is skipped
    silently.
    """
    results: list[tuple[Path, str]] = []
    for i, entry in enumerate(hooks):
        hook = entry if isinstance(entry, LoadedHook) else _load_hook(entry, i)
        if hook.error is not None:
            results.append((hook.path, f"FAILED: {hook.error}"))
            continue
        try:
            status = hook.module.post_create(owner=owner, repo=repo, pat=pat)
            results.append((hook.path, str(status)))
        except Exception as e:  # noqa: BLE001 — record failure, alert, and run remaining hooks (#4136, #4083)
            cause = f"{type(e).__name__}: {e}"
            print(f"  ERROR: post-create hook {hook.path} failed: {cause}", file=sys.stderr)
            alert_operator(
                what=f"run post-create hook {hook.path.name} for {owner}/{repo}",
                where="tools/new_repo.py, run_post_create_hooks",
                cause=cause,
                consequence="hook recorded as FAILED; repository setup will exit non-zero",
                repo=f"{owner}/{repo}",
            )
            results.append((hook.path, f"FAILED: {cause}"))
    return results


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser for new_repo.py (#4803)."""
    parser = argparse.ArgumentParser(
        description="Scaffold a new repository with AssemblyZero structure",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
    # Create a new private repository
    python tools/new_repo.py MyNewProject

    # Create a public repository
    python tools/new_repo.py MyNewProject --public

    # Audit an existing project
    python tools/new_repo.py MyExistingProject --audit

    # Create local only (no GitHub)
    python tools/new_repo.py MyNewProject --no-github
        """
    )
    parser.add_argument(
        "name",
        help="Repository name"
    )
    parser.add_argument(
        "--public",
        action="store_true",
        help="Create public repository (default: private)"
    )
    parser.add_argument(
        "--audit",
        action="store_true",
        help="Audit existing structure, don't create"
    )
    parser.add_argument(
        "--no-github",
        action="store_true",
        help="Skip GitHub repository creation (local only)"
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        default=False,
        help="Resume GitHub setup for an existing local repository whose "
             "initial scaffold is already committed on main. Does not "
             "overwrite local files; refuses incompatible flags, stale "
             "worktrees, missing commits, mismatched origin URLs, or "
             "unrelated remote histories."
    )
    parser.add_argument(
        "--license",
        choices=["polyform", "mit"],
        default="polyform",
        help="License type (default: polyform)"
    )
    parser.add_argument(
        "--sentinel-app-gpg",
        metavar="PATH",
        default=None,
        help="Path to the GPG-ENCRYPTED pr-sentinel App credential bundle "
             "(App ID on line 1, private-key PEM after; default "
             "~/.secrets/pr-sentinel-app.gpg). Used by the installation "
             "check; decrypted in-process, pinentry per run is the consent "
             "event. A missing file fails the check and the run (#4785); "
             "tools/store_pr_sentinel_app_key.py creates it. Cancelling the "
             "passphrase prompt declines the check, which the count line "
             "reports as declined."
    )
    parser.add_argument(
        "--lang",
        choices=["python", "none"],
        default="python",
        help="Project language bootstrap. 'python' (default) initializes "
             "a Poetry project (pyproject.toml + dev deps + pytest config + "
             "tests/conftest.py). 'none' skips language bootstrap — useful "
             "for non-Python projects. (#1058)"
    )
    parser.add_argument(
        "--project-type",
        choices=list(PROJECT_TYPES),
        default="minimal",
        help="Project-type-specific stub for the scaffolded CLAUDE.md's "
             "Project-Specific Context section. 'minimal' (default) emits a "
             "TODO block. Other choices ('python', 'chrome-extension', 'pypi', "
             "'cf-worker', 'web') emit a one-paragraph stack note plus a "
             "type-specific TODO. Default is intentionally 'minimal' -- "
             "better to leave a TODO than guess wrong for an unrecognized "
             "type. (#1291; ADR 0219)"
    )
    parser.add_argument(
        "--pypi",
        action="store_true",
        default=False,
        help="Include the PyPI publishing scaffold (entry point, src/<pkg>/ "
             "skeleton, [tool.poetry.scripts]/[urls] blocks, release.yml). "
             "Default: OMITTED. Runbook 0934 describes the one-time "
             "pending-publisher registration on PyPI that release.yml "
             "expects. Pass this flag ONLY for repos you intend to "
             "publish to PyPI. (#1269)"
    )
    parser.add_argument(
        "--no-pypi",
        action="store_true",
        default=False,
        help="DEPRECATED -- this is now the default. Accepted as a no-op "
             "for backward compatibility; will print a deprecation warning. "
             "Use --pypi to opt INTO the PyPI scaffold. (#1269)"
    )
    return parser


def main():
    # Detach stdin before anything else (#1806). A run prompts for a GPG
    # passphrase via pinentry; if pinentry loses the focus race, keystrokes
    # meant for it land on this terminal. From here on they go nowhere.
    try:
        detach_stdin()
    except RuntimeError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)

    parser = build_parser()
    args = parser.parse_args()

    # --pypi and --no-pypi are mutually exclusive (#1269)
    if args.pypi and args.no_pypi:
        msg = "--pypi and --no-pypi are mutually exclusive."
        print(f"ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what=f"parse arguments for new repository {args.name}",
            where="tools/new_repo.py, main",
            cause=msg,
            consequence="exited without creating repository",
            repo=args.name,
        )
        sys.exit(1)

    if args.resume and args.audit:
        msg = "--resume and --audit cannot be combined."
        print(f"ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what=f"parse arguments for repository {args.name}",
            where="tools/new_repo.py, main",
            cause=msg,
            consequence="exited without modifying repository",
            repo=args.name,
        )
        sys.exit(1)

    if args.resume and args.no_github:
        msg = "--resume converges GitHub setup and cannot be combined with --no-github."
        print(f"ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what=f"parse arguments for repository {args.name}",
            where="tools/new_repo.py, main",
            cause=msg,
            consequence="exited without modifying repository",
            repo=args.name,
        )
        sys.exit(1)

    # --no-pypi is now the default; emit deprecation notice if it's used
    if args.no_pypi:
        print("NOTE: --no-pypi is deprecated -- this is now the default. "
              "The flag is a no-op; remove it from your invocation. (#1269)")

    # No Cerberus PEM is taken (#4724, #4728). The #1206 gate refused a
    # GitHub repo without one, because the Auto Review caller signed
    # Cerberus's approval with the per-repo REVIEWER_APP_* secrets. Auto
    # Review is retired (#3663) and nothing else reads those secrets: the
    # pr-sentinel Worker approves as Cerberus with its own copy of the key.
    # So the scaffolder deploys no Cerberus secret, and argparse refuses the
    # --cerberus-pem and --cerberus-pem-gpg flags that used to deploy one.

    # Validate name
    valid, error = validate_name(args.name)
    if not valid:
        msg = f"Invalid repository name '{args.name}': {error}"
        print(f"ERROR: {msg}", file=sys.stderr)
        alert_operator(
            what=f"validate repository name {args.name}",
            where="tools/new_repo.py, main",
            cause=msg,
            consequence="exited without creating repository",
            repo=args.name,
        )
        sys.exit(1)

    # Resolve project path
    try:
        project_path = resolve_project_path(args.name)
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        alert_operator(
            what=f"resolve project path for {args.name}",
            where="tools/new_repo.py, main",
            cause=str(e),
            consequence="exited without creating repository",
            repo=args.name,
        )
        sys.exit(1)

    # The fleet's Projects roots (#4765, #4778): where a name is looked for,
    # and, when a setting lists them, the only places a repository is built.
    # Read before anything is created or audited; a broken pointer stops here.
    try:
        roots, listed_in = projects_roots_in_use()
    except RuntimeError as e:
        print(f"ERROR: the Projects roots could not be read: {e}", file=sys.stderr)
        print("ERROR: nothing was created or audited.", file=sys.stderr)
        alert_operator(
            what=f"read Projects roots for {args.name}",
            where="tools/new_repo.py, main",
            cause=str(e),
            consequence="nothing was created or audited",
            repo=args.name,
        )
        sys.exit(1)
    searched = roots_to_search(project_path.parent, roots, listed_in)

    # Handle audit mode: the repository may be under any root (#4778).
    if args.audit:
        audit_path, refusal = audit_target(args.name, searched)
        if audit_path is None:
            for line in refusal:
                print(line, file=sys.stderr)
            sys.exit(1)
        exit_code = audit_structure(audit_path, args.name)
        sys.exit(exit_code)

    # new_repo_root must be one of the listed roots (#4765 R1).
    refusal = new_repo_root_refusal(project_path.parent, roots, listed_in)
    if refusal:
        for line in refusal:
            print(line, file=sys.stderr)
        sys.exit(1)

    # Check directory presence: fresh runs refuse an existing path; --resume
    # requires it and still refuses shadowing copies under any other root.
    if args.resume:
        if not project_path.exists():
            msg = f"Cannot --resume: directory does not exist: {project_path}"
            print(f"ERROR: {msg}", file=sys.stderr)
            alert_operator(
                what=f"resume repository setup for {args.name}",
                where="tools/new_repo.py, main",
                cause=msg,
                consequence="refused to resume nonexistent directory",
                repo=args.name,
            )
            sys.exit(1)
        other_roots = [
            r for r in searched if not _same_folder(r, project_path.parent)
        ]
        if other_roots:
            refusal = held_name_refusal(args.name, other_roots)
            if refusal:
                for line in refusal:
                    print(line, file=sys.stderr)
                sys.exit(1)
    else:
        if project_path.exists():
            msg = f"Directory already exists: {project_path}"
            print(f"ERROR: {msg}", file=sys.stderr)
            print(
                "Use --audit to check an existing project's structure, or --resume "
                "to finish interrupted GitHub setup for this repository",
                file=sys.stderr,
            )
            alert_operator(
                what=f"create repository directory for {args.name}",
                where="tools/new_repo.py, main",
                cause=msg,
                consequence="refused to overwrite existing directory",
                repo=args.name,
            )
            sys.exit(1)

        # No other root may hold the name either (#4765 R2).
        refusal = held_name_refusal(args.name, searched)
        if refusal:
            for line in refusal:
                print(line, file=sys.stderr)
            sys.exit(1)

    # Get GitHub username (unless --no-github)
    github_user = "owner"
    if not args.no_github:
        try:
            github_user = get_github_username()
            print(f"GitHub user: {github_user}")
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as e:
            detail = ""
            if isinstance(e, subprocess.CalledProcessError):
                stderr_text = (e.stderr or "").strip()
                detail = f": {stderr_text}" if stderr_text else f" (exit {e.returncode})"
            else:
                detail = f": {type(e).__name__}: {e}"
            msg = f"Could not get GitHub username via `gh api user`{detail}"
            print(f"ERROR: {msg}", file=sys.stderr)
            print("ERROR: Is gh CLI authenticated? Run: gh auth login", file=sys.stderr)
            alert_operator(
                what=f"authenticate GitHub user before creating {args.name}",
                where="tools/new_repo.py, main",
                cause=msg,
                consequence="exited before scaffolding or creating repository",
                repo=args.name,
            )
            sys.exit(1)

    if args.resume:
        print(f"\nResuming repository setup: {args.name}")
    else:
        print(f"\nCreating repository: {args.name}")
    print(f"Location: {project_path}")
    print(f"Visibility: {'public' if args.public else 'private'}")
    print("=" * 60)

    # Wrap in try/except for cleanup on failure
    try:
        _create_repo(project_path, args, github_user)
    except Exception as e:  # noqa: BLE001 — entry-point loud-failure handler (#4136, #4083)
        print(f"\n{'=' * 60}", file=sys.stderr)
        print(f"[ERROR] Repository creation failed: {e}", file=sys.stderr)
        print(f"{'=' * 60}", file=sys.stderr)
        print(f"\nPartial state may exist at: {project_path}", file=sys.stderr)
        print("Review and clean up manually if needed.", file=sys.stderr)
        alert_operator(
            what=f"new repository {args.name}",
            where="tools/new_repo.py, main",
            cause=f"{type(e).__name__}: {e}",
            consequence=f"creation stopped; partial state may exist at {project_path}",
            repo=args.name,
        )
        sys.exit(1)


def resolve_project_path(name: str) -> Path:
    """Where the new repository goes: <Projects root>/<name> (#4132).

    The root is taken in the spelling of the OS this runs on. Its 'windows'
    default, `C:\\...`, is a relative path on Ubuntu; the config's sanitizer
    then resolved it against the current directory, and on 2026-10-07 a new
    repository was built inside the AssemblyZero checkout.

    Raises:
        ValueError: the root is not an existing directory named by an
            absolute path on this OS. The existence check matters: the
            sanitizer makes a misread root absolute by joining it to the
            current directory, and that joined path does not exist. Nothing
            has been created when this is raised.
    """
    if config.load_error is not None:
        # A file that exists but was rejected may have meant to move the
        # root; building at the default instead is the silent wrong (#4763).
        raise ValueError(
            f"the AssemblyZero configuration could not be used: {config.load_error}. "
            "Fix or remove the file. Nothing was created."
        )
    # new_repo_root, or the Projects root when it is not configured (#4763).
    projects_root = Path(config.new_repo_root(fmt='auto'))
    if not projects_root.is_absolute() or not projects_root.is_dir():
        raise ValueError(
            f"the Projects root '{projects_root}' is not an existing directory "
            "named by an absolute path on this OS; refusing to create a "
            f"repository there (current directory: {Path.cwd()}). "
            "Nothing was created."
        )
    return projects_root / name


def projects_roots_in_use() -> tuple[list[Path], str | None]:
    """The fleet's Projects roots for this side, and the setting that lists them (#4765).

    The setting's path is given when ``paths.projects_roots_file`` points at
    one (#4773); None when no pointer is configured, and the one root is
    AssemblyZero's parent. A config or setting that is broken raises
    RuntimeError naming the file and what is wrong with it.
    """
    roots = fleet_roots.projects_roots()
    source = fleet_roots.roots_source()
    return roots, (None if source == fleet_roots.DERIVED else source)


def _same_folder(a: Path, b: Path) -> bool:
    """True when both paths name one folder, compared resolved on this side."""
    return Path(a).resolve() == Path(b).resolve()


def roots_to_search(new_root: Path, roots: list[Path], listed_in: str | None) -> list[Path]:
    """Where a repository's name is looked for (#4765 R2, #4778 R1).

    With the roots listed in a setting, those roots. With none listed, the one
    derived root and also ``new_repo_root`` when it is another folder: a
    repository is built under new_repo_root, so a name already there is found.
    """
    if listed_in is not None or any(_same_folder(new_root, root) for root in roots):
        return list(roots)
    return [*roots, new_root]


def new_repo_root_refusal(new_root: Path, roots: list[Path], listed_in: str | None) -> list[str]:
    """ERROR lines when new_repo_root is not one of the listed roots (#4765 R1).

    Empty when no setting lists the roots (#4765 R3: unchanged from #4763), or
    when new_repo_root is one of them.
    """
    if listed_in is None or any(_same_folder(new_root, root) for root in roots):
        return []
    return [
        f"ERROR: new_repo_root is {new_root}, which is not one of the Projects "
        f"roots listed in {listed_in}: " + ", ".join(str(root) for root in roots),
        ("ERROR: set new_repo_root to one of those roots, or add it to that "
         "setting. Nothing was created."),
    ]


def held_name_refusal(name: str, searched: list[Path]) -> list[str]:
    """ERROR lines when any searched root already holds ``name`` (#4765 R2).

    A new repository must never shadow, or be shadowed by, a copy under
    another root. A root that does not exist refuses too, since a copy could be
    under it. Empty when no root holds the name.
    """
    try:
        held = fleet_roots.locate_repo(name, searched)
    except RuntimeError as e:
        return [f"ERROR: refusing to create {name}: {e}. Nothing was created."]
    if not held.exists():
        return []
    return [
        f"ERROR: the name {name} is already held under a Projects root: {held}",
        ("ERROR: a new repository must not shadow a copy under another root. "
         "Pick another name. Nothing was created."),
    ]


def audit_target(name: str, searched: list[Path]) -> tuple[Path | None, list[str]]:
    """The repository ``--audit`` looks at, under whichever root holds it (#4778).

    Returns ``(path, [])`` for the one copy. A name under two roots, under
    none, or a root that does not exist gives ``(None, ERROR lines)``: two
    copies named, or every root searched.
    """
    try:
        held = fleet_roots.locate_repo(name, searched)
    except RuntimeError as e:
        return None, [f"ERROR: cannot audit {name}: {e}"]
    if not held.exists():
        return None, [
            f"ERROR: Project directory not found: {name} is under none of the "
            "Projects roots searched: " + ", ".join(str(root) for root in searched)
        ]
    return held, []


def _diagnose_existing_path(project_path: Path) -> tuple[str, list[str]]:
    """Classify what's at project_path when it already exists.

    Pre-flight helper for _create_repo. Returns (kind, recovery_lines)
    where `kind` is one of:
        'file'           — path exists as a regular file, not a directory
        'stale_worktree' — directory has a `.git` FILE pointing at a
                            worktree registration (the #935 case — usually
                            a leftover from a prior worktree-based session)
        'live_repo'      — directory has a `.git` DIRECTORY (real local repo)
        'unknown_dir'    — directory exists, no `.git` of any kind

    `recovery_lines` is a list of human-readable strings the caller prints
    to help the operator understand what was found (#4808): right for the
    running side, no banned commands, and one standalone command per line
    with absolute paths. No side effects performed — removing it is the
    operator's decision.
    """
    abs_path = project_path.resolve()

    if project_path.is_file():
        return ("file", [
            f"Path is a regular file, not a directory: {abs_path}",
            "Removing it is the operator's decision. To remove this file, run:",
            f"  rm '{abs_path}'",
            "Then re-run.",
        ])

    git_path = project_path / ".git"

    if git_path.is_file():
        registration = ""
        try:
            registration = git_path.read_text(encoding="utf-8", errors="ignore").strip()
        except OSError:
            pass
        lines = [
            f"Directory at {abs_path} contains a `.git` FILE — looks like a stale git-worktree leftover (#935).",
            f"  .git contents: {registration or '(unreadable)'}",
            "Removing it is the operator's decision. To release any Poetry environment attached to it, run:",
            f"  poetry --directory '{abs_path}' env remove --all",
        ]
        if os.name == "nt":
            lines.append(
                f"Close any editor or shell open inside '{abs_path}' before removing it from its parent repository with `git worktree remove` or removing it yourself."
            )
        else:
            lines.append(
                "Remove it from its parent repository with `git worktree remove`, or remove the directory yourself after confirming nothing in it is needed."
            )
        return ("stale_worktree", lines)

    if git_path.is_dir():
        return ("live_repo", [
            f"Directory at {abs_path} is an existing git repo (has a `.git` directory).",
            "This is NOT a leftover. Refusing to overwrite.",
            "Pick a different name for your new repo, or move/rename the existing repo first.",
        ])

    try:
        entry_count = sum(1 for _ in project_path.iterdir())
    except OSError:
        entry_count = -1
    return ("unknown_dir", [
        f"Directory exists at {abs_path} with {entry_count} entries and no `.git` of any kind.",
        "Removing it is the operator's decision. Inspect the directory before removing it, or pick a different name.",
    ])


def validate_scaffold(project_path: Path) -> tuple[list[str], list[str]]:
    """Structural validation of a freshly scaffolded repo (#1575).

    Returns (blocking, advisory) lists of human-readable failure messages.

    Blocking = structural invalidity that must not ship: a config file that
    does not parse, or a requires-python that is not a valid PEP 440 specifier.
    Advisory = checks that could not be run fully (an optional validator's
    dependency is unavailable).

    Operates on local files only, so the caller can run it BEFORE creating any
    GitHub state -- a blocking failure then aborts with nothing to roll back.
    """
    blocking: list[str] = []
    advisory: list[str] = []

    # pyproject.toml: must parse, and [project].requires-python (if present)
    # must be a valid PEP 440 specifier -- the #1571 / #1573 failure class.
    pp = project_path / "pyproject.toml"
    if pp.exists():
        data = None
        try:
            data = tomllib.loads(pp.read_text(encoding="utf-8"))
        except (tomllib.TOMLDecodeError, OSError) as e:
            blocking.append(f"pyproject.toml does not parse: {e}")
        if data is not None:
            rp = data.get("project", {}).get("requires-python")
            if rp is not None:
                try:
                    from packaging.specifiers import (
                        InvalidSpecifier,
                        SpecifierSet,
                    )
                    try:
                        SpecifierSet(rp)
                    except InvalidSpecifier as e:
                        blocking.append(
                            f"[project].requires-python is not valid PEP 440: "
                            f"{rp!r} ({e})"
                        )
                except ImportError as e:
                    msg = (
                        f"packaging unavailable ({e}); cannot validate "
                        "[project].requires-python as PEP 440"
                    )
                    print(f"  ERROR: {msg}", file=sys.stderr)
                    blocking.append(msg)

    # .github/dependabot.yml: must be valid YAML (the #1334 file).
    db = project_path / ".github" / "dependabot.yml"
    if db.exists():
        try:
            import yaml
            try:
                yaml.safe_load(db.read_text(encoding="utf-8"))
            except yaml.YAMLError as e:
                blocking.append(f".github/dependabot.yml is not valid YAML: {e}")
        except ImportError as e:
            msg = f"PyYAML unavailable ({e}); cannot validate .github/dependabot.yml"
            print(f"  ERROR: {msg}", file=sys.stderr)
            blocking.append(msg)

    # JSON config files must parse.
    for rel in (".claude/project.json", ".claude/settings.json", ".unleashed.json"):
        f = project_path / rel
        if f.exists():
            try:
                json.loads(f.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError) as e:
                blocking.append(f"{rel} is not valid JSON: {e}")

    return blocking, advisory


def _origin_url_matches_repo(url: str, github_user: str, repo_name: str) -> bool:
    """True iff `url` points at github.com/{github_user}/{repo_name} (HTTPS or SSH)."""
    cleaned = url.strip().rstrip("/").removesuffix(".git")
    expected = f"{github_user}/{repo_name}".lower()
    lowered = cleaned.lower()
    for prefix in (
        "https://github.com/",
        "http://github.com/",
        "git@github.com:",
        "ssh://git@github.com/",
    ):
        if lowered.startswith(prefix):
            return lowered[len(prefix):] == expected
    return False


def _validate_resume_local_repo(
    project_path: Path, github_user: str, repo_name: str,
) -> str | None:
    """Validate that `project_path` is a safe local repository to `--resume`.

    Returns None when valid, or an explanatory refusal message when invalid.
    """
    if not project_path.exists():
        return f"target directory does not exist: {project_path}"
    if project_path.is_file():
        return f"target path is a regular file, not a repository: {project_path}"
    git_entry = project_path / ".git"
    if git_entry.is_file():
        return f"target path is a git worktree (`.git` is a file), not a primary checkout: {project_path}"
    if not git_entry.is_dir():
        return f"target directory has no `.git` directory: {project_path}"

    branch_res = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=str(project_path), capture_output=True, text=True,
        timeout=DEFAULT_COMMAND_TIMEOUT_SECONDS, stdin=subprocess.DEVNULL, check=False,
    )
    if branch_res.returncode != 0:
        detail = (branch_res.stderr or branch_res.stdout or "").strip()
        return (
            f"local repository has no initial commit on HEAD ({detail or 'unborn branch'}); "
            "cannot resume an incomplete local scaffold"
        )
    branch_name = branch_res.stdout.strip()
    if branch_name != "main":
        return (
            f"local repository is on branch '{branch_name}', expected 'main'; "
            "refusing to resume on a non-main branch"
        )

    remote_res = subprocess.run(
        ["git", "remote", "get-url", "origin"],
        cwd=str(project_path), capture_output=True, text=True,
        timeout=DEFAULT_COMMAND_TIMEOUT_SECONDS, stdin=subprocess.DEVNULL, check=False,
    )
    if remote_res.returncode == 0:
        remote_url = remote_res.stdout.strip()
        if not _origin_url_matches_repo(remote_url, github_user, repo_name):
            return (
                f"origin remote '{remote_url}' does not match "
                f"github.com/{github_user}/{repo_name}; refusing to resume against a different repo"
            )
    return None


def _http_call_with_retry(verb: str, url: str, **kwargs: Any) -> Any:
    """Call `requests.<verb>` with bounded retries on transient 5xx/429/network errors.

    Routes through module-level `requests.<verb>` so existing tests that stub
    `new_repo.requests.post` / `new_repo.requests.get` keep working untouched.
    On 5xx/429 exhaustion returns the last response so callers report its status.
    """
    call = getattr(requests, verb)
    last_resp: Any = None
    for attempt in range(len(_TRANSIENT_HTTP_RETRY_DELAYS_S) + 1):
        try:
            resp = call(url, **kwargs)
        except _REQUEST_EXCEPTION:
            if attempt >= len(_TRANSIENT_HTTP_RETRY_DELAYS_S):
                raise
            time.sleep(_TRANSIENT_HTTP_RETRY_DELAYS_S[attempt])
            continue
        last_resp = resp
        status = getattr(resp, "status_code", 0)
        if not (status >= 500 or status == 429) or attempt >= len(_TRANSIENT_HTTP_RETRY_DELAYS_S):
            return resp
        time.sleep(_TRANSIENT_HTTP_RETRY_DELAYS_S[attempt])
    return last_resp


def _create_repo(project_path: Path, args: argparse.Namespace, github_user: str) -> None:
    """Internal repo creation (or `--resume` convergence) logic, separated for error handling."""
    resume = getattr(args, "resume", False) is True

    if resume:
        resume_err = _validate_resume_local_repo(project_path, github_user, args.name)
        if resume_err is not None:
            print("\n" + "=" * 60)
            print("[PRE-FLIGHT] Refusing to --resume: local repository check failed")
            print("=" * 60)
            print(f"Path:   {project_path}")
            print(f"Reason: {resume_err}")
            print()
            print("No local files modified, no GitHub state changed.")
            print(f"ERROR: cannot --resume {args.name}: {resume_err}", file=sys.stderr)
            alert_operator(
                what=f"pre-flight --resume validation for {args.name}",
                where="tools/new_repo.py, _create_repo",
                cause=resume_err,
                consequence="refused to resume; no local or GitHub state changed",
                repo=args.name,
            )
            sys.exit(1)
        print("\nResuming from existing local repository (Steps 1-12 skipped; local files untouched).")
        python_ok = True
    else:
        # Pre-flight: refuse to proceed if anything already exists at project_path.
        # No GitHub state should be created when there's a local collision; the
        # user resolves it and re-runs. Covers the #935 stale-worktree case
        # plus typos and accidental name reuse.
        if project_path.exists():
            kind, recovery_lines = _diagnose_existing_path(project_path)
            print("\n" + "=" * 60)
            print("[PRE-FLIGHT] Refusing to proceed: target path already exists")
            print("=" * 60)
            print(f"Path: {project_path}")
            print(f"Kind: {kind}")
            for line in recovery_lines:
                print(f"  {line}")
            print()
            print("No local files written, no GitHub repo created. Resolve the collision and re-run.")
            print(
                f"ERROR: target path already exists ({kind}): {project_path}",
                file=sys.stderr,
            )
            alert_operator(
                what=f"pre-flight target path for {args.name}",
                where="tools/new_repo.py, _create_repo",
                cause=f"target path already exists ({kind}): {project_path}",
                consequence="refused to scaffold; no local files written and no GitHub repo created",
                repo=args.name,
            )
            sys.exit(1)

        # Pre-flight: refuse to proceed if the GitHub repo already exists (#1805).
        # This must run BEFORE the scaffold. Detecting the collision later (at the
        # create call, which 422s) is too late: by then a fresh initial commit
        # exists locally, its history is unrelated to the live remote, the push is
        # rejected, and every downstream step gated on that push -- workflow
        # upload, repo settings, Dependabot, the post-create hooks -- silently skips. The
        # visible symptom is a missing second pinentry prompt, which reads as a
        # broken security flow when the real fault is scaffolding over a live repo.
        if not args.no_github:
            try:
                existing = check_remote_repo_exists(github_user, args.name)
            except RuntimeError as e:
                print("\n" + "=" * 60)
                print("[PRE-FLIGHT] Cannot determine whether the GitHub repo exists")
                print("=" * 60)
                print(f"Repo:   {github_user}/{args.name}")
                print(f"Reason: {e}")
                print()
                print("Refusing to scaffold on an unverified name. Fix the cause")
                print("(`gh auth status`, network) and re-run, or pass --no-github")
                print("to scaffold locally only.")
                print()
                print("No local files written, no GitHub state changed.")
                msg = f"Cannot determine whether {github_user}/{args.name} exists: {e}"
                print(f"ERROR: {msg}", file=sys.stderr)
                alert_operator(
                    what=f"pre-flight remote existence check for {github_user}/{args.name}",
                    where="tools/new_repo.py, _create_repo",
                    cause=msg,
                    consequence="refused to scaffold on unverified repository name",
                    repo=f"{github_user}/{args.name}",
                )
                sys.exit(1)

            if existing is not None:
                created = str(existing.get("created_at", "unknown"))[:10]
                print("\n" + "=" * 60)
                print("[PRE-FLIGHT] Refusing to proceed: GitHub repo already exists")
                print("=" * 60)
                print(f"Repo:    {existing.get('html_url', f'{github_user}/{args.name}')}")
                print(f"Created: {created}")
                print(f"Private: {existing.get('private', 'unknown')}")
                print()
                print("Scaffolding now would build a fresh initial commit whose history")
                print("is unrelated to that repo. The push would be rejected, and every")
                print("step gated on a successful push would be skipped -- leaving a")
                print("local directory that can never push.")
                print()
                print("Clone the existing repo instead:")
                print(f"  gh repo clone {github_user}/{args.name}")
                print()
                print("No local files written, no GitHub state changed.")
                sys.exit(1)

        # Step 1: Create directory
        print("\n1. Creating directory...")
        project_path.mkdir(parents=True)
        print(f"  Created: {project_path}")

        # Step 2: Initialize git
        print("\n2. Initializing git...")
        # Name the branch: every later step pushes and protects main. Git for
        # Windows sets init.defaultBranch=main; Ubuntu's git does not, and a bare
        # init there made master, so the push failed (#4185). Empty --template=
        # avoids copying unused sample hooks into .git/hooks.
        run_command(["git", "init", "--template=", "--initial-branch=main"], cwd=project_path)
        run_command(["git", "config", "pull.rebase", "true"], cwd=project_path)
        print("  Initialized git repository (pull.rebase=true)")

        # Step 3: Create directory structure
        print("\n3. Creating directory structure...")
        dirs = create_directory_structure(project_path)
        print(f"  Created {len(dirs)} directories")

        # Step 4: Create .claude/project.json
        print("\n4. Creating .claude/project.json...")
        create_project_json(project_path, args.name, github_user)
        print("  Created project.json")

        # Step 5: Create .claude/settings.json. Every security hook is registered
        # centrally by the machine-wide managed settings, so the repo gets no hook
        # of its own (#4137); the old step 5b, which copied one, is gone.
        print("\n5. Creating .claude/settings.json...")
        settings_outcome = create_settings_json(project_path)
        if settings_outcome == "replaced-unparseable":
            raise RuntimeError(
                f"existing .claude/settings.json in {project_path} was unparseable JSON; "
                "backed up and stopped repository creation"
            )
        print("  Created settings.json (security hooks are registered centrally)")

        # Step 6: Create CLAUDE.md
        print("\n6. Creating CLAUDE.md...")
        create_claude_md(project_path, args.name, github_user, args.project_type)
        print("  Created CLAUDE.md")

        # Step 8: Create README.md
        print("\n8. Creating README.md...")
        create_readme(project_path, args.name, license_id=args.license, lang=args.lang)
        print("  Created README.md")

        # Step 9: Create LICENSE
        print("\n9. Creating LICENSE...")
        if args.license == "mit":
            create_mit_license(project_path, github_user)
            print("  Created LICENSE (MIT)")
        else:
            create_license(project_path, github_user)
            print("  Created LICENSE (PolyForm Noncommercial 1.0.0)")

        # Step 10: Create .gitignore
        print("\n10. Creating .gitignore...")
        create_gitignore(project_path)
        print("  Created .gitignore")

        # Step 11: Create file inventory (required per 0009 standard)
        print("\n11. Creating docs/00003-file-inventory.md...")
        create_file_inventory(project_path, args.name, license_id=args.license)
        print("  Created file inventory")

        # Step 11a: Create the two non-ephemeral data directories (#1563, #2485).
        # data-g/ is the durable, committed one; data-dl/ is where downloaded bulk
        # goes so it stops landing in data-g/. Each README carries the full
        # three-way table, because a README that only describes its own directory
        # does not help someone deciding which directory to use.
        print("\n11a. Creating data-g/ and data-dl/ (three-way data convention)...")
        create_data_g_readme(project_path)
        print("  Created data-g/README.md and data-dl/README.md")

        # Step 11b: Create .unleashed.json (wrapper configuration)
        print("\n11b. Creating .unleashed.json...")
        create_unleashed_json(project_path)
        print("  Created .unleashed.json (no claude block -- #1727/#1732)")

        # Step 11b2: Bootstrap Python project (#1058) — pyproject.toml,
        # pytest, pytest-cov, conftest.py. Required for AZ implementation
        # workflow's red/green TDD phases. Skippable via --lang none.
        # PyPI publishing scaffold (#1074) is OPT-IN via --pypi (#1269 --
        # inverted from earlier opt-out via --no-pypi).
        python_ok = True
        enable_pypi = (args.lang == "python") and args.pypi
        if args.lang == "python":
            if enable_pypi:
                print("\n11b2. Bootstrapping Python project (poetry init + pytest + PyPI scaffold)...")
            else:
                print("\n11b2. Bootstrapping Python project (poetry init + pytest)...")
            python_ok = create_python_project(
                project_path,
                args.name,
                args.license,
                enable_pypi=enable_pypi,
                github_user=github_user,
            )
            if python_ok:
                tail = " + src/{m}/__main__:main + URLs".format(
                    m=args.name.lower().replace("-", "_"),
                ) if enable_pypi else ""
                print("  Created pyproject.toml, poetry.lock, dev deps "
                      "(pytest, pytest-cov), tests/conftest.py" + tail)
            else:
                print(
                    "  ERROR: Python bootstrap incomplete (poetry init/add failed). "
                    "Stopping before any GitHub repository is created.",
                    file=sys.stderr,
                )
                print("  ERROR: Python bootstrap incomplete. Run manually:")
                print(f"    cd {project_path}")
                print("    poetry init --no-interaction")
                print("    poetry add --group dev pytest pytest-cov")
        else:
            print("\n11b2. SKIPPED Python bootstrap (--lang none)")

        # Step 11c: Create GitHub Actions workflows (PyPI release only; #4719)
        print("\n11c. Creating GitHub Actions workflows...")
        create_github_workflows(project_path, enable_pypi=enable_pypi)
        if enable_pypi:
            print("  Created release.yml (PyPI publish on tag)")
        else:
            print("  No workflow files (PyPI publishing is off)")

        # Step 11c2: Create .github/dependabot.yml (#1334). Step 20 enables
        # Dependabot at the API level (alerts + security updates); without this
        # file no *version-update* PRs ever fire. Runs after the Python bootstrap
        # so pyproject.toml is present for ecosystem detection. Lands in the
        # initial commit (not under .github/workflows/, so no workflow scope).
        print("\n11c2. Creating .github/dependabot.yml...")
        db_private = not args.public
        db_ecos = create_dependabot_config(project_path, private=db_private)
        print(
            f"  Created dependabot.yml ({dependabot_lane(db_private)}; "
            f"ecosystems: {', '.join(db_ecos)})"
        )

        # Step 12: Initial commit — non-workflow files only.
        # Workflow files (.github/workflows/*) require the `workflow` scope on
        # push, which fine-grained PATs lack. Instead of requiring env-scoped
        # classic PAT for the initial push, we commit non-workflow files here,
        # push via normal git, then upload workflows via Contents API using an
        # in-process classic PAT (ADR-0216, #1000).
        print("\n12. Creating initial commit (non-workflow files)...")
        run_command(
            ["git", "add", "--", ".", ":!.github/workflows"],
            cwd=project_path,
        )
        run_command(
            ["git", "commit", "-m", "chore: initialize project with AssemblyZero"],
            cwd=project_path,
        )
        print("  Created initial commit (workflows deferred — go via Contents API)")

        # Step 12b: If skipping GitHub, commit workflows locally as a second
        # commit so the local repo is complete. With GitHub in play, workflow
        # files stay untracked locally until `git pull` brings them back after
        # the Contents API upload (step 16 below). A repository with no workflow
        # file (#4719: PyPI off) has nothing to add, and `git add` of a missing
        # path would fail the run.
        workflows_dir = project_path / ".github" / "workflows"
        has_workflows = workflows_dir.is_dir() and any(
            p.is_file() for p in workflows_dir.iterdir()
        )
        if args.no_github and has_workflows:
            run_command(["git", "add", ".github/workflows"], cwd=project_path)
            run_command(
                ["git", "commit", "-m", "chore: add GitHub Actions workflows"],
                cwd=project_path,
            )
            print("  Created workflow commit (local-only mode)")

    github_created = False
    push_succeeded = False
    workflows_deployed = False
    repo_settings_ok = False
    protection_ok = False
    labels_counts: tuple[int, int] | None = None
    dependabot_ok = False
    dependabot_error: str | None = None
    # Why the classic-PAT session never opened, when it did not (#4136). Set,
    # it replaces the push-failure advice, whose causes were not the cause.
    pat_failure: str | None = None
    # Unexpected exception raised inside the opened session body (#4805).
    body_exception: str | None = None
    hook_results: list[tuple[Path, str]] = []
    # The hook list the run looked for and did not find, when it did not (#4186).
    hook_list_missing: Path | None = None
    gh_checks_passed = 0
    gh_checks_total = 0
    # Operator-declined GitHub-side checks: outside the count, named on the
    # count line (#4785).
    gh_checks_declined = 0
    # The pr-sentinel check's (outcome, message); None when it never ran.
    pr_sentinel_result: tuple[str, str] | None = None

    # Local post-setup verification (no PAT required, runs BEFORE the
    # GitHub-side elevated batch so scaffold problems surface before any
    # pinentry prompt).
    print("\n" + "=" * 60)
    print("POST-SETUP VERIFICATION (local)")
    print("=" * 60)

    checks_passed = 0
    checks_total = 0

    # Verify .gitignore has security patterns
    checks_total += 1
    gitignore = project_path / ".gitignore"
    if gitignore.exists():
        gi_content = gitignore.read_text(encoding="utf-8")
        missing = [p for p in [".env", "*.pem", "*.key", ".dev.vars"]
                   if p not in gi_content]
        if not missing:
            print("  [PASS] .gitignore security patterns present")
            checks_passed += 1
        else:
            print(f"  [FAIL] .gitignore missing patterns: {missing}")
    else:
        print("  [FAIL] .gitignore not found!")

    # Verify .gitignore has agent-parked-file patterns (#1425)
    checks_total += 1
    if gitignore.exists():
        gi_content = gitignore.read_text(encoding="utf-8")
        parked_missing = [p for p in ["*.bak", "*.parked-*"]
                          if p not in gi_content]
        if not parked_missing:
            print("  [PASS] .gitignore agent-parked-file patterns present")
            checks_passed += 1
        else:
            print(f"  [FAIL] .gitignore missing agent-parked patterns: {parked_missing}")

    # Verify .github/dependabot.yml present with version-update config (#1334)
    checks_total += 1
    dependabot_yml = project_path / ".github" / "dependabot.yml"
    if dependabot_yml.exists() and "package-ecosystem" in dependabot_yml.read_text(encoding="utf-8"):
        print("  [PASS] .github/dependabot.yml present (version updates)")
        checks_passed += 1
    else:
        print("  [FAIL] .github/dependabot.yml missing or has no ecosystems")

    # Verify data-g/ tracked-data directory present with README (#1563)
    checks_total += 1
    data_g_readme = project_path / "data-g" / "README.md"
    if data_g_readme.exists():
        print("  [PASS] data-g/ present (git-tracked data convention)")
        checks_passed += 1
    else:
        print("  [FAIL] data-g/README.md missing")

    # Verify data-dl/ present AND actually ignored, including its canonical
    # subdirectories (audio/, transcripts/, reference/), while README.md and
    # .gitkeep files remain tracked (#2485, #5157).
    checks_total += 1
    data_dl_readme = project_path / "data-dl" / "README.md"
    dl_ok = False
    dl_error: str | None = None
    if data_dl_readme.exists():
        probe_rels = ["data-dl/.ignore-probe"]
        tracked_rels = ["data-dl/README.md"]
        for subdir in ("audio", "transcripts", "reference"):
            if (project_path / "data-dl" / subdir).is_dir():
                probe_rels.append(f"data-dl/{subdir}/.ignore-probe")
                tracked_rels.append(f"data-dl/{subdir}/.gitkeep")
        dl_ok = True
        for rel in probe_rels:
            probe = project_path / rel
            try:
                probe.write_text("", encoding="utf-8")
                probe_res = subprocess.run(
                    ["git", "check-ignore", "-q", rel],
                    cwd=project_path, capture_output=True, text=True, check=False,
                    timeout=DEFAULT_COMMAND_TIMEOUT_SECONDS, stdin=subprocess.DEVNULL,
                )
                if probe_res.returncode not in (0, 1):
                    detail = (probe_res.stderr or probe_res.stdout or "").strip()
                    dl_error = (
                        f"git check-ignore failed on {rel} "
                        f"(exit {probe_res.returncode}): {detail}"
                    )
                    print(f"  ERROR: {dl_error}", file=sys.stderr)
                    dl_ok = False
                    break
                if probe_res.returncode != 0:
                    dl_ok = False
                    break
            finally:
                if probe.exists():
                    probe.unlink()
        if dl_ok and dl_error is None:
            for rel in tracked_rels:
                keep_res = subprocess.run(
                    ["git", "check-ignore", "-q", rel],
                    cwd=project_path, capture_output=True, text=True, check=False,
                    timeout=DEFAULT_COMMAND_TIMEOUT_SECONDS, stdin=subprocess.DEVNULL,
                )
                if keep_res.returncode not in (0, 1):
                    detail = (keep_res.stderr or keep_res.stdout or "").strip()
                    dl_error = (
                        f"git check-ignore failed on {rel} "
                        f"(exit {keep_res.returncode}): {detail}"
                    )
                    print(f"  ERROR: {dl_error}", file=sys.stderr)
                    dl_ok = False
                    break
                if keep_res.returncode != 1:
                    dl_ok = False
                    break
    if dl_ok:
        print("  [PASS] data-dl/ (and audio/transcripts/reference) ignored; README and .gitkeep tracked")
        checks_passed += 1
    elif not data_dl_readme.exists():
        print("  [FAIL] data-dl/README.md missing")
    elif dl_error:
        print(f"  [FAIL] data-dl/ ignore verification errored: {dl_error}")
    else:
        print("  [FAIL] data-dl/ ignore rule wrong (contents must be ignored, README/.gitkeep must not)")

    # Verify settings.json registers no repo-local guard (#4137): a registered
    # hook whose script is missing refuses every file tool in the repo (#3684).
    checks_total += 1
    settings_file = project_path / ".claude" / "settings.json"
    if not settings_file.exists():
        print("  [FAIL] .claude/settings.json missing")
    elif _STALE_GUARD_SUFFIX in settings_file.read_text(encoding="utf-8"):
        print("  [FAIL] settings.json registers the repo-local secret-file guard")
    else:
        print("  [PASS] settings.json registers no repo-local hook")
        checks_passed += 1

    print(f"\nLocal verification: {checks_passed}/{checks_total} checks passed")

    if checks_passed < checks_total:
        print(
            f"\nERROR: Local verification failed ({checks_passed}/{checks_total} checks passed).",
            file=sys.stderr,
        )

    # Scaffold validation gate (#1575, #4083). Structural validity is checked on local
    # files BEFORE any GitHub state exists, so a malformed scaffold or an unavailable
    # validator aborts with nothing to roll back.
    print("\n" + "=" * 60)
    print("SCAFFOLD VALIDATION GATE")
    print("=" * 60)
    gate_blocking, gate_advisory = validate_scaffold(project_path)
    gate_failures = list(gate_blocking) + [
        f"validation could not run: {msg}" for msg in gate_advisory
    ]
    if gate_failures:
        print("\n  ERROR: scaffold validation gate failed:", file=sys.stderr)
        for msg in gate_failures:
            print(f"    [FAIL] {msg}", file=sys.stderr)
        print(
            "\n  ERROR: Aborting BEFORE any GitHub repo is created. Nothing was pushed.",
            file=sys.stderr,
        )
        print(f"  Local scaffold left for inspection at: {project_path}", file=sys.stderr)
        print(
            "  Fix the scaffolder defect, delete that directory, then re-run.",
            file=sys.stderr,
        )
        alert_operator(
            what=f"validate scaffold for {args.name}",
            where="tools/new_repo.py, _create_repo",
            cause="; ".join(gate_failures),
            consequence="aborted before any GitHub repository was created",
            repo=args.name,
        )
        sys.exit(1)
    print("  [PASS] Scaffold structurally valid.")

    if not args.no_github and (checks_passed < checks_total or not python_ok):
        print(
            "\nERROR: Aborting BEFORE any GitHub repo is created because local "
            "verification or Python bootstrap failed.",
            file=sys.stderr,
        )
        failed = _emit_summary_and_failed(
            args=args,
            project_path=project_path,
            github_user=github_user,
            checks_passed=checks_passed,
            checks_total=checks_total,
            python_ok=python_ok,
            github_created=github_created,
            push_succeeded=push_succeeded,
            workflows_deployed=workflows_deployed,
            repo_settings_ok=repo_settings_ok,
            protection_ok=protection_ok,
            labels_counts=labels_counts,
            dependabot_ok=dependabot_ok,
            dependabot_error=dependabot_error,
            hook_results=hook_results,
            hook_list_missing=hook_list_missing,
            pr_sentinel_result=pr_sentinel_result,
            gh_checks_passed=gh_checks_passed,
            gh_checks_total=gh_checks_total,
            gh_checks_declined=gh_checks_declined,
            pat_failure=pat_failure,
            body_exception=body_exception,
        )
        alert_operator(
            what=f"new repository {args.name}",
            where="tools/new_repo.py, _create_repo",
            cause=f"local scaffold failed before GitHub creation: {', '.join(failed)}",
            consequence=f"stopped before creating GitHub repo; failed: {', '.join(failed)}",
            repo=args.name,
        )
        sys.exit(1)

    if not args.no_github:
        # Closes #1533: the GitHub repo name preserves the operator's input
        # case verbatim. Prior code unconditionally lowercased here, which
        # produced `martymcenroe/chiron` from `Chiron` input. GitHub's REST
        # API is case-insensitive for lookup and case-preserved for display,
        # so passing the verbatim case is correct in both directions.
        # (The Python package name at line ~1252 stays lowercased — that is
        # the separate PEP 503 packaging convention, not GitHub-side.)

        print("\n" + "=" * 60)
        print("GITHUB REMOTE (single classic-PAT session per ADR-0216)")
        print("=" * 60)
        print("\n  All elevated operations -- repo create, workflow upload,")
        print("  repo settings, branch protection, Dependabot, hooks, and")
        print("  GitHub-side verification -- run inside ONE classic_pat_session().")
        print("  The PAT lives only in this Python process's heap and is removed")
        print("  programmatically when the block exits. No env vars, no")
        print("  subprocess argv. (#1268)")

        # Every passphrase the run will ask for, listed before the first
        # (#4786). The hooks load here, once, so each hook's PASSPHRASES is
        # read from the module the hook stage runs. A missing list is not
        # "no hooks" (#4186); the hook stage fails it. Read at call time,
        # never the parameter's import-time default.
        hook_list = DEFAULT_POST_CREATE_HOOKS
        loaded_hooks = (
            load_post_create_hooks(read_post_create_hooks(hook_list))
            if hook_list.exists() else None
        )
        sentinel_bundle = Path(
            args.sentinel_app_gpg or DEFAULT_PR_SENTINEL_APP_GPG
        )
        print(passphrase_block(
            DEFAULT_PAT_PATH, hook_list, loaded_hooks, sentinel_bundle,
        ) + "\n")

        session_opened = False
        try:
            with classic_pat_session(DEFAULT_PAT_PATH) as pat:
                session_opened = True
                _api_headers = {
                    "Authorization": f"token {pat}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                }

                # Step 13: Create (or verify on --resume) the GitHub repo via REST API.
                # Replaces `gh repo create --source . --push` which fails for
                # fine-grained PATs that lack Administration: write (per
                # ADR-0216 the fine-grained PAT is intentionally lean; admin
                # operations use the in-process classic PAT). (#1268)
                remote_ahead_of_head = False
                if resume:
                    print(f"\n13. Checking GitHub repository ({args.name})...")
                    existing_resp = _http_call_with_retry(
                        "get",
                        f"https://api.github.com/repos/{github_user}/{args.name}",
                        headers=_api_headers,
                        timeout=30,
                    )
                    if existing_resp.status_code == 200:
                        print(f"  Already exists: https://github.com/{github_user}/{args.name} (resuming)")
                        github_created = True
                    elif existing_resp.status_code == 404:
                        print(f"  Not found on GitHub; creating {github_user}/{args.name}...")
                        create_resp = _http_call_with_retry(
                            "post",
                            "https://api.github.com/user/repos",
                            headers=_api_headers,
                            json={
                                "name": args.name,
                                "private": not args.public,
                                "description": f"{args.name} project",
                            },
                            timeout=30,
                        )
                        if create_resp.status_code == 201:
                            print(f"  Created: https://github.com/{github_user}/{args.name}")
                            github_created = True
                        else:
                            msg = (
                                f"POST /user/repos returned HTTP {create_resp.status_code}: "
                                f"{create_resp.text[:400]}"
                            )
                            print(f"  ERROR: {msg}", file=sys.stderr)
                            raise RuntimeError(msg)
                    else:
                        msg = (
                            f"GET /repos/{github_user}/{args.name} returned "
                            f"HTTP {existing_resp.status_code}: {existing_resp.text[:300]}"
                        )
                        print(f"  ERROR: {msg}", file=sys.stderr)
                        raise RuntimeError(msg)
                else:
                    print(f"\n13. Creating GitHub repository ({args.name})...")
                    create_resp = _http_call_with_retry(
                        "post",
                        "https://api.github.com/user/repos",
                        headers=_api_headers,
                        json={
                            "name": args.name,
                            "private": not args.public,
                            "description": f"{args.name} project",
                        },
                        timeout=30,
                    )
                    if create_resp.status_code == 201:
                        print(f"  Created: https://github.com/{github_user}/{args.name}")
                        github_created = True
                    elif create_resp.status_code == 422:
                        # 422 typically means "name already exists" -- check
                        # whether it's THIS user's repo (e.g. retry after 5xx) before failing.
                        check_resp = _http_call_with_retry(
                            "get",
                            f"https://api.github.com/repos/{github_user}/{args.name}",
                            headers=_api_headers,
                            timeout=30,
                        )
                        if check_resp.status_code == 200:
                            print(f"  Already exists: https://github.com/{github_user}/{args.name}")
                            print("  Proceeding in rerun mode against existing repo.")
                            github_created = True
                        else:
                            msg = (
                                "422 from POST /user/repos but repository not found: "
                                f"{create_resp.text[:300]}"
                            )
                            print(f"  ERROR: {msg}", file=sys.stderr)
                            raise RuntimeError(msg)
                    else:
                        msg = (
                            f"POST /user/repos returned HTTP {create_resp.status_code}: "
                            f"{create_resp.text[:400]}"
                        )
                        print(f"  ERROR: {msg}", file=sys.stderr)
                        raise RuntimeError(msg)

                # Step 13b: Set remote + push the initial (non-workflow) commit.
                # The initial commit excludes .github/workflows (step 12), so
                # this push goes through git's credential helper (typically
                # `gh` with the fine-grained PAT) and works WITHOUT needing
                # the workflow scope.
                if github_created:
                    print("\n13b. Setting remote and pushing initial commit...")
                    remote_check = subprocess.run(
                        ["git", "remote", "get-url", "origin"],
                        cwd=str(project_path),
                        capture_output=True, text=True, stdin=subprocess.DEVNULL,
                        check=False,
                    )
                    if remote_check.returncode != 0:
                        try:
                            run_command(
                                ["git", "remote", "add", "origin",
                                 f"https://github.com/{github_user}/{args.name}.git"],
                                cwd=project_path,
                            )
                        except Exception as e:
                            msg = f"git remote add origin failed: {e}"
                            print(f"  ERROR: {msg}", file=sys.stderr)
                            raise RuntimeError(msg) from e
                    need_push = True
                    if resume:
                        subprocess.run(
                            ["git", "fetch", "origin", "main"],
                            cwd=str(project_path), capture_output=True, text=True,
                            timeout=60, stdin=subprocess.DEVNULL, check=False,
                        )
                        has_remote_main = subprocess.run(
                            ["git", "rev-parse", "--verify", "origin/main"],
                            cwd=str(project_path), capture_output=True, text=True,
                            timeout=DEFAULT_COMMAND_TIMEOUT_SECONDS,
                            stdin=subprocess.DEVNULL, check=False,
                        ).returncode == 0
                        if has_remote_main:
                            head_in_remote = subprocess.run(
                                ["git", "merge-base", "--is-ancestor", "HEAD", "origin/main"],
                                cwd=str(project_path), capture_output=True, text=True,
                                timeout=DEFAULT_COMMAND_TIMEOUT_SECONDS,
                                stdin=subprocess.DEVNULL, check=False,
                            ).returncode == 0
                            if head_in_remote:
                                need_push = False
                                push_succeeded = True
                                ahead_res = subprocess.run(
                                    ["git", "rev-list", "--count", "HEAD..origin/main"],
                                    cwd=str(project_path), capture_output=True, text=True,
                                    timeout=DEFAULT_COMMAND_TIMEOUT_SECONDS,
                                    stdin=subprocess.DEVNULL, check=False,
                                )
                                ahead_txt = (ahead_res.stdout or "0").strip()
                                remote_ahead_of_head = ahead_txt.isdigit() and int(ahead_txt) > 0
                                print("  Remote main already contains local HEAD (push up to date).")
                            else:
                                remote_in_head = subprocess.run(
                                    ["git", "merge-base", "--is-ancestor", "origin/main", "HEAD"],
                                    cwd=str(project_path), capture_output=True, text=True,
                                    timeout=DEFAULT_COMMAND_TIMEOUT_SECONDS,
                                    stdin=subprocess.DEVNULL, check=False,
                                ).returncode == 0
                                if not remote_in_head:
                                    msg = (
                                        "local main and origin/main have unrelated histories; "
                                        "refusing to push or modify remote repository"
                                    )
                                    print(f"  ERROR: {msg}", file=sys.stderr)
                                    raise RuntimeError(msg)
                    if need_push:
                        try:
                            run_command(
                                ["git", "push", "-u", "origin", "main"],
                                cwd=project_path,
                            )
                            push_succeeded = True
                            print("  Pushed initial commit (workflows uploaded separately via Contents API).")
                        except Exception as e:
                            msg = f"git push -u origin main failed: {e}"
                            print(f"  ERROR: {msg}", file=sys.stderr)
                            print("  Diagnose: `gh auth status` + `git remote -v`.", file=sys.stderr)
                            print(
                                "  Note: a plain second run of new_repo.py without --resume stops "
                                "on the existing local directory and GitHub repo (it does not resume); "
                                "fix the cause and re-run with `--resume`, or push manually with "
                                "`git push -u origin main`.",
                                file=sys.stderr,
                            )
                            raise RuntimeError(msg) from e

                # Step 14: Star the repo (uses pat via REST with retry, #5155).
                if github_created:
                    print("\n14. Starring repository...")
                    star_resp = _request_with_retry(
                        "PUT",
                        f"{_GH_API}/user/starred/{github_user}/{args.name}",
                        pat,
                    )
                    if star_resp.status_code in (204, 304):
                        print("  Starred repository")
                    else:
                        msg = (
                            f"starring repository failed: HTTP {star_resp.status_code} — "
                            f"{star_resp.text[:200]}"
                        )
                        print(f"  ERROR: {msg}", file=sys.stderr)
                        raise RuntimeError(msg)

                # Step 15: Upload workflow files via Contents API.
                if github_created and push_succeeded:
                    print("\n15. Uploading workflow files via Contents API...")
                    if resume:
                        success, count = _deploy_workflows_via_contents_api(
                            project_path, github_user, args.name, pat, skip_existing=True,
                        )
                    else:
                        success, count = _deploy_workflows_via_contents_api(
                            project_path, github_user, args.name, pat,
                        )
                    if success:
                        workflows_deployed = True
                        if count > 0:
                            print(f"  Uploaded {count} workflow file(s) to main")
                        else:
                            print("  No workflow files to upload (skipped)")
                    else:
                        msg = "workflow upload via Contents API failed"
                        print(f"  ERROR: {msg}", file=sys.stderr)
                        raise RuntimeError(msg)

                    # Step 16: Sync local repo with the Contents API commits.
                    # Fetch first, move untracked workflows aside, restore on fail (#4083).
                    if workflows_deployed and (count > 0 or (resume and remote_ahead_of_head)):
                        print("\n16. Syncing local repo with remote workflow commits...")
                        fetch = subprocess.run(
                            ["git", "fetch", "origin", "main"],
                            cwd=str(project_path), capture_output=True, text=True,
                            timeout=60, stdin=subprocess.DEVNULL, check=False,
                        )
                        if fetch.returncode != 0:
                            detail = (fetch.stderr or fetch.stdout or f"exit {fetch.returncode}").strip()
                            msg = f"git fetch origin main failed before workflow sync: {detail}"
                            print(f"  ERROR: {msg}", file=sys.stderr)
                            raise RuntimeError(msg)
                        workflows_dir = project_path / ".github" / "workflows"
                        staging_dir = project_path / ".github" / ".workflows-pre-pull"
                        moved_aside = False
                        if workflows_dir.exists():
                            tracked_wf = subprocess.run(
                                ["git", "ls-files", "--", ".github/workflows"],
                                cwd=str(project_path), capture_output=True, text=True,
                                timeout=DEFAULT_COMMAND_TIMEOUT_SECONDS,
                                stdin=subprocess.DEVNULL, check=False,
                            )
                            if tracked_wf.returncode == 0 and not tracked_wf.stdout.strip():
                                workflows_dir.rename(staging_dir)
                                moved_aside = True
                        pull = subprocess.run(
                            ["git", "pull", "--rebase", "origin", "main"],
                            cwd=str(project_path), capture_output=True, text=True,
                            timeout=60, stdin=subprocess.DEVNULL, check=False,
                        )
                        if pull.returncode == 0:
                            if moved_aside and staging_dir.exists():
                                for stale in sorted(staging_dir.iterdir()):
                                    stale.unlink()
                                staging_dir.rmdir()
                            print("  Synced -- local is now at remote HEAD with workflows tracked.")
                        else:
                            if moved_aside and staging_dir.exists() and not workflows_dir.exists():
                                staging_dir.rename(workflows_dir)
                            detail = (pull.stderr or pull.stdout or f"exit {pull.returncode}").strip()
                            msg = f"git pull --rebase origin main failed: {detail}"
                            print(f"  ERROR: {msg}", file=sys.stderr)
                            raise RuntimeError(msg)

                    # Step 17: Configure repo settings.
                    print("\n17. Configuring repo settings...")
                    if configure_repo_settings(github_user, args.name, pat):
                        print("  Repo settings configured:")
                        print("    - Wiki: disabled")
                        print("    - Projects: disabled")
                        print("    - Merge strategy: squash only")
                        print("    - Delete branch on merge: enabled")
                        repo_settings_ok = True
                    else:
                        msg = "could not configure repo settings"
                        print(f"  ERROR: {msg}", file=sys.stderr)
                        raise RuntimeError(msg)

                    # Step 18: Configure branch protection.
                    print("\n18. Configuring branch protection...")
                    if configure_branch_protection(github_user, args.name, pat):
                        print("  Branch protection configured:")
                        print("    - Force push: blocked")
                        print("    - Deletion: blocked")
                        print("    - enforce_admins: enabled")
                        print("    - Required reviews: 1 (Cerberus auto-approves)")
                        print("    - Required check: pr-sentinel / issue-reference")
                        print("    - strict: false")
                        protection_ok = True
                    else:
                        msg = "could not configure branch protection"
                        print(f"  ERROR: {msg}", file=sys.stderr)
                        raise RuntimeError(msg)

                    # Step 19: Create canonical AZ workflow labels (#1061, #5155).
                    print("\n19. Creating canonical labels...")
                    created, total = create_canonical_labels(
                        github_user, args.name, pat
                    )
                    labels_counts = (created, total)
                    print(f"  {created}/{total} labels created or updated "
                          f"({', '.join(n for n, _, _ in _CANONICAL_LABELS)})")
                    if created < total:
                        msg = f"only {created}/{total} canonical labels created"
                        print(f"  ERROR: {msg}", file=sys.stderr)
                        raise RuntimeError(msg)

                    # Step 20: Enable Dependabot (#1331).
                    # Private repos default to Dependabot DISABLED at the
                    # repo settings level. Without this step, .github/
                    # dependabot.yml is inert -- no PRs emit, wedge starves.
                    # Confirmed defect 2026-05-26 on a private fixture repo.
                    print("\n20. Enabling Dependabot (security updates, alerts, "
                          "automated fixes)...")
                    db_result = enable_dependabot_for_repo(
                        github_user, args.name, pat, apply=True,
                    )
                    for endpoint, status in db_result.actions.items():
                        print(f"  {endpoint}: {status}")
                    dependabot_ok = bool(db_result.ok)
                    if not dependabot_ok:
                        bad_eps = [
                            f"{ep}: {st}"
                            for ep, st in db_result.actions.items()
                            if str(st).lower().startswith(("error", "fail"))
                        ]
                        dependabot_error = "; ".join(bad_eps) or "enablement errors"
                        msg = (
                            f"Dependabot enablement failed ({dependabot_error}). "
                            "Re-run `tools/enable_dependabot.py --repo "
                            f"{github_user}/{args.name} --apply` after diagnosing."
                        )
                        print(f"  ERROR: {msg}", file=sys.stderr)
                        raise RuntimeError(msg)

                # Post-create hooks (#3588). Same with-block, so they share
                # `pat` in-process; a hook that needs its own secret decrypts
                # it with its own pinentry prompt.
                if github_created and push_succeeded:
                    print("\n" + "=" * 60)
                    print("POST-CREATE HOOKS")
                    print("=" * 60)
                    # A missing list is not "no hooks" (#4186): it lives under
                    # each side's own home, and a run from the side without
                    # one skipped every hook while printing [SUCCESS]. The
                    # hooks were loaded before the first prompt (#4786).
                    if loaded_hooks is None:
                        hook_list_missing = hook_list
                        print(f"  FAILED: no post-create hook list at {hook_list}. "
                              "Create it; an empty file runs no hooks on "
                              "purpose (#4186).")
                    else:
                        if not loaded_hooks:
                            print(f"  None listed in {hook_list}.")
                        hook_results = run_post_create_hooks(
                            loaded_hooks, github_user, args.name, pat,
                        )
                        for hook_path, hook_status in hook_results:
                            print(f"  {hook_path}: {hook_status}")

                # GitHub-side verification. Also inside the with-block --
                # shares `pat`, no extra pinentry. (#1200, #1202)
                if github_created:
                    print("\n" + "=" * 60)
                    print("GITHUB-SIDE VERIFICATION")
                    print("=" * 60)

                    gh_checks_total += 1
                    ok, msg = verify_branch_protection_on_origin(
                        github_user, args.name, pat,
                    )
                    if ok:
                        print(f"  [PASS] Branch protection: {msg}")
                        gh_checks_passed += 1
                    else:
                        print(f"  [FAIL] Branch protection: {msg}")

                    gh_checks_total += 1
                    ok, msg = verify_repo_settings_on_origin(
                        github_user, args.name, pat,
                    )
                    if ok:
                        print(f"  [PASS] Repo settings: {msg}")
                        gh_checks_passed += 1
                    else:
                        print(f"  [FAIL] Repo settings: {msg}")

                    # pr-sentinel installation check -- requires the App's
                    # OWN credential (JWT); GitHub refuses /user/installations
                    # to personal access tokens of any shape, so no PAT can
                    # perform this check. A check that could not run, a
                    # missing key file among them, is a counted failure
                    # (#4785). The decrypt pinentry (TTL 0) is the operator's
                    # per-run consent to this extra permission boost;
                    # cancelling it declines the check, which stays outside
                    # the count and is named on the count line. The bundle
                    # path is the one the passphrase list named (#4786).
                    if sentinel_bundle.exists():
                        print("  pr-sentinel check: pinentry will prompt to "
                              "decrypt the App credential (cancel to decline "
                              "this check).")
                    pr_sentinel_result = run_pr_sentinel_check(
                        github_user, args.name, sentinel_bundle,
                    )
                    outcome, msg = pr_sentinel_result
                    if outcome == "pass":
                        gh_checks_total += 1
                        gh_checks_passed += 1
                        print(f"  [PASS] pr-sentinel-mm Worker: {msg}")
                    elif outcome == "declined":
                        gh_checks_declined += 1
                        print(f"  [DECLINED] pr-sentinel-mm Worker: {msg}")
                    else:
                        gh_checks_total += 1
                        print(f"  [FAIL] pr-sentinel-mm Worker: {msg}")

        except Exception as e:  # noqa: BLE001 — #4805: any exception in body still prints summary + failed list
            if not session_opened:
                if isinstance(e, FileNotFoundError):
                    pat_failure = f"classic PAT not configured: {e}"
                    print(f"\n  ERROR: {pat_failure}", file=sys.stderr)
                    print("  Local scaffold preserved. Set up classic PAT per ADR-0216 / runbook 0927.")
                    print(
                        "  Note: a second run of new_repo.py stops because the local directory "
                        "already exists (it does not resume)."
                    )
                elif isinstance(e, PinentryUnavailable):
                    # No passphrase was ever asked for, so "re-enter it" is wrong (#4135).
                    pat_failure = f"gpg could not prompt for the passphrase: {e}"
                    print(f"\n  ERROR: {e}", file=sys.stderr)
                elif isinstance(e, RuntimeError):
                    pat_failure = f"gpg decrypt failed: {e}"
                    print(f"\n  ERROR: {pat_failure}", file=sys.stderr)
                    print(
                        "  Local scaffold preserved. Note: a second run of new_repo.py stops "
                        "because the local directory already exists (it does not resume)."
                    )
                else:
                    pat_failure = f"classic PAT session failed: {type(e).__name__}: {e}"
                    print(f"\n  ERROR: {pat_failure}", file=sys.stderr)
            else:
                # Session opened; attribute the failure to the step that raised, not PAT setup (#4805).
                body_exception = f"{type(e).__name__}: {e}"
                print(f"\n  ERROR during GitHub setup: {body_exception}", file=sys.stderr)
                if github_created:
                    print(
                        f"  GitHub repository already exists at "
                        f"https://github.com/{github_user}/{args.name}",
                        file=sys.stderr,
                    )
            failed = _emit_summary_and_failed(
                args=args,
                project_path=project_path,
                github_user=github_user,
                checks_passed=checks_passed,
                checks_total=checks_total,
                python_ok=python_ok,
                github_created=github_created,
                push_succeeded=push_succeeded,
                workflows_deployed=workflows_deployed,
                repo_settings_ok=repo_settings_ok,
                protection_ok=protection_ok,
                labels_counts=labels_counts,
                dependabot_ok=dependabot_ok,
                dependabot_error=dependabot_error,
                hook_results=hook_results,
                hook_list_missing=hook_list_missing,
                pr_sentinel_result=pr_sentinel_result,
                gh_checks_passed=gh_checks_passed,
                gh_checks_total=gh_checks_total,
                gh_checks_declined=gh_checks_declined,
                pat_failure=pat_failure,
                body_exception=body_exception,
            )
            # Standard 0034: alert directly in the handler and exit non-zero (#4136, #4805).
            alert_operator(
                what=f"new repository {args.name}",
                where="tools/new_repo.py, _create_repo",
                cause=pat_failure or body_exception or f"{type(e).__name__}: {e}",
                consequence=f"the repository is incomplete; failed: {', '.join(failed)}",
                repo=args.name,
            )
            sys.exit(1)

    failed = _emit_summary_and_failed(
        args=args,
        project_path=project_path,
        github_user=github_user,
        checks_passed=checks_passed,
        checks_total=checks_total,
        python_ok=python_ok,
        github_created=github_created,
        push_succeeded=push_succeeded,
        workflows_deployed=workflows_deployed,
        repo_settings_ok=repo_settings_ok,
        protection_ok=protection_ok,
        labels_counts=labels_counts,
        dependabot_ok=dependabot_ok,
        dependabot_error=dependabot_error,
        hook_results=hook_results,
        hook_list_missing=hook_list_missing,
        pr_sentinel_result=pr_sentinel_result,
        gh_checks_passed=gh_checks_passed,
        gh_checks_total=gh_checks_total,
        gh_checks_declined=gh_checks_declined,
        pat_failure=pat_failure,
        body_exception=body_exception,
    )
    if failed:
        # Standard 0034: an incomplete run exits non-zero and alerts (#4136).
        alert_operator(
            what=f"new repository {args.name}",
            where="tools/new_repo.py, _create_repo",
            cause=pat_failure or body_exception or f"failed steps: {', '.join(failed)}",
            consequence=f"the repository is incomplete; failed: {', '.join(failed)}",
            repo=args.name,
        )
        sys.exit(1)


def _emit_summary_and_failed(
    *,
    args: argparse.Namespace,
    project_path: Path,
    github_user: str,
    checks_passed: int,
    checks_total: int,
    python_ok: bool,
    github_created: bool,
    push_succeeded: bool,
    workflows_deployed: bool,
    repo_settings_ok: bool,
    protection_ok: bool,
    labels_counts: tuple[int, int] | None,
    dependabot_ok: bool,
    dependabot_error: str | None,
    hook_results: list[tuple[Path, str]],
    hook_list_missing: Path | None,
    pr_sentinel_result: tuple[str, str] | None,
    gh_checks_passed: int,
    gh_checks_total: int,
    gh_checks_declined: int,
    pat_failure: str | None,
    body_exception: str | None,
) -> list[str]:
    """Print verification summary, compute failed steps, and print next steps."""
    if not args.no_github and github_created:
        count_line = (
            f"\nGitHub-side verification: "
            f"{gh_checks_passed}/{gh_checks_total} checks passed"
        )
        if gh_checks_declined:
            count_line += f", {gh_checks_declined} declined"
        print(count_line)

        if gh_checks_passed < gh_checks_total:
            print("\nWARNING: GitHub-side checks failed. Investigate before opening PRs!")

    resume = getattr(args, "resume", False) is True
    show_python_env = args.lang == "python" and (
        not resume or (project_path / "pyproject.toml").exists()
    )
    poetry_env_path = _detect_poetry_env(project_path) if show_python_env else None

    # Final summary
    if not args.no_github:
        print("\n" + "=" * 60)
        print("SUMMARY")
        print("=" * 60)
        # Closes #1535: do NOT lowercase args.name here. The GitHub repo
        # was created with the verbatim case (#1533); the summary must
        # display the same value, not a mutated lowercased form.
        print("  Local scaffold:     OK")
        if show_python_env:
            print(f"  Python bootstrap:   {'OK' if python_ok else 'FAILED'}")
            if poetry_env_path:
                print(f"  Poetry environment: {poetry_env_path}")
            else:
                print(
                    f"  Poetry environment: none created — run: "
                    f"poetry --directory '{project_path.resolve()}' install"
                )
        print(f"  GitHub repo:        {'OK' if github_created else 'FAILED'}")
        print(f"  Push:               {'OK' if push_succeeded else 'FAILED'}")
        print(f"  Workflows:          {'OK' if workflows_deployed else 'FAILED'}")
        print(f"  Repo settings:      {'OK' if repo_settings_ok else 'FAILED — configure manually'}")
        print(f"  Branch protection:  {'OK' if protection_ok else 'FAILED — configure manually'}")
        if labels_counts is not None:
            lc, lt = labels_counts
            print(f"  Canonical labels:   {'OK' if lc >= lt else 'FAILED'} ({lc}/{lt})")
        print(f"  Dependabot:         {'OK' if dependabot_ok else 'FAILED'}")
        for hook_path, hook_status in hook_results:
            print(f"  Hook {hook_path.stem}: {hook_status}")
        print(f"  pr-sentinel check:  "
              f"{pr_sentinel_summary(pr_sentinel_result, github_created)}")
        if any(s.startswith("FAILED") for _, s in hook_results):
            print("\nWARNING: a post-create hook failed. Its secret or setting is "
                  "NOT in place; fix the cause and run the hook's own tool.")
    elif args.lang == "python":
        if poetry_env_path:
            print(f"\nPoetry environment: {poetry_env_path}")
        else:
            print(
                f"\nPoetry environment: none created — run: "
                f"poetry --directory '{project_path.resolve()}' install"
            )

    failed = failed_steps(
        no_github=args.no_github,
        local_checks=(checks_passed, checks_total),
        github_created=github_created,
        push_succeeded=push_succeeded,
        repo_settings_ok=repo_settings_ok,
        protection_ok=protection_ok,
        hook_results=hook_results,
        gh_checks=(gh_checks_passed, gh_checks_total),
        hook_list_missing=hook_list_missing,
        pr_sentinel=pr_sentinel_result,
        python_ok=python_ok,
        workflows_ok=workflows_deployed,
        labels_counts=labels_counts,
        dependabot_ok=dependabot_ok,
        dependabot_error=dependabot_error,
        body_exception=body_exception,
    )
    print("\n" + "=" * 60)
    if failed:
        print(f"[FAILED] Repository '{args.name}' is incomplete. Failed: "
              f"{', '.join(failed)}", file=sys.stderr)
    else:
        print(f"[SUCCESS] Repository '{args.name}' created!")
    print("\nNext steps:")
    print(f"  cd {project_path}")
    if not args.no_github:
        # Closes #1535: print the verbatim case-preserved repo name, not
        # a mutated lowercased form. The local dir on the `cd` line above
        # and this URL must agree, both matching the actual GitHub repo.
        print(f"  # Repository: https://github.com/{github_user}/{args.name}")
        if failed:
            for line in stopped_run_guidance(
                project_path=project_path,
                github_user=github_user,
                repo_name=args.name,
                github_created=github_created,
                push_succeeded=push_succeeded,
                pat_failure=pat_failure,
                body_exception=body_exception,
            ):
                print(f"  # {line}")
    # No Cerberus secret is deployed, so none is reported (#4724, #4728):
    # nothing reads those secrets, and the pr-sentinel Worker approves the new
    # repo's PRs as Cerberus with no per-repo setup.

    # The internal function uses `no_pypi` (legacy parameter name); compute
    # it as "did the operator OPT IN via --pypi?" -- false = no_pypi=True =
    # reminder suppressed; true = no_pypi=False = reminder fires. (#1269)
    _maybe_print_pypi_reminder(
        lang=args.lang,
        no_pypi=not args.pypi,
        no_github=args.no_github,
        github_user=github_user,
        # Closes #1535: pass the case-preserved repo name. PyPI itself
        # canonicalizes the PEP 503 form internally; the displayed URL
        # in the reminder should match the actual GitHub repo name.
        repo_name=args.name,
    )
    return failed


def stopped_run_guidance(
    *,
    project_path: Path,
    github_user: str,
    repo_name: str,
    github_created: bool,
    push_succeeded: bool,
    pat_failure: str | None = None,
    body_exception: str | None = None,
) -> list[str]:
    """Honest next-step lines for every stopped-run state (#4802).

    `main()` and `_create_repo()` pre-flight refuse both an existing local
    directory and an existing GitHub repository; a second run does not resume
    from any partial state. Each branch states what a second run actually does
    and names the concrete operator next step for that state:
      1. Local scaffold only (`not github_created`).
      2. GitHub repo created, nothing pushed (`github_created and not push_succeeded`).
      3. Pushed and not fully configured (`github_created and push_succeeded`).
    """
    abs_path = project_path.resolve()
    repo_url = f"https://github.com/{github_user}/{repo_name}"

    if not github_created:
        lines: list[str] = []
        if pat_failure is not None:
            lines.extend([
                "IMPORTANT: the classic-PAT session never opened, so the",
                "GitHub repo was not created and nothing was pushed.",
                f"Cause: {pat_failure}",
            ])
        elif body_exception is not None:
            lines.append(
                f"IMPORTANT: GitHub setup stopped before the repository was created: "
                f"{body_exception}"
            )
        else:
            lines.append(
                "IMPORTANT: GitHub repository creation failed; only the local scaffold exists."
            )
        lines.extend([
            "State: local scaffold only.",
            (
                f"A plain second run of new_repo.py (without --resume) will stop at pre-flight "
                f"because {abs_path} already exists — it does not resume."
            ),
            (
                f"Next step: fix the cause, then run `new_repo.py {repo_name} --resume` to "
                f"create {repo_url} and finish GitHub setup without overwriting {abs_path} "
                f"(or remove {abs_path} to start fresh)."
            ),
        ])
        return lines

    if not push_succeeded:
        lines = [
            (
                f"IMPORTANT: GitHub repository already exists at {repo_url}, "
                "but the initial push did not succeed."
            ),
        ]
        if body_exception is not None:
            lines.append(f"Cause: {body_exception}")
        lines.extend([
            "State: GitHub repository created and nothing pushed.",
            (
                f"A plain second run of new_repo.py (without --resume) will stop at pre-flight "
                f"because both {abs_path} and {repo_url} already exist — it does not resume."
            ),
            "Diagnose first -- the push uses git's credential helper",
            "(typically `gh` with the fine-grained PAT), and the initial",
            "commit contains NO workflow files so the fine-grained PAT",
            "has sufficient scope. Common causes:",
            "  - gh auth not configured: `gh auth status`",
            "  - remote URL wrong: `git remote -v`",
            "  - network / proxy issue",
            "DO NOT escalate to env GH_TOKEN or `gh auth login` swap --",
            "those violate ADR-0216 (PAT in env block / globally-",
            "visible gh storage). The fine-grained PAT is sufficient",
            "for this push; if it isn't, the problem is elsewhere.",
            (
                f"Next step: fix the cause, then run `new_repo.py {repo_name} --resume` "
                f"to push from {abs_path} and finish remaining settings on {repo_url} "
                f"(or delete both {abs_path} and {repo_url} to start fresh)."
            ),
        ])
        return lines

    lines = [
        (
            f"IMPORTANT: initial commit was pushed to {repo_url}, "
            "but one or more post-push configuration steps failed."
        ),
    ]
    if body_exception is not None:
        lines.append(f"Cause: {body_exception}")
    lines.extend([
        "State: pushed and not configured.",
        (
            f"A plain second run of new_repo.py (without --resume) will stop at pre-flight "
            f"because both {abs_path} and {repo_url} already exist — it does not resume."
        ),
        (
            f"Next step: inspect the SUMMARY above, fix the cause, and run "
            f"`new_repo.py {repo_name} --resume` to converge the remaining GitHub "
            f"configuration steps on {repo_url} idempotently."
        ),
    ])
    return lines


def failed_steps(
    *,
    no_github: bool,
    local_checks: tuple[int, int],
    github_created: bool,
    push_succeeded: bool,
    repo_settings_ok: bool,
    protection_ok: bool,
    hook_results: list[tuple[Path, str]],
    gh_checks: tuple[int, int],
    hook_list_missing: Path | None = None,
    pr_sentinel: tuple[str, str] | None = None,
    python_ok: bool = True,
    workflows_ok: bool = True,
    labels_counts: tuple[int, int] | None = None,
    dependabot_ok: bool = True,
    dependabot_error: str | None = None,
    body_exception: str | None = None,
) -> list[str]:
    """Every step of a run that did not succeed, in run order (#4136, #4804, #4805).

    Empty means the run may print [SUCCESS] and exit 0. Anything else is an
    incomplete repository: the run names these steps and exits 1.
    hook_list_missing is the post-create hook list the run looked for and
    did not find (#4186); None means it was found, or the stage never ran.
    pr_sentinel is run_pr_sentinel_check's (outcome, message), None when the
    check never ran. A "fail" outcome, a missing key file among them, is a
    failed step and names its cause (#4785); "declined" is not.
    """
    failed = []
    if not python_ok:
        failed.append("Python bootstrap (poetry init/add incomplete)")
    passed, total = local_checks
    if passed < total:
        failed.append(f"local verification ({passed}/{total})")
    if no_github:
        return failed
    if not github_created:
        failed.append("GitHub repo")
    if not push_succeeded:
        failed.append("push")
    if github_created and push_succeeded and not workflows_ok:
        failed.append("workflow upload (Contents API upload failed)")
    if not repo_settings_ok:
        failed.append("repo settings")
    if not protection_ok:
        failed.append("branch protection")
    if labels_counts is not None and labels_counts[0] < labels_counts[1]:
        failed.append(f"canonical labels ({labels_counts[0]}/{labels_counts[1]} created)")
    if github_created and push_succeeded and not dependabot_ok:
        cause = f" ({dependabot_error})" if dependabot_error else ""
        failed.append(f"Dependabot{cause}")
    if hook_list_missing is not None:
        failed.append(f"post-create hook list (missing: {hook_list_missing})")
    for hook_path, hook_status in hook_results:
        if hook_status.startswith("FAILED"):
            failed.append(f"hook {hook_path.stem}")
    gh_passed, gh_total = gh_checks
    if github_created and gh_passed < gh_total:
        failed.append(f"GitHub-side verification ({gh_passed}/{gh_total})")
    if github_created and pr_sentinel is not None and pr_sentinel[0] == "fail":
        failed.append(f"pr-sentinel check ({pr_sentinel[1]})")
    if body_exception is not None:
        failed.append(f"GitHub setup error ({body_exception})")
    return failed


def pr_sentinel_summary(
    result: tuple[str, str] | None, github_created: bool,
) -> str:
    """The SUMMARY block's word for the pr-sentinel check, on every run (#4785).

    result is run_pr_sentinel_check's (outcome, message), None when the
    check never ran.
    """
    if result is None:
        if not github_created:
            return "not run (no GitHub repo)"
        return "not run (the run stopped before it)"
    outcome, msg = result
    if outcome == "pass":
        return "passed"
    if outcome == "declined":
        return "declined"
    return f"FAILED: {msg}"


def _maybe_print_pypi_reminder(
    *,
    lang: str,
    no_pypi: bool,
    no_github: bool,
    github_user: str,
    repo_name: str,
) -> None:
    """Print the PyPI 0934 reminder if release.yml shipped on this repo.

    release.yml is deployed by create_github_workflows() when
    enable_pypi == (lang == "python") and (not no_pypi). The first
    `git push origin v0.1.0` tag will fail at the publish step unless
    the user has done the one-time PyPI pending-publisher registration
    first — runbook 0934 covers the browser step. Surface here so the
    user can't miss it. (#1201)

    No-op when:
    - --no-github was passed (no remote to release from)
    - --lang none was passed (no Python project, no release.yml shipped)
    - --no-pypi was passed (explicit opt-out, release.yml suppressed)

    Keyword-only args so callers must be explicit about the flag state.
    """
    if no_github or lang != "python" or no_pypi:
        return
    print()
    print("  # PyPI publish needs ONE-TIME pending-publisher registration")
    print("  # BEFORE the first tag push (otherwise release.yml fails):")
    print("  #   1. https://pypi.org/manage/account/publishing/")
    print("  #   2. Add new pending publisher:")
    print(f"  #        Project name:     {repo_name}")
    print(f"  #        Owner:            {github_user}")
    print(f"  #        Repository name:  {repo_name}")
    print("  #        Workflow filename: release.yml")
    print("  #        Environment name:  pypi")
    print("  #   3. Click Add. Then `git tag v0.1.0 && git push origin v0.1.0`.")
    print("  # Full procedure: docs/runbooks/0934-pypi-trusted-publisher-setup.md")
    print("  # Not publishing to PyPI? Delete .github/workflows/release.yml.")


if __name__ == "__main__":
    main()
