#!/usr/bin/env python3
"""DEPRECATED: Batch deploy security hooks to all GitHub repos.

As of #872, secret-guard.sh and bash-gate.sh are registered globally in
~/.claude/settings.json pointing to ~/.claude/hooks/. Per-repo deployment
is no longer needed. Use batch_cleanup_security_hooks.py to remove stale
per-repo copies.

This script is kept for reference only. Run as a script, it refuses: it
prints a DEPRECATED error to stderr and exits 1 before parsing any argument,
cloning, or calling git or gh (#3137). main() stays importable so its tests
still drive it.

Usage: none. Running the script is refused (#3137). main() itself is a dry
run unless --execute is given, which asks for the typed phrase
`approve forbidden deploy-hooks for <owner>` from tools/_gate.py (see #3135).
"""

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from assemblyzero.core import alert
from assemblyzero.core.projects_root import REPO_ROOT, locate_repo, projects_roots

# Optional single-root test override; None reads assemblyzero.core.projects_root.projects_roots().
PROJECTS_ROOT: Path | None = None
ASSEMBLY_ZERO = REPO_ROOT
HOOKS_SOURCE = ASSEMBLY_ZERO / ".claude" / "hooks"

# The operation token in the --execute gate phrase (tools/_gate.py; see #3135).
OPERATION = "deploy-hooks"

# Already patched -- skip these
ALREADY_PATCHED = {"AssemblyZero", "Aletheia", "Talos", "Hermes", "Agora"}

# Hook files to deploy
HOOK_FILES = ["secret-guard.sh", "bash-gate.sh"]

ISSUE_TITLE = "Deploy security hooks: secret-guard.sh + bash-gate.sh"
ISSUE_BODY = """\
## Summary

Deploy canonical security hooks from AssemblyZero:
- `secret-guard.sh` -- blocks agent access to `.env`, `.dev.vars`, `.aws/credentials`
- `bash-gate.sh` -- blocks chain operators and destructive git commands

## Context

All repos must have baseline agent protection hooks. This is part of a
cross-repo security hardening effort tracked in AssemblyZero #696, #697.
"""

BRANCH_PREFIX = "deploy-security-hooks"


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
    refuses it ("pathspec did not match"), and it holds nothing to stage.
    Returns the paths passed to ``git add``; an empty list stages nothing.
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


def list_repos(owner: str) -> list[str]:
    """List all non-archived repos for the owner."""
    result = run([
        "gh", "repo", "list", owner,
        "--limit", "200", "--no-archived",
        "--json", "name", "--jq", ".[].name"
    ])
    return [r.strip() for r in result.stdout.strip().split("\n") if r.strip()]


def repo_has_hooks(repo_path: Path) -> bool:
    """Check if a repo already has both hook files and settings configured."""
    hooks_dir = repo_path / ".claude" / "hooks"
    settings_file = repo_path / ".claude" / "settings.json"

    has_files = all((hooks_dir / f).exists() for f in HOOK_FILES)
    if not has_files:
        return False

    if not settings_file.exists():
        return False

    try:
        settings = json.loads(settings_file.read_text(encoding="utf-8"))
        hooks = settings.get("hooks", {}).get("PreToolUse", [])
        has_secret_guard = False
        has_bash_gate = False
        for matcher_block in hooks:
            for hook in matcher_block.get("hooks", []):
                cmd = hook.get("command", "")
                if "secret-guard.sh" in cmd:
                    has_secret_guard = True
                if "bash-gate.sh" in cmd:
                    has_bash_gate = True
        return has_secret_guard and has_bash_gate
    except (json.JSONDecodeError, KeyError, AttributeError) as exc:
        msg = f"ERROR: malformed settings.json at {settings_file}: {type(exc).__name__}: {exc}"
        print(msg, file=sys.stderr)
        alert.alert_operator(
            what="Malformed settings.json in batch_deploy_hooks.repo_has_hooks",
            where="tools/batch_deploy_hooks.py:repo_has_hooks",
            cause=msg,
            consequence="refused to treat repo as unpatched; raised ValueError",
            repo=str(repo_path),
        )
        raise ValueError(msg) from exc


def ensure_cloned(
    owner: str,
    repo_name: str,
    *,
    roots: list[Path] | None = None,
) -> Path:
    """Ensure repo is cloned locally, locating across all Projects roots (#4774)."""
    effective_roots = (
        list(roots)
        if roots is not None
        else ([PROJECTS_ROOT] if PROJECTS_ROOT is not None else projects_roots())
    )
    repo_path = locate_repo(repo_name, roots=effective_roots)
    if repo_path.exists() and (repo_path / ".git").exists():
        return repo_path

    # Clone it
    print(f"    Cloning {owner}/{repo_name}...")
    run(["git", "clone", f"https://github.com/{owner}/{repo_name}.git",
         str(repo_path)])
    return repo_path


