#!/usr/bin/env python3
"""Batch remove per-repo quality hooks now covered by global ~/.claude/settings.json.

Phase 3 of AssemblyZero #873: pre-edit-check.sh, pre-edit-security-warn.sh,
post-edit-lint.sh, and pre-commit-report-check.sh are now registered globally.
Per-repo copies in 5 repos are redundant.

For each repo:
1. Removes the 4 quality hook files from .claude/hooks/
2. Removes those entries from .claude/settings.json
3. Cleans up empty directories
4. Creates issue, branch, commit, push, PR

A run is a dry run unless --execute is given (see #3135). The source holds
`git checkout`, a banned command, so the opt-in is --execute with the typed
phrase from tools/_gate.py, `approve forbidden clean-quality-hooks for <owner>`,
asked once before any repository is touched.

Usage:
    poetry run python tools/batch_cleanup_quality_hooks.py
    poetry run python tools/batch_cleanup_quality_hooks.py --repo Aletheia
    poetry run python tools/batch_cleanup_quality_hooks.py --execute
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

# The operation token in the --execute gate phrase (tools/_gate.py; see #3135).
OPERATION = "clean-quality-hooks"

# Only these repos have quality hooks deployed
TARGET_REPOS = {"Aletheia", "Talos", "Clio", "maintenance", "maintenance-pytest"}

# Hook files being removed (now global)
HOOK_FILES_TO_REMOVE = [
    "pre-edit-check.sh",
    "pre-edit-security-warn.sh",
    "post-edit-lint.sh",
    "pre-commit-report-check.sh",
]

ISSUE_TITLE = "chore: remove per-repo quality hooks (now global)"
ISSUE_BODY = """\
## Summary

Remove per-repo copies of quality hooks (worktree isolation, security warnings,
lint, report gate). These hooks are now registered globally in
`~/.claude/settings.json` pointing to `~/.claude/hooks/`.

Global versions include improvements:
- `pre-edit-check.sh`: Dynamic repo name in worktree suggestion
- `post-edit-lint.sh`: Asymmetric degradation (always-ruff, config-check ESLint)
- `pre-commit-report-check.sh`: Auto-detect guard (only enforces if docs/reports/ exists)

## Context

