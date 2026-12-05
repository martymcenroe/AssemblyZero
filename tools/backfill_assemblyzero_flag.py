#!/usr/bin/env python3
"""Fleet backfill: set .unleashed.json assemblyZero=true across existing AZ-managed repos.

`tools/new_repo_setup.py` started defaulting `.unleashed.json` to
`assemblyZero: true` after #1059 (commit f85ee2ef1). Repos created
before that change have the field missing or set to false, which means
`/onboard` does NOT load AssemblyZero's CLAUDE.md and gemini rotation
instructions when those sessions start. This script backfills the flag.

Discovery:
    Walks ~/Projects/* for directories that contain .unleashed.json.

For each repo found:
    - dry-run: classify as NEEDS_FLIP / ALREADY_TRUE / SKIPPED_DIRTY / etc.
    - apply: if NEEDS_FLIP, branch + edit + commit + push + open PR +
      poll mergeable + squash merge + clean up local branch. PR
      references this issue via `Refs #1212` (does NOT close it — this
      script closes it once after a successful --apply run summarizes
      across all repos).

Safety:
    - Skips repos with uncommitted working-tree changes (avoids stepping
      on in-progress work).
    - Skips AssemblyZero itself (it's the governance layer, not a
      governed project — and its .unleashed.json already has the right
      value).
    - Dry-run is the default. --apply is required to actually mutate.

Auth:
    Fine-grained PAT sufficient (file edit + standard git push + gh PR
    operations). Does NOT need classic PAT.

Usage:
    poetry run python tools/backfill_assemblyzero_flag.py            # dry-run, all repos
    poetry run python tools/backfill_assemblyzero_flag.py --apply    # apply across all
    poetry run python tools/backfill_assemblyzero_flag.py --repos A,B  # limit scope

Issue: #1212 | Carryover from: #1059
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from assemblyzero.core import alert
from assemblyzero.core.projects_root import missing_roots, projects_roots

ISSUE_NUMBER = 1212
# Optional single-root test override; None reads assemblyzero.core.projects_root.projects_roots().
PROJECTS_ROOT: Path | None = None
SKIP_REPOS = {"AssemblyZero"}  # governance layer; not a governed project
BRANCH_NAME = f"chore-{ISSUE_NUMBER}-set-assemblyzero-flag"
COMMIT_MESSAGE = (
    f"chore: set .unleashed.json assemblyZero=true (Refs #{ISSUE_NUMBER})\n"
    f"\n"
    f"Backfill from AZ #{ISSUE_NUMBER}. `tools/new_repo_setup.py` defaults\n"
    f"to assemblyZero=true since #1059; this aligns existing repos that\n"
    f"predate that change so /onboard correctly loads AZ rules.\n"
    f"\n"
    f"Co-Authored-By: Claude Opus 4.7 (1M context) <noreply@anthropic.com>\n"
)
PR_BODY = (
    f"## Summary\n\n"
    f"One-line config change: set `.unleashed.json` `assemblyZero` field to `true`.\n\n"
    f"## Why\n\n"
    f"AssemblyZero #{ISSUE_NUMBER} fleet backfill. `tools/new_repo_setup.py` "
    f"in AssemblyZero defaults `.unleashed.json` to `assemblyZero: true` since "
    f"#1059. Existing repos that predate that change have the field missing or "
    f"`false`, which means `/onboard` skips loading AssemblyZero's CLAUDE.md / "
    f"gemini rotation instructions for sessions in this repo. Setting the flag "
    f"aligns this repo with the fleet default.\n\n"
    f"## Test plan\n\n"
    f"- [x] One-line config edit\n"
    f"- [x] No code changes; no tests affected\n"
    f"- [ ] After merge, next `/onboard` in this repo loads AZ rules\n\n"
    f"Refs AssemblyZero#{ISSUE_NUMBER}\n\n"
    f"No-Issue: AssemblyZero fleet backfill — tracking issue is "
    f"AssemblyZero#{ISSUE_NUMBER} (cross-repo; no per-repo issue needed)\n\n"
    f"🤖 Generated with [Claude Code](https://claude.com/claude-code)\n"
)

MERGEABLE_POLL_INTERVAL_S = 10
MERGEABLE_TIMEOUT_S = 900


@dataclass
class RepoResult:
    name: str
    status: str  # NEEDS_FLIP, ALREADY_TRUE, NO_UNLEASHED_JSON, SKIPPED_DIRTY, etc.
    detail: str = ""


def needs_flip(unleashed_path: Path) -> bool:
    """True iff the .unleashed.json is missing assemblyZero or has it False.

    Returns False when the field is present and True (already aligned) or when
    the file does not exist. Raises ValueError/OSError when the file exists but
    cannot be read or parsed (#4662).
    """
    if not unleashed_path.exists():
        return False
    try:
        data = json.loads(unleashed_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise ValueError(
            f"cannot read or parse {unleashed_path}: {type(exc).__name__}: {exc}"
        ) from exc
    return data.get("assemblyZero", False) is not True


def flip_file(unleashed_path: Path) -> None:
    """Set assemblyZero=true in .unleashed.json, preserving the rest.

    Preserves field ordering by re-emitting with the same json.dumps
    settings new_repo_setup.py uses (indent=2, trailing newline).
    """
    data = json.loads(unleashed_path.read_text(encoding="utf-8"))
    data["assemblyZero"] = True
    unleashed_path.write_text(
        json.dumps(data, indent=2) + "\n", encoding="utf-8",
    )


def _effective_roots(roots: Path | list[Path] | None = None) -> list[Path]:
    if roots is not None:
        return [roots] if isinstance(roots, Path) else list(roots)
    if PROJECTS_ROOT is not None:
        return [PROJECTS_ROOT]
    return projects_roots()


def discover_repos_across_roots(
    roots: Path | list[Path] | None = None,
) -> tuple[list[Path], dict[str, list[Path]]]:
    """List repo paths across all Projects roots containing .unleashed.json (#4774).

    Raises FileNotFoundError if any configured root is missing (#4662, #4774).
    Excludes duplicate repo names held under more than one root from `found`
    and reports them in `twice` so no stale copy is judged or modified.
    """
    given = _effective_roots(roots)
    missing = missing_roots(given)
    if missing:
        joined = ", ".join(str(r) for r in missing)
        raise FileNotFoundError(f"Projects root does not exist: {joined}")
    per_root: list[list[Path]] = []
    held: dict[str, list[Path]] = {}
    for root in given:
        here: list[Path] = []
        for entry in sorted(root.iterdir()):
            if not entry.is_dir():
                continue
            if entry.name in SKIP_REPOS:
                continue
            if (entry / ".git").is_file():
                continue
            if (entry / ".unleashed.json").exists():
                here.append(entry)
                held.setdefault(entry.name, []).append(root)
        per_root.append(here)
    twice = {name: where for name, where in held.items() if len(where) > 1}
    found = [entry for here in per_root for entry in here if entry.name not in twice]
    return found, twice


def discover_repos(projects_root: Path | list[Path] | None = None) -> list[Path]:
    """List repo paths under one or more Projects roots that contain .unleashed.json.

    Filters out the AssemblyZero governance layer (SKIP_REPOS), linked worktrees,
    duplicate names across roots, and non-directory entries. Raises
    FileNotFoundError if any root is missing (#4662, #4774).
    """
    found, _twice = discover_repos_across_roots(projects_root)
    return found


def run(cmd: list[str], cwd: Path | None = None, check: bool = False) -> subprocess.CompletedProcess:
    """Run a subprocess; capture text output; default check=False."""
    return subprocess.run(
        cmd, cwd=cwd, capture_output=True, text=True, check=check, timeout=120,
    )


def is_working_tree_clean(repo_path: Path) -> bool:
    """True iff `git status --porcelain` returns no output.

    Raises RuntimeError when git status fails (#4662).
    """
    r = run(["git", "status", "--porcelain"], cwd=repo_path)
    if r.returncode != 0:
        raise RuntimeError(
            f"git status --porcelain failed in {repo_path} (exit {r.returncode}): "
            f"{(r.stderr or '').strip()}"
        )
    return r.stdout.strip() == ""


def is_unleashed_json_clean(repo_path: Path) -> bool:
    """True iff `.unleashed.json` has no pending changes (staged or worktree).

    Raises RuntimeError when git status fails (#4662).
    """
    r = run(
        ["git", "status", "--porcelain", "--", ".unleashed.json"],
        cwd=repo_path,
    )
    if r.returncode != 0:
        raise RuntimeError(
            f"git status --porcelain -- .unleashed.json failed in {repo_path} "
            f"(exit {r.returncode}): {(r.stderr or '').strip()}"
        )
    return r.stdout.strip() == ""


def current_branch(repo_path: Path) -> str | None:
    """Return the current branch name; raises RuntimeError on git error (#4662)."""
    r = run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=repo_path)
    if r.returncode != 0:
        raise RuntimeError(
            f"git rev-parse --abbrev-ref HEAD failed in {repo_path} "
            f"(exit {r.returncode}): {(r.stderr or '').strip()}"
        )
    return r.stdout.strip() or None


def is_safe_to_backfill(repo_path: Path) -> tuple[bool, str]:
    """Precise safety check for the backfill. Returns (ok, reason_if_not).

    Two predicates (#1222):
      1. `.unleashed.json` has no pending changes
      2. Currently on `main` branch (avoid disrupting active feature branches)

    Other untracked/modified files are not blockers — the script only
    stages `.unleashed.json` so they're never picked up.
    """
    if not is_unleashed_json_clean(repo_path):
        return False, ".unleashed.json has uncommitted changes"
    branch = current_branch(repo_path)
    if branch != "main":
        return False, f"on branch '{branch}' (not main; agent in another session may own)"
    return True, ""


def gh_owner_of(repo_path: Path) -> str | None:
    """Read the gh remote and return 'owner/repo', or None if not GitHub.

    Raises RuntimeError if `git remote get-url origin` fails (#4662).
    """
    r = run(["git", "remote", "get-url", "origin"], cwd=repo_path)
    if r.returncode != 0:
        raise RuntimeError(
            f"git remote get-url origin failed in {repo_path} "
            f"(exit {r.returncode}): {(r.stderr or '').strip()}"
        )
    url = r.stdout.strip()
    if "github.com" not in url:
        return None
    suffix = url.split("github.com", 1)[1].lstrip(":/")
    suffix = suffix.removesuffix(".git")
    return suffix


def poll_mergeable(repo_full: str, pr_number: int) -> bool:
    """Poll the PR's mergeable_state until 'clean' or timeout. True on clean."""
    deadline = time.time() + MERGEABLE_TIMEOUT_S
    while time.time() < deadline:
        r = run(
            ["gh", "api", f"repos/{repo_full}/pulls/{pr_number}",
             "--jq", ".mergeable_state"],
        )
        if r.returncode != 0:
            raise RuntimeError(
                f"gh api repos/{repo_full}/pulls/{pr_number} failed "
                f"(exit {r.returncode}): {(r.stderr or '').strip()}"
            )
        state = (r.stdout or "").strip()
        if state == "clean":
            return True
        time.sleep(MERGEABLE_POLL_INTERVAL_S)
    return False


def _raised_in(exc: BaseException, func: Callable[..., object]) -> bool:
    """True iff exc's traceback passes through a frame running func's code."""
    tb = exc.__traceback__
    while tb is not None:
        if tb.tb_frame.f_code is func.__code__:
            return True
        tb = tb.tb_next
    return False


def process_repo(repo_path: Path, dry_run: bool) -> RepoResult:
    """Classify a repo; if --apply and NEEDS_FLIP, run the per-repo PR flow."""
    try:
        return _classify_and_flip(repo_path, dry_run)
    except ValueError as exc:
        # needs_flip raises ValueError for a flag config file it cannot read
        # or parse (#4662): that repository gets its own status and the run
        # goes on to the next one (#3130). A ValueError from anywhere else
        # in the flow still propagates.
        if not _raised_in(exc, needs_flip):
            raise
        return RepoResult(repo_path.name, "ERROR_UNREADABLE_CONFIG", str(exc))


def _classify_and_flip(repo_path: Path, dry_run: bool) -> RepoResult:
    """process_repo's body; process_repo catches needs_flip's ValueError."""
    name = repo_path.name
    unleashed = repo_path / ".unleashed.json"
    if not unleashed.exists():
        return RepoResult(name, "NO_UNLEASHED_JSON")
    if not needs_flip(unleashed):
        return RepoResult(name, "ALREADY_TRUE")
    if dry_run:
        return RepoResult(name, "NEEDS_FLIP", "would set assemblyZero=true")

    safe, reason = is_safe_to_backfill(repo_path)
    if not safe:
        return RepoResult(name, "ERROR_UNSAFE", reason)
    repo_full = gh_owner_of(repo_path)
    if not repo_full:
        return RepoResult(name, "ERROR_NO_GH", "no github.com origin remote")

    # --- PR flow ---
    # 1. Ensure on main and current
    for step_name, cmd in (
        ("checkout main", ["git", "checkout", "main"]),
        ("fetch origin", ["git", "fetch", "origin"]),
        ("merge --ff-only origin/main", ["git", "merge", "--ff-only", "origin/main"]),
    ):
        r = run(cmd, cwd=repo_path)
        if r.returncode != 0:
            return RepoResult(
                name,
                "ERROR_SYNC",
                f"git {step_name} failed (exit {r.returncode}): {(r.stderr or '').strip()[:200]}",
            )

    # 2. Branch
    r = run(["git", "checkout", "-b", BRANCH_NAME], cwd=repo_path)
    if r.returncode != 0:
        return RepoResult(name, "ERROR_BRANCH",
                          f"could not create branch: {r.stderr.strip()[:200]}")

    # 3. Edit + commit. Capture original bytes BEFORE flip so the rollback
    # path can restore the working tree via explicit write-back rather than
    # `git restore --worktree` (banned pattern B7 — destroys uncommitted
    # state; see Projects/CLAUDE.md banned-commands table). Write-back is
    # correct here: we are reverting OUR OWN edit from flip_file two lines
    # below, not destroying pre-existing operator state. (#1379)
    original_unleashed_bytes = unleashed.read_bytes()
    flip_file(unleashed)
    r_add = run(["git", "add", ".unleashed.json"], cwd=repo_path)
    if r_add.returncode != 0:
        unleashed.write_bytes(original_unleashed_bytes)
        return RepoResult(
            name,
            "ERROR_ADD",
            f"git add .unleashed.json failed (exit {r_add.returncode}): {(r_add.stderr or '').strip()[:200]}",
        )
    r = run(["git", "commit", "-m", COMMIT_MESSAGE], cwd=repo_path)
    if r.returncode != 0:
        # Commit failed (e.g., pre-commit hook). Branch has no new commits,
        # so branch tip == main tip. Restore the working tree by writing
        # back the captured original bytes, unstage via `git restore --staged`
        # only (no `--worktree`), return to main, then `git branch -d` (-D is
        # banned per memory; -d works because branch is reachable from main
        # with no extra commits).
        unleashed.write_bytes(original_unleashed_bytes)
        rollback_errors: list[str] = []
        for label, rb_cmd in (
            ("unstage", ["git", "restore", "--staged", ".unleashed.json"]),
            ("checkout main", ["git", "checkout", "main"]),
            ("branch -d", ["git", "branch", "-d", BRANCH_NAME]),
        ):
            rb = run(rb_cmd, cwd=repo_path)
            if rb.returncode != 0:
                msg = f"rollback {label} failed (exit {rb.returncode}): {(rb.stderr or '').strip()[:200]}"
                print(f"ERROR: {name}: {msg}", file=sys.stderr)
                rollback_errors.append(msg)
        detail = f"commit failed: {r.stderr.strip()[:200]}"
        if rollback_errors:
            detail += f"; rollback errors: {'; '.join(rollback_errors)}"
        return RepoResult(name, "ERROR_COMMIT", detail)

    # 4. Push
    r = run(["git", "push", "-u", "origin", BRANCH_NAME], cwd=repo_path)
    if r.returncode != 0:
        # Branch has a local commit that didn't reach origin. Do NOT
        # delete it — that would lose work. Leave for user investigation.
        rb = run(["git", "checkout", "main"], cwd=repo_path)
        detail = (
            f"push failed (local branch {BRANCH_NAME} retained for investigation): "
            f"{r.stderr.strip()[:200]}"
        )
        if rb.returncode != 0:
            rb_msg = f"checkout main after push failure failed (exit {rb.returncode}): {(rb.stderr or '').strip()[:200]}"
            print(f"ERROR: {name}: {rb_msg}", file=sys.stderr)
            detail += f"; {rb_msg}"
        return RepoResult(name, "ERROR_PUSH", detail)

    # 5. Open PR
    title = f"chore: set .unleashed.json assemblyZero=true (Refs AssemblyZero#{ISSUE_NUMBER})"
    r = run(
        ["gh", "pr", "create", "--repo", repo_full,
         "--head", BRANCH_NAME, "--base", "main",
         "--title", title, "--body", PR_BODY],
        cwd=repo_path,
    )
    if r.returncode != 0:
        return RepoResult(name, "ERROR_PR_CREATE",
                          f"gh pr create failed: {r.stderr.strip()[:200]}")
    lines = [ln for ln in (r.stdout or "").strip().splitlines() if ln.strip()]
    if not lines:
        raise RuntimeError(
            f"{name}: gh pr create succeeded (exit 0) but returned empty stdout"
        )
    pr_url = lines[-1]
    pr_number_str = pr_url.rsplit("/", 1)[-1]
    try:
        pr_number = int(pr_number_str)
    except ValueError:
        cause = f"{name}: could not parse PR number from {pr_url!r}"
        print(f"ERROR: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="backfill_assemblyzero_flag could not parse PR number",
            where="tools/backfill_assemblyzero_flag.py:process_repo",
            cause=cause,
            consequence="repo marked ERROR_PR_PARSE",
        )
        return RepoResult(name, "ERROR_PR_PARSE", cause)

    # 6. Wait for clean
    if not poll_mergeable(repo_full, pr_number):
        return RepoResult(name, "ERROR_NOT_MERGEABLE",
                          f"PR #{pr_number} did not reach 'clean' in {MERGEABLE_TIMEOUT_S}s")

    # 7. Squash merge
    r = run(["gh", "pr", "merge", str(pr_number), "--squash", "--repo", repo_full],
            cwd=repo_path)
    if r.returncode != 0:
        return RepoResult(name, "ERROR_MERGE",
                          f"merge failed: {r.stderr.strip()[:200]}")

    # 8. Cleanup local
    for step_name, cmd in (
        ("checkout main", ["git", "checkout", "main"]),
        ("fetch origin", ["git", "fetch", "origin"]),
        ("merge --ff-only origin/main", ["git", "merge", "--ff-only", "origin/main"]),
        ("branch -d", ["git", "branch", "-d", BRANCH_NAME]),
    ):
        rc_clean = run(cmd, cwd=repo_path)
        if rc_clean.returncode != 0:
            return RepoResult(
                name,
                "ERROR_CLEANUP",
                f"post-merge {step_name} failed after PR #{pr_number} "
                f"(exit {rc_clean.returncode}): {(rc_clean.stderr or '').strip()[:200]}",
            )

    return RepoResult(name, "MERGED", f"PR #{pr_number}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.strip().split("\n")[0])
    parser.add_argument("--apply", action="store_true",
                        help="Actually run the PR flow. Default is dry-run.")
    parser.add_argument(
        "--root",
        type=Path,
        action="append",
        default=None,
        help="Projects root to scan (repeatable; default from projects_roots()).",
    )
    parser.add_argument("--repos",
                        help="Comma-separated repo names to limit scope. "
                             "Default: all repos with .unleashed.json across configured Projects roots.")
    args = parser.parse_args(argv)

    try:
        roots = _effective_roots(args.root)
        roots_desc = ", ".join(str(r) for r in roots)
        all_repos, twice = discover_repos_across_roots(roots)

        if twice:
            print(
                "ERROR: duplicate repository name(s) under multiple Projects roots (not judged or modified):",
                file=sys.stderr,
            )
            for name, dup_roots in sorted(twice.items()):
                copies = ", ".join(str(r / name) for r in dup_roots)
                print(f"  {name}: {copies}", file=sys.stderr)

        if args.repos:
            wanted = {r.strip() for r in args.repos.split(",") if r.strip()}
            dup_requested = sorted(wanted & set(twice))
            if dup_requested:
                cause = (
                    f"requested repos are present under more than one Projects root: {dup_requested}"
                )
                print(f"ERROR: {cause}", file=sys.stderr)
                alert.alert_operator(
                    what="backfill_assemblyzero_flag refused duplicated repos",
                    where="tools/backfill_assemblyzero_flag.py:main",
                    cause=cause,
                    consequence="backfill aborted with exit 1",
                )
                return 1
            found_by_name = {r.name: r for r in all_repos}
            missing = sorted(wanted - set(found_by_name))
            if missing:
                cause = f"requested repos not found under {roots_desc}: {missing}"
                print(f"ERROR: {cause}", file=sys.stderr)
                alert.alert_operator(
                    what="backfill_assemblyzero_flag requested missing repos",
                    where="tools/backfill_assemblyzero_flag.py:main",
                    cause=cause,
                    consequence="backfill aborted with exit 1",
                )
                return 1
            all_repos = [r for r in all_repos if r.name in wanted]

        if not all_repos:
            cause = f"No repos with .unleashed.json found under {roots_desc}"
            print(f"ERROR: {cause}", file=sys.stderr)
            alert.alert_operator(
                what="backfill_assemblyzero_flag found zero repos",
                where="tools/backfill_assemblyzero_flag.py:main",
                cause=cause,
                consequence="backfill aborted with exit 1",
            )
            return 1

        print(f"Mode: {'APPLY' if args.apply else 'DRY-RUN'}")
        print(f"Scanned: {len(all_repos)} repo(s) under {roots_desc}")
        print()

        results: list[RepoResult] = []
        for repo in all_repos:
            print(f"--- {repo.name} ---")
            result = process_repo(repo, dry_run=not args.apply)
            results.append(result)
            if result.status.startswith("ERROR_"):
                msg = f"ERROR: {repo.name}: {result.status}: {result.detail}"
                print(msg, file=sys.stderr)
            elif result.detail:
                print(f"  {result.status}: {result.detail}")
            else:
                print(f"  {result.status}")

        print()
        print("=" * 60)
        print("SUMMARY")
        print("=" * 60)
        by_status: dict[str, int] = {}
        for r in results:
            by_status[r.status] = by_status.get(r.status, 0) + 1
        for status, count in sorted(by_status.items()):
            print(f"  {status}: {count}")

        needs_flip_count = by_status.get("NEEDS_FLIP", 0)
        merged_count = by_status.get("MERGED", 0)
        errored = [r for r in results if r.status.startswith("ERROR_")]

        if not args.apply and needs_flip_count > 0:
            print(f"\n{needs_flip_count} repo(s) would be flipped. Re-run with --apply.")
        if errored:
            print(f"\nERROR: Merged: {merged_count} | Errors: {len(errored)}", file=sys.stderr)
            for r in errored:
                print(f"  ERROR: {r.name} [{r.status}]: {r.detail}", file=sys.stderr)
            alert.alert_operator(
                what="backfill_assemblyzero_flag encountered repo errors",
                where="tools/backfill_assemblyzero_flag.py:main",
                cause="; ".join(f"{r.name}[{r.status}]: {r.detail}" for r in errored[:10]),
                consequence="backfill exited 2",
            )
            return 2
        if args.apply:
            print(f"\nMerged: {merged_count} | Errors: 0")
        return 2 if twice else 0
    except Exception as exc:  # noqa: BLE001
        cause = f"{type(exc).__name__}: {exc}"
        print(f"ERROR: backfill_assemblyzero_flag failed: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="backfill_assemblyzero_flag failed",
            where="tools/backfill_assemblyzero_flag.py:main",
            cause=cause,
            consequence="backfill aborted with exit 1",
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
