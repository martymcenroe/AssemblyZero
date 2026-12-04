#!/usr/bin/env python3
"""Batch remove per-repo security hooks now covered by global ~/.claude/settings.json.

Phase 2 of AssemblyZero #872: secret-guard.sh and bash-gate.sh are now registered
globally in ~/.claude/settings.json pointing to ~/.claude/hooks/. Per-repo copies
are redundant (double-firing) and stale (older versions).

For each repo:
1. Removes .claude/hooks/bash-gate.sh and .claude/hooks/secret-guard.sh
2. Removes those entries from .claude/settings.json Bash matcher
3. Cleans up empty directories and settings files
4. Creates issue, branch, commit, push, PR

Before any repository is listed or touched, the run verifies the global
replacement in ~/.claude (settings.json, its PreToolUse entries and the hook
scripts) and refuses if any check fails, for a dry run too (#3136).

A run is a dry run unless --execute is given (see #3135). The source holds
`git checkout`, a banned command, so the opt-in is --execute with the typed
phrase from tools/_gate.py, `approve forbidden clean-security-hooks for <owner>`,
asked once before any repository is touched.

Usage:
    poetry run python tools/batch_cleanup_security_hooks.py
    poetry run python tools/batch_cleanup_security_hooks.py --repo unleashed
    poetry run python tools/batch_cleanup_security_hooks.py --execute
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from assemblyzero.core import alert
from assemblyzero.core.projects_root import locate_repo, projects_roots

# Optional single-root test override; None reads assemblyzero.core.projects_root.projects_roots().
PROJECTS_ROOT: Path | None = None

# Optional Claude-home test override; None means Path.home() / ".claude" (#3136).
CLAUDE_HOME: Path | None = None

# The operation token in the --execute gate phrase (tools/_gate.py; see #3135).
OPERATION = "clean-security-hooks"

# Hook files being removed (now global)
HOOK_FILES_TO_REMOVE = ["secret-guard.sh", "bash-gate.sh"]

# Repos to skip entirely (no per-repo hooks deployed, or handled manually)
SKIP_REPOS = {"AssemblyZero"}

ISSUE_TITLE = "chore: remove per-repo security hooks (now global)"
ISSUE_BODY = """\
## Summary

Remove per-repo copies of `secret-guard.sh` and `bash-gate.sh`. These hooks are
now registered globally in `~/.claude/settings.json` pointing to `~/.claude/hooks/`.