Part of AssemblyZero #873 (consolidate quality-tier hooks to global).
"""

BRANCH_PREFIX = "cleanup-quality-hooks"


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
    """Validate .claude/settings.json parses cleanly before any hook removal."""
    settings_path = repo_path / ".claude" / "settings.json"
    if not settings_path.exists():
        return
    try:
        json.loads(settings_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        msg = f"ERROR: malformed settings.json at {settings_path}: {exc}"
        print(msg, file=sys.stderr)
        alert.alert_operator(
            what="Malformed .claude/settings.json blocked quality-hook cleanup",
            where="tools/batch_cleanup_quality_hooks.py:clean_settings_json",
            cause=msg,
            consequence="stopped before removing any hook files; raised ValueError",
            repo=str(repo_path),
        )
        raise ValueError(msg) from exc


def clean_settings_json(repo_path: Path) -> bool:
    """Remove quality hook entries from .claude/settings.json.

    Returns True if the file was modified.
    """
    settings_path = repo_path / ".claude" / "settings.json"
    if not settings_path.exists():
        return False

    try:
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        msg = f"ERROR: malformed settings.json at {settings_path}: {exc}"
        print(msg, file=sys.stderr)
        alert.alert_operator(
            what="Malformed .claude/settings.json during quality-hook cleanup",
            where="tools/batch_cleanup_quality_hooks.py:clean_settings_json",
            cause=msg,
            consequence="refused to proceed with stale settings; raised ValueError",
            repo=str(repo_path),
        )
        raise ValueError(msg) from exc

    modified = False

    for event_key in ["PreToolUse", "PostToolUse"]:
        matcher_list = settings.get("hooks", {}).get(event_key, [])
        cleaned_list = []
        for block in matcher_list:
            block_hooks = block.get("hooks", [])
            cleaned_hooks = [
                h for h in block_hooks
                if not any(hf in h.get("command", "") for hf in HOOK_FILES_TO_REMOVE)
            ]
            if len(cleaned_hooks) != len(block_hooks):
                modified = True
            if cleaned_hooks:
                block["hooks"] = cleaned_hooks
                cleaned_list.append(block)
            elif block_hooks:
                modified = True
        if modified:
            if cleaned_list:
                settings["hooks"][event_key] = cleaned_list
            else:
                settings.get("hooks", {}).pop(event_key, None)

    if not modified:
        return False

    # Clean up empty hooks section
    hooks = settings.get("hooks", {})
    if not any(hooks.get(k) for k in ["PreToolUse", "PostToolUse"]):
        settings.pop("hooks", None)

    if not settings:
        settings_path.unlink()
    else:
        settings_path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    return True


def cleanup_repo(
    owner: str,
    repo_name: str,
    dry_run: bool,
    *,
    roots: list[Path] | None = None,
) -> str:
    """Remove per-repo quality hooks from a single repo across all Projects roots (#4774)."""
    effective_roots = (
        list(roots)
        if roots is not None
        else ([PROJECTS_ROOT] if PROJECTS_ROOT is not None else projects_roots())
    )
    repo_path = locate_repo(repo_name, roots=effective_roots)
    if not repo_path.exists() or not (repo_path / ".git").exists():
        return "SKIP (not cloned)"

    hooks_dir = repo_path / ".claude" / "hooks"
    found = [f for f in HOOK_FILES_TO_REMOVE if (hooks_dir / f).exists()]
    if not found:
        return "SKIP (no quality hooks found)"

    if dry_run:
        return f"WOULD CLEAN ({', '.join(found)})"

    # Validate settings.json BEFORE touching git or deleting hook files (#4022).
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
            what="No default branch found during quality-hook cleanup",
            where="tools/batch_cleanup_quality_hooks.py:cleanup_repo",
            cause=msg,
            consequence="skipped repo as ERROR; run will exit 1",
            repo=repo_name,
        )
        return "ERROR: no main/master branch"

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
    removed_files = []
    for hook_file in HOOK_FILES_TO_REMOVE:
        target = hooks_dir / hook_file
        if target.exists():
            target.unlink()
            removed_files.append(hook_file)

    # Remove empty hooks directory
    if hooks_dir.exists() and not any(hooks_dir.iterdir()):
        hooks_dir.rmdir()

    # Clean settings.json
    settings_changed = clean_settings_json(repo_path)

    # Remove empty .claude directory
    claude_dir = repo_path / ".claude"
    if claude_dir.exists() and not any(claude_dir.iterdir()):
        claude_dir.rmdir()

    # Stage and commit only the paths this tool changed, by name (#3134): any
    # other work under .claude/ (a concurrent session's) stays out of the commit.
    changed = [f".claude/hooks/{name}" for name in removed_files]
    if settings_changed:
        changed.append(".claude/settings.json")
    staged = stage_changed_paths(repo_path, changed)

    if not has_staged_changes(repo_path, staged):
        run(["git", "checkout", default_branch], cwd=str(repo_path))
        run(["git", "branch", "-d", branch_name], cwd=str(repo_path))
        return "SKIP (no changes after cleanup)"

    commit_msg = (
        f"chore: remove per-repo quality hooks (now global) Closes #{issue_number}\n\n"
        f"Quality hooks (worktree isolation, security warnings, lint, report gate)\n"
        f"are now registered globally in ~/.claude/settings.json.\n\n"
        f"Upstream: AssemblyZero #873\n\n"
        f"Co-Authored-By: Claude Opus 4.6 <noreply@anthropic.com>"
    )
    run(["git", "commit", "-m", commit_msg, "--", *staged], cwd=str(repo_path))
    run(["git", "push", "-u", "origin", "HEAD"], cwd=str(repo_path))

    pr_body = (
        f"## Summary\n\n"
        f"- Remove per-repo quality hooks (now global in `~/.claude/hooks/`)\n"
        f"- Removed: {', '.join(removed_files)}\n"
        f"- Global versions include dynamic repo names, asymmetric lint, auto-detect guards\n\n"
        f"Closes #{issue_number}\n\n"
        f"## Test plan\n\n"
        f"- [ ] Verify global worktree isolation blocks code edits on main\n"
        f"- [ ] Verify global lint fires on Python file edits\n\n"
        f"Generated with [Claude Code](https://claude.com/claude-code)"
    )
    result = run([
        "gh", "pr", "create",
        "--repo", f"{owner}/{repo_name}",
        "--title", f"chore: remove per-repo quality hooks (now global) Closes #{issue_number}",
        "--body", pr_body
    ], cwd=str(repo_path))
    pr_url = result.stdout.strip()

    run(["git", "checkout", default_branch], cwd=str(repo_path))

    return f"CLEANED ({', '.join(removed_files)}) -- Issue #{issue_number}, PR {pr_url}"


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="Batch cleanup per-repo quality hooks")
    parser.add_argument("--owner", default="martymcenroe", help="GitHub owner")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--execute", action="store_true",
                      help="Make the changes (asks for a typed confirmation phrase); "
                           "without it nothing is changed")
    mode.add_argument("--dry-run", action="store_true",
                      help="Accepted alias for the default dry run")
    parser.add_argument("--repo", help="Clean a single repo")
    args = parser.parse_args(argv)
    dry_run = not args.execute

    banner = "DRY RUN (default; pass --execute to make changes)" if dry_run else "EXECUTE"
    print(f"Quality Hook Cleanup -- {banner}")
    print(f"Owner: {args.owner}")
    print()

    if args.execute:
        # see #3135: the typed phrase, once, before any repository is touched;
        # a wrong phrase or EOF exits 2 from the gate.
        import _gate
        _gate.require_confirmation(OPERATION, args.owner)

    if args.repo:
        repos = [args.repo]
    else:
        repos = sorted(TARGET_REPOS)

    print(f"Target repos: {len(repos)}")
    print()

    results = {}
    for repo_name in repos:
        print(f"  [{repo_name}] Processing...")
        try:
            status = cleanup_repo(args.owner, repo_name, dry_run)
            results[repo_name] = status
            print(f"  [{repo_name}] {status}")
        except Exception as e:  # noqa: BLE001
            cause = f"{type(e).__name__}: {e}"
            results[repo_name] = f"ERROR: {cause}"
            print(
                f"ERROR: [{repo_name}] quality-hook cleanup failed (inspect repo/GitHub for partial issue/branch state): {cause}",
                file=sys.stderr,
            )
            alert.alert_operator(
                what=f"Quality-hook cleanup failed for {repo_name}",
                where="tools/batch_cleanup_quality_hooks.py:main",
                cause=cause,
                consequence="repo left in possible partial state; run will exit 1",
                repo=repo_name,
            )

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
        msg = f"ERROR: quality-hook cleanup finished with {errors} error(s) out of {len(results)} repo(s)"
        print(msg, file=sys.stderr)
        alert.alert_operator(
            what="batch_cleanup_quality_hooks completed with errors",
            where="tools/batch_cleanup_quality_hooks.py:main",
            cause=msg,
            consequence="batch_cleanup_quality_hooks exited 1",
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