def get_default_branch(repo_path: Path) -> str:
    """Get the default branch name (main or master). Raises if neither exists."""
    for branch in ["main", "master"]:
        check = run(
            ["git", "rev-parse", "--verify", branch],
            cwd=str(repo_path), check=False
        )
        if check.returncode == 0:
            return branch

    msg = f"ERROR: neither 'main' nor 'master' branch exists in {repo_path}"
    print(msg, file=sys.stderr)
    alert.alert_operator(
        what="No default branch (main/master) found in batch_deploy_hooks",
        where="tools/batch_deploy_hooks.py:get_default_branch",
        cause=msg,
        consequence="refused to fall back to HEAD; raised RuntimeError",
        repo=str(repo_path),
    )
    raise RuntimeError(msg)


def generate_settings_json(existing_settings: dict | None) -> dict:
    """Generate or merge settings.json with hook configuration."""
    hook_entries = [
        {
            "type": "command",
            "command": "bash \"$CLAUDE_PROJECT_DIR/.claude/hooks/secret-guard.sh\"",
            "timeout": 5,
            "description": "Secret File Guard (blocks access to .env, credentials)"
        },
        {
            "type": "command",
            "command": "bash \"$CLAUDE_PROJECT_DIR/.claude/hooks/bash-gate.sh\"",
            "timeout": 5,
            "description": "Bash Command Gate (blocks &&, |, ;)"
        }
    ]

    bash_matcher = {
        "matcher": "Bash",
        "hooks": hook_entries
    }

    if existing_settings is None:
        return {
            "hooks": {
                "PreToolUse": [bash_matcher],
                "PostToolUse": []
            }
        }

    # Merge into existing settings
    settings = json.loads(json.dumps(existing_settings))  # deep copy
    hooks = settings.setdefault("hooks", {})
    pre_tool_use = hooks.setdefault("PreToolUse", [])

    # Find existing Bash matcher
    bash_block = None
    for block in pre_tool_use:
        if block.get("matcher") == "Bash":
            bash_block = block
            break

    if bash_block is None:
        # Add new Bash matcher
        pre_tool_use.insert(0, bash_matcher)
    else:
        # Add missing hooks to existing Bash matcher
        existing_commands = {h.get("command", "") for h in bash_block.get("hooks", [])}
        for entry in hook_entries:
            if entry["command"] not in existing_commands:
                bash_block["hooks"].insert(0, entry)

    return settings