Per-repo copies cause double-firing (global + local) and version drift (local copies
are stale, missing Categories E-H hardening from AssemblyZero #714).

## Context

Part of AssemblyZero #872 (consolidate per-repo security hooks to global).
"""

BRANCH_PREFIX = "cleanup-security-hooks"


REPO_LIST_LIMIT = 200


def run(cmd: list[str], cwd: str | None = None, check: bool = True) -> subprocess.CompletedProcess:
    """Run a command and return the result."""
    result = subprocess.run(
        cmd, check=False, capture_output=True, text=True, cwd=cwd,
        encoding="utf-8", errors="replace"
    )
    if check and result.returncode != 0:
        raise RuntimeError(
            f"Command failed: {' '.join(cmd)}\n"
            f"stderr: {result.stderr}\nstdout: {result.stdout}"
        )
    return result


def list_repos(owner: str) -> list[str]:
    """List all non-archived repos for the owner."""
    result = run([
        "gh", "repo", "list", owner,
        "--limit", str(REPO_LIST_LIMIT), "--no-archived",
        "--json", "name", "--jq", ".[].name"
    ])
    repos = [r.strip() for r in result.stdout.strip().split("\n") if r.strip()]
    if len(repos) >= REPO_LIST_LIMIT:
        msg = (
            f"ERROR: gh repo list returned {len(repos)} repos (hit limit {REPO_LIST_LIMIT}); "
            "list may be truncated"
        )
        print(msg, file=sys.stderr)
        alert.alert_operator(
            what="Repo list hit truncation limit in batch_cleanup_security_hooks",
            where="tools/batch_cleanup_security_hooks.py:list_repos",
            cause=msg,
            consequence="refused to run on truncated fleet list; raised RuntimeError",
        )
        raise RuntimeError(msg)
    return repos


def repo_has_hooks_to_clean(repo_path: Path) -> bool:
    """Check if repo has per-repo security hooks that need removal."""
    hooks_dir = repo_path / ".claude" / "hooks"
    return any((hooks_dir / f).exists() for f in HOOK_FILES_TO_REMOVE)


def stage_changed_paths(repo_path: Path, relpaths: list[str]) -> list[str]:
    """Stage exactly ``relpaths`` (repo-relative), deletions included (#3134).

    A path neither on disk nor in the index is left out: ``git add -A --``
    refuses it ("pathspec did not match"), and it holds nothing to stage (a
    hook file that was never tracked and has been deleted). Returns the paths
    passed to ``git add``; an empty list means nothing was staged.
    """
    present = []
    for rel in relpaths:
        if (repo_path / rel).exists():
            present.append(rel)
        elif run(["git", "ls-files", "--", rel], cwd=str(repo_path)).stdout.strip():
            present.append(rel)
    if present:
        run(["git", "add", "-A", "--", *present], cwd=str(repo_path))
    return present


def has_staged_changes(repo_path: Path, relpaths: list[str]) -> bool:
    """True when the index differs from HEAD at ``relpaths`` (#3134)."""
    if not relpaths:
        return False
    result = run(
        ["git", "diff", "--cached", "--quiet", "--", *relpaths], cwd=str(repo_path), check=False
    )
    if result.returncode not in (0, 1):
        raise RuntimeError(
            f"Command failed: git diff --cached --quiet in {repo_path}\nstderr: {result.stderr}"
        )
    return result.returncode == 1


def _validate_settings_json(repo_path: Path) -> None:
    """Validate .claude/settings.json parses cleanly before deleting hook files."""
    settings_path = repo_path / ".claude" / "settings.json"
    if not settings_path.exists():
        return
    try:
        json.loads(settings_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        msg = f"ERROR: unparseable settings.json at {settings_path}: {exc}"
        print(msg, file=sys.stderr)
        alert.alert_operator(
            what="Unparseable .claude/settings.json blocked security-hook cleanup",
            where="tools/batch_cleanup_security_hooks.py:clean_settings_json",
            cause=msg,
            consequence="stopped before deleting any hook files; raised ValueError",
            repo=str(repo_path),
        )
        raise ValueError(msg) from exc


def _walk_pre_tool_use(settings: dict) -> list[tuple[dict, list[dict], list[dict]]]:
    """Walk hooks.PreToolUse[*].hooks[*].command, matching by hook file name (#3136).

    For each block: (block, the entries naming none of HOOK_FILES_TO_REMOVE,
    the entries naming one). The one walk clean_settings_json and
    verify_global_security_hooks share.
    """
    walked = []
    for block in settings.get("hooks", {}).get("PreToolUse", []):
        kept: list[dict] = []
        matched: list[dict] = []
        for entry in block.get("hooks", []):
            if any(hf in entry.get("command", "") for hf in HOOK_FILES_TO_REMOVE):
                matched.append(entry)
            else:
                kept.append(entry)
        walked.append((block, kept, matched))
    return walked


def verify_global_security_hooks(claude_home: Path | None = None) -> None:
    """Refuse unless the global replacement for every hook being removed is in place (#3136).

    Checks the Claude home (the argument, else CLAUDE_HOME, else ~/.claude):
    settings.json parses; its PreToolUse names each of HOOK_FILES_TO_REMOVE;
    hooks/<name> is a file. Every failed check is collected and named in one
    RuntimeError, after an ERROR: line on stderr and an operator alert.
    """
    if claude_home is not None:
        home = claude_home
    elif CLAUDE_HOME is not None:
        home = CLAUDE_HOME
    else:
        home = Path.home() / ".claude"
    settings_path = home / "settings.json"
    failures: list[str] = []

    settings = None
    try:
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        failures.append(f"{settings_path} is missing or unparseable ({type(exc).__name__}: {exc})")

    if settings is not None:
        try:
            registered = {
                hf
                for _block, _kept, matched in _walk_pre_tool_use(settings)
                for entry in matched
                for hf in HOOK_FILES_TO_REMOVE
                if hf in entry.get("command", "")
            }
        except (AttributeError, TypeError) as exc:
            failures.append(
                f"{settings_path} hooks.PreToolUse is not a list of blocks with hook entries "
                f"({type(exc).__name__}: {exc})"
            )
        else:
            for hf in HOOK_FILES_TO_REMOVE:
                if hf not in registered:
                    failures.append(f"{settings_path}: no hooks.PreToolUse command names {hf}")

    for hf in HOOK_FILES_TO_REMOVE:
        script = home / "hooks" / hf
        if not script.is_file():
            failures.append(f"{script} is not a file")

    if failures:
        msg = (
            "ERROR: the global security hooks are not in place; refusing to remove any "
            "per-repo copy: " + "; ".join(failures)
        )
        print(msg, file=sys.stderr)
        alert.alert_operator(
            what="Global security hooks not verified in batch_cleanup_security_hooks",
            where="tools/batch_cleanup_security_hooks.py:verify_global_security_hooks",
            cause=msg,
            consequence="refused to remove any per-repo hook; raised RuntimeError",
        )
        raise RuntimeError(msg)


def clean_settings_json(repo_path: Path) -> bool:
    """Remove security hook entries from .claude/settings.json.

    Returns True if the file was modified.
    """
    settings_path = repo_path / ".claude" / "settings.json"
    if not settings_path.exists():
        return False

    try:
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        msg = f"ERROR: unparseable settings.json at {settings_path}: {exc}"
        print(msg, file=sys.stderr)
        alert.alert_operator(
            what="Unparseable .claude/settings.json during security-hook cleanup",
            where="tools/batch_cleanup_security_hooks.py:clean_settings_json",
            cause=msg,
            consequence="refused to leave stale hook registration; raised ValueError",
            repo=str(repo_path),
        )
        raise ValueError(msg) from exc

    hooks = settings.get("hooks", {})
    modified = False

    # Filter out security hook entries from each matcher block (the shared walk, #3136)
    cleaned_pre_tool_use = []
    for block, cleaned_hooks, matched in _walk_pre_tool_use(settings):
        block_hooks = block.get("hooks", [])

        if matched:
            modified = True

        # Keep the block only if it still has hooks
        if cleaned_hooks:
            block["hooks"] = cleaned_hooks
            cleaned_pre_tool_use.append(block)
        elif block_hooks:
            # Block had hooks but now empty — mark as modified
            modified = True

    if not modified:
        return False

    # Update or clean up
    if cleaned_pre_tool_use:
        hooks["PreToolUse"] = cleaned_pre_tool_use
    else:
        hooks.pop("PreToolUse", None)

    # If hooks section is now empty (no PreToolUse, no PostToolUse with content)
    post_tool_use = hooks.get("PostToolUse", [])
    if not hooks.get("PreToolUse") and not post_tool_use:
        settings.pop("hooks", None)

    # If settings is now empty, delete the file
    if not settings:
        settings_path.unlink()
        return True

    settings_path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    return True


def cleanup_repo(
    owner: str,
    repo_name: str,
    dry_run: bool,
    *,
    roots: list[Path] | None = None,
) -> str:
    """Remove per-repo security hooks from a single repo across all Projects roots (#4774)."""
    effective_roots = (
        list(roots)
        if roots is not None
        else ([PROJECTS_ROOT] if PROJECTS_ROOT is not None else projects_roots())
    )
    repo_path = locate_repo(repo_name, roots=effective_roots)
    if not repo_path.exists() or not (repo_path / ".git").exists():
        msg = f"ERROR: {repo_name} is not cloned locally at {repo_path}"
        print(msg, file=sys.stderr)
        alert.alert_operator(
            what="Target repository not cloned locally",
            where="tools/batch_cleanup_security_hooks.py:cleanup_repo",
            cause=msg,
            consequence="counted repo as ERROR instead of skipped; run will exit 1",
            repo=repo_name,
        )
        return f"ERROR: not cloned ({repo_path})"

    if not repo_has_hooks_to_clean(repo_path):
        return "SKIP (no hooks to clean)"

    if dry_run:
        hooks_dir = repo_path / ".claude" / "hooks"
        found = [f for f in HOOK_FILES_TO_REMOVE if (hooks_dir / f).exists()]
        return f"WOULD CLEAN ({', '.join(found)})"

    # Validate settings.json BEFORE touching git or deleting hook files (#4023).
    _validate_settings_json(repo_path)

    # Get default branch
    for branch in ["main", "master"]:
        check = run(["git", "rev-parse", "--verify", branch], cwd=str(repo_path), check=False)
        if check.returncode == 0:
            default_branch = branch
            break
    else:
        msg = f"ERROR: {repo_name}: no main/master branch found in {repo_path}"
        print(msg, file=sys.stderr)
        alert.alert_operator(
            what="No default branch found during security-hook cleanup",
            where="tools/batch_cleanup_security_hooks.py:cleanup_repo",
            cause=msg,
            consequence="repo failed as ERROR; run will exit 1",
            repo=repo_name,
        )
        return "ERROR: no main/master branch"

    # Ensure on default branch and up to date
    run(["git", "checkout", default_branch], cwd=str(repo_path))
    run(["git", "pull", "--ff-only"], cwd=str(repo_path), check=True)

    # Create issue
    result = run([
        "gh", "issue", "create",
        "--repo", f"{owner}/{repo_name}",
        "--title", ISSUE_TITLE,
        "--body", ISSUE_BODY
    ])
    issue_url = result.stdout.strip()
    issue_number = issue_url.split("/")[-1]

    branch_name = f"{issue_number}-{BRANCH_PREFIX}"
    run(["git", "checkout", "-b", branch_name], cwd=str(repo_path))

    # Remove hook files
    hooks_dir = repo_path / ".claude" / "hooks"
    removed_files = []
    for hook_file in HOOK_FILES_TO_REMOVE:
        target = hooks_dir / hook_file
        if target.exists():
            target.unlink()
            removed_files.append(hook_file)

    # Remove empty hooks directory (only if no other files remain)
    if hooks_dir.exists() and not any(hooks_dir.iterdir()):
        hooks_dir.rmdir()

    # Clean settings.json and verify cleanup acted if settings existed (#4023).
    settings_existed = (repo_path / ".claude" / "settings.json").exists()
    settings_cleaned = clean_settings_json(repo_path)
    if settings_existed and not settings_cleaned:
        msg = (
            f"ERROR: {repo_name}: settings.json existed at {repo_path / '.claude' / 'settings.json'} "
            "but clean_settings_json returned False (no hook entries cleaned)"
        )
        print(msg, file=sys.stderr)
        alert.alert_operator(
            what="settings.json cleanup returned False during security-hook cleanup",
            where="tools/batch_cleanup_security_hooks.py:cleanup_repo",
            cause=msg,
            consequence="stopped before committing partial hook removal; raised RuntimeError",
            repo=repo_name,
        )
        raise RuntimeError(msg)

    # Remove empty .claude directory (only if nothing remains)
    claude_dir = repo_path / ".claude"
    if claude_dir.exists() and not any(claude_dir.iterdir()):
        claude_dir.rmdir()

    # Stage and commit only the paths this tool changed, by name (#3134): any
    # other work under .claude/ (a concurrent session's) stays out of the commit.
    changed = [f".claude/hooks/{name}" for name in removed_files]
    if settings_cleaned:
        changed.append(".claude/settings.json")
    staged = stage_changed_paths(repo_path, changed)

    # Check if the named paths actually changed anything
    if not has_staged_changes(repo_path, staged):
        run(["git", "checkout", default_branch], cwd=str(repo_path))
        run(["git", "branch", "-d", branch_name], cwd=str(repo_path))
        return "SKIP (no changes after cleanup)"

    commit_msg = (
        f"chore: remove per-repo security hooks (now global) Closes #{issue_number}\n\n"
        f"secret-guard.sh and bash-gate.sh are now registered globally in\n"
        f"~/.claude/settings.json. Per-repo copies caused double-firing\n"
        f"and version drift.\n\n"
        f"Upstream: AssemblyZero #872\n\n"
        f"Co-Authored-By: Claude Opus 4.6 <noreply@anthropic.com>"
    )
    run(["git", "commit", "-m", commit_msg, "--", *staged], cwd=str(repo_path))

    # Push
    run(["git", "push", "-u", "origin", "HEAD"], cwd=str(repo_path))

    # Create PR
    pr_body = (
        f"## Summary\n\n"
        f"- Remove per-repo `secret-guard.sh` and `bash-gate.sh` (now global)\n"
        f"- Clean up `.claude/settings.json` hook registration\n"
        f"- Global hooks in `~/.claude/hooks/` provide protection fleet-wide\n\n"
        f"Closes #{issue_number}\n\n"
        f"## Test plan\n\n"
        f"- [ ] Global registration was verified by the tool before removal (see the run's output)\n\n"
        f"Generated with [Claude Code](https://claude.com/claude-code)"
    )
    result = run([
        "gh", "pr", "create",
        "--repo", f"{owner}/{repo_name}",
        "--title", f"chore: remove per-repo security hooks (now global) Closes #{issue_number}",
        "--body", pr_body
    ], cwd=str(repo_path))
    pr_url = result.stdout.strip()

    # Switch back to default branch
    run(["git", "checkout", default_branch], cwd=str(repo_path))

    return f"CLEANED ({', '.join(removed_files)}) -- Issue #{issue_number}, PR {pr_url}"


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="Batch cleanup per-repo security hooks")
    parser.add_argument("--owner", default="martymcenroe", help="GitHub owner")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--execute", action="store_true",
                      help="Make the changes (asks for a typed confirmation phrase); "
                           "without it nothing is changed")
    mode.add_argument("--dry-run", action="store_true",
                      help="Accepted alias for the default dry run")
    parser.add_argument("--repo", help="Clean a single repo (for testing)")
    args = parser.parse_args(argv)
    dry_run = not args.execute

    banner = "DRY RUN (default; pass --execute to make changes)" if dry_run else "EXECUTE"
    print(f"Security Hook Cleanup -- {banner}")
    print(f"Owner: {args.owner}")
    print()

    # #3136: verify the global replacement once, before any repository is listed
    # or touched, for a dry run as well as a live one. It has already written
    # the ERROR: line and alerted the operator; main prints nothing further.
    try:
        verify_global_security_hooks()
    except RuntimeError:
        return 1

    if args.execute:
        # see #3135: the typed phrase, once, after the global check and before
        # any repository is touched; a wrong phrase or EOF exits 2 from the gate.
        import _gate
        _gate.require_confirmation(OPERATION, args.owner)

    if args.repo:
        repos = [args.repo]
    else:
        repos = list_repos(args.owner)

    print(f"Found {len(repos)} repos")
    print()

    results = {}
    for repo_name in sorted(repos):
        if repo_name in SKIP_REPOS:
            results[repo_name] = "SKIP (excluded)"
            print(f"  [{repo_name}] SKIP (excluded)")
            continue

        print(f"  [{repo_name}] Processing...")
        try:
            status = cleanup_repo(args.owner, repo_name, dry_run)
            results[repo_name] = status
            print(f"  [{repo_name}] {status}")
        except Exception as e:  # noqa: BLE001
            cause = f"{type(e).__name__}: {e}"
            results[repo_name] = f"ERROR: {cause}"
            print(
                f"ERROR: [{repo_name}] security-hook cleanup failed (stopping batch; inspect repo/GitHub for partial state): {cause}",
                file=sys.stderr,
            )
            alert.alert_operator(
                what=f"Security-hook cleanup failed for {repo_name}",
                where="tools/batch_cleanup_security_hooks.py:main",
                cause=cause,
                consequence="stopped remaining repos in batch; will exit 1",
                repo=repo_name,
            )
            break

    # Summary
    print()
    print("=" * 60)
    print("SUMMARY")
    print("=" * 60)
    cleaned = sum(1 for v in results.values() if v.startswith("CLEANED"))
    skipped = sum(1 for v in results.values() if v.startswith("SKIP"))
    would = sum(1 for v in results.values() if v.startswith("WOULD"))
    errors = sum(1 for v in results.values() if v.startswith("ERROR"))
    print(f"  Cleaned: {cleaned}")
    print(f"  Skipped: {skipped}")
    print(f"  Would:   {would}")
    print(f"  Errors:  {errors}")
    print(f"  Total:   {len(results)}")

    if errors:
        print("\nERRORS:", file=sys.stderr)
        for repo, status in sorted(results.items()):
            if status.startswith("ERROR"):
                print(f"  ERROR: {repo}: {status}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