def deploy_to_repo(owner: str, repo_name: str, dry_run: bool) -> str:
    """Deploy hooks to a single repo. Returns status string."""
    if dry_run:
        # #3137: a dry run never clones. Locate the repo the way ensure_cloned does.
        roots = [PROJECTS_ROOT] if PROJECTS_ROOT is not None else projects_roots()
        local_path = locate_repo(repo_name, roots=roots)
        if not (local_path.exists() and (local_path / ".git").exists()):
            return "WOULD DEPLOY (not cloned; a dry run does not clone)"

    repo_path = ensure_cloned(owner, repo_name)

    # Check if already fully patched
    if repo_has_hooks(repo_path):
        return "SKIP (already patched)"

    if dry_run:
        return "WOULD DEPLOY"

    default_branch = get_default_branch(repo_path)

    # Make sure we're on default branch and up to date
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

    # Create branch
    run(["git", "checkout", "-b", branch_name], cwd=str(repo_path))

    # Create .claude/hooks/ directory
    hooks_dir = repo_path / ".claude" / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)

    # Copy hook files
    for hook_file in HOOK_FILES:
        src = HOOKS_SOURCE / hook_file
        dst = hooks_dir / hook_file
        shutil.copy2(str(src), str(dst))

    # Generate/merge settings.json
    settings_path = repo_path / ".claude" / "settings.json"
    existing_settings = None
    if settings_path.exists():
        try:
            existing_settings = json.loads(
                settings_path.read_text(encoding="utf-8")
            )
        except json.JSONDecodeError as exc:
            msg = f"ERROR: existing settings.json at {settings_path} is malformed: {exc}"
            print(msg, file=sys.stderr)
            alert.alert_operator(
                what="Refused to overwrite malformed settings.json in batch_deploy_hooks",
                where="tools/batch_deploy_hooks.py:deploy_to_repo",
                cause=msg,
                consequence="refused to overwrite existing settings; raised ValueError",
                repo=str(repo_path),
            )
            raise ValueError(msg) from exc

    new_settings = generate_settings_json(existing_settings)
    settings_path.write_text(
        json.dumps(new_settings, indent=2) + "\n",
        encoding="utf-8"
    )

    # Stage and commit only the paths this tool wrote, by name (#3134): any
    # other work under .claude/ (a concurrent session's) stays out of the commit.
    staged = stage_changed_paths(
        repo_path,
        [f".claude/hooks/{name}" for name in HOOK_FILES] + [".claude/settings.json"],
    )

    commit_msg = (
        f"fix: deploy security hooks (close #{issue_number})\n\n"
        f"- Add secret-guard.sh (blocks .env, .dev.vars, .aws/credentials access)\n"
        f"- Add bash-gate.sh (blocks chain operators and destructive git)\n"
        f"- Configure hooks in .claude/settings.json\n\n"
        f"Upstream: AssemblyZero #696, #697\n\n"
        f"Co-Authored-By: Claude Opus 4.6 <noreply@anthropic.com>"
    )
    run(["git", "commit", "-m", commit_msg, "--", *staged], cwd=str(repo_path))

    # Push
    run(["git", "push", "-u", "origin", "HEAD"], cwd=str(repo_path))

    # Create PR
    pr_body = (
        f"## Summary\n\n"
        f"- Add `secret-guard.sh` -- blocks agent access to `.env`, `.dev.vars`, `.aws/credentials`\n"
        f"- Add `bash-gate.sh` -- blocks chain operators and destructive git commands\n"
        f"- Configure hooks in `.claude/settings.json`\n\n"
        f"Closes #{issue_number}\n"
        f"Upstream: AssemblyZero #696, #697\n\n"
        f"## Test plan\n\n"
        f"- [ ] Run `github_protection_audit.py --hooks` -- verify PASS\n\n"
        f"Generated with [Claude Code](https://claude.com/claude-code)"
    )
    result = run([
        "gh", "pr", "create",
        "--repo", f"{owner}/{repo_name}",
        "--title", f"Deploy security hooks: secret-guard.sh + bash-gate.sh (#{issue_number})",
        "--body", pr_body
    ], cwd=str(repo_path))
    pr_url = result.stdout.strip()

    # Switch back to default branch
    run(["git", "checkout", default_branch], cwd=str(repo_path))

    return f"DEPLOYED -- Issue #{issue_number}, PR {pr_url}"


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="Batch deploy security hooks")
    parser.add_argument("--owner", default="martymcenroe", help="GitHub owner")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--execute", action="store_true",
                      help="Make the changes (asks for a typed confirmation phrase); "
                           "without it nothing is changed")
    mode.add_argument("--dry-run", action="store_true",
                      help="Accepted alias for the default dry run")
    parser.add_argument("--repo", help="Deploy to a single repo (for testing)")
    args = parser.parse_args(argv)
    dry_run = not args.execute

    banner = "DRY RUN (default; pass --execute to make changes)" if dry_run else "EXECUTE"
    print(f"Batch Hook Deployment -- {banner}")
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
        repos = list_repos(args.owner)

    print(f"Found {len(repos)} repos")
    print()

    results = {}
    for repo_name in sorted(repos):
        if repo_name in ALREADY_PATCHED:
            results[repo_name] = "SKIP (already patched)"
            print(f"  [{repo_name}] SKIP (already patched)")
            continue

        print(f"  [{repo_name}] Processing...")
        try:
            status = deploy_to_repo(args.owner, repo_name, dry_run)
            results[repo_name] = status
            print(f"  [{repo_name}] {status}")
        except Exception as e:  # noqa: BLE001
            cause = f"{type(e).__name__}: {e}"
            results[repo_name] = f"ERROR: {cause}"
            print(
                f"ERROR: [{repo_name}] hook deploy failed (inspect repo/GitHub for partial state): {cause}",
                file=sys.stderr,
            )
            alert.alert_operator(
                what=f"batch_deploy_hooks failed for {repo_name}",
                where="tools/batch_deploy_hooks.py:main",
                cause=cause,
                consequence="repo left in possible partial state; run will exit 1",
                repo=repo_name,
            )

    # Summary
    print()
    print("=" * 60)
    print("SUMMARY")
    print("=" * 60)
    deployed = sum(1 for v in results.values() if v.startswith("DEPLOYED"))
    skipped = sum(1 for v in results.values() if v.startswith("SKIP"))
    would = sum(1 for v in results.values() if v.startswith("WOULD"))
    errors = sum(1 for v in results.values() if v.startswith("ERROR"))
    print(f"  Deployed: {deployed}")
    print(f"  Skipped:  {skipped}")
    print(f"  Would:    {would}")
    print(f"  Errors:   {errors}")
    print(f"  Total:    {len(results)}")

    if errors:
        print("\nERRORS:", file=sys.stderr)
        for repo, status in sorted(results.items()):
            if status.startswith("ERROR"):
                print(f"  ERROR: {repo}: {status}", file=sys.stderr)
        alert.alert_operator(
            what="batch_deploy_hooks completed with errors",
            where="tools/batch_deploy_hooks.py:main",
            cause=f"{errors} of {len(results)} repo(s) failed",
            consequence="batch_deploy_hooks exited 1",
        )
        return 1

    return 0


def refuse_deprecated() -> int:
    """The script entry of a deprecated tool: refuse, run nothing (#3137)."""
    print(
        "ERROR: batch_deploy_hooks.py is DEPRECATED (#872); "
        "use batch_cleanup_security_hooks.py",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(refuse_deprecated())
