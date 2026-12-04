#!/usr/bin/env python3
"""Re-establish a speedrun attempt branch so the next roll starts from zero (#1986).

`speedrun_reset.py` cleans per-ISSUE debris and deliberately never touches the
attempt branch (#1762 -- a reset must not cut the branch out from under the run
standing on it). Nothing else did either, so after an arc completed the
integration branch permanently carried every merged phase and the repo stayed
parked on it.

That ritual was performed by hand on 2026-07-30 and got wrong:
`git checkout -b hardening-run-12 origin/main` sets the upstream to
`origin/main` and never creates `origin/hardening-run-12`. Every earlier attempt
branch existed on origin; that one did not, so `gh pr create --base
hardening-run-12` would have failed on the run's FIRST PR -- after the LLD and
spec stages had already burned. Nothing local showed a symptom.

Every failure mode here is silent until mid-run, so this tool asserts its own
postconditions (step 6) instead of assuming them.

Dry-run by default; `--apply` mutates. No banned commands appear here -- the
tool never deletes or force-pushes branches and never parks prior attempts
under a graveyard namespace (ADR-0217 Option G' was withdrawn on 2026-11-15,
#4797). If the checkout stands on a prior attempt holding commits beyond the
default branch, this tool refuses with a clear message so no work is silently
lost or parked. `--apply` is the correct flag per standard 0017.

Usage:
    poetry run python tools/speedrun_new_attempt.py --repo /c/.../boostgauge \
        --name hardening-run-13 [--issue 4 --issue 2] [--apply]
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

# The tool runs as a script from tools/, so the package root needs adding
# before assemblyzero imports resolve (same pattern as speedrun_roll).
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from assemblyzero.core import alert
from assemblyzero.speedrun.leavings import (
    classify_dirt,
    preserve_and_clear,
)


def _run(cmd: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd, cwd=str(cwd) if cwd else None,
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        check=False,
    )


def current_branch(repo_root: Path) -> str:
    """Checked-out branch (including unborn), or "" on detached HEAD. Raises on git failure."""
    sym = _run(["git", "symbolic-ref", "--short", "HEAD"], cwd=repo_root)
    if sym.returncode == 0:
        return sym.stdout.strip()
    result = _run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=repo_root)
    if result.returncode == 0:
        name = result.stdout.strip()
        return "" if name == "HEAD" else name
    cause = f"git rev-parse --abbrev-ref HEAD failed (rc={result.returncode}): {result.stderr.strip()}"
    print(f"ERROR: {cause}", file=sys.stderr)
    alert.alert_operator(
        what=f"read checked-out branch in {repo_root}",
        where="tools/speedrun_new_attempt.py current_branch",
        cause=cause,
        consequence="refusing to confuse git failure with detached HEAD",
        repo=str(repo_root),
    )
    raise RuntimeError(cause)


def default_branch(repo_root: Path) -> str:
    """origin's default branch (e.g. "main"), or "" if it cannot be resolved.

    Read from `origin/HEAD` rather than assumed: hardcoding main is the
    behaviour the attempt-branch model exists to remove.
    """
    result = _run(
        ["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"],
        cwd=repo_root,
    )
    if result.returncode != 0:
        return ""
    ref = result.stdout.strip()
    return ref.split("/", 1)[1] if "/" in ref else ""


def remote_branch_exists(repo_root: Path, name: str) -> bool:
    result = _run(
        ["git", "ls-remote", "--heads", "origin", f"refs/heads/{name}"],
        cwd=repo_root,
    )
    if result.returncode != 0:
        cause = (
            f"git ls-remote failed for {name} (rc={result.returncode}): "
            f"{result.stderr.strip()}"
        )
        print(f"ERROR: {cause}", file=sys.stderr)
        alert.alert_operator(
            what=f"check whether origin has branch {name}",
            where="tools/speedrun_new_attempt.py remote_branch_exists",
            cause=cause,
            consequence="refusing to treat ls-remote failure as branch absent",
            repo=str(repo_root),
        )
        raise RuntimeError(cause)
    return bool(result.stdout.strip())


def local_branch_exists(repo_root: Path, name: str) -> bool:
    result = _run(
        ["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{name}"],
        cwd=repo_root,
    )
    if result.returncode == 0:
        return True
    if result.returncode == 1:
        return False
    cause = (
        f"git rev-parse --verify refs/heads/{name} failed (rc={result.returncode}): "
        f"{result.stderr.strip()}"
    )
    print(f"ERROR: {cause}", file=sys.stderr)
    alert.alert_operator(
        what=f"check whether local branch {name} exists",
        where="tools/speedrun_new_attempt.py local_branch_exists",
        cause=cause,
        consequence="refusing to treat git error as branch absent",
        repo=str(repo_root),
    )
    raise RuntimeError(cause)


def upstream_of(repo_root: Path, name: str) -> str:
    result = _run(
        ["git", "rev-parse", "--abbrev-ref", f"{name}@{{upstream}}"],
        cwd=repo_root,
    )
    return result.stdout.strip() if result.returncode == 0 else ""


def commits_ahead(repo_root: Path, ref: str, base: str) -> int | None:
    result = _run(
        ["git", "rev-list", "--count", f"{base}..{ref}"], cwd=repo_root
    )
    if result.returncode != 0 or not result.stdout.strip().isdigit():
        return None
    return int(result.stdout.strip())


# =============================================================================
# Preconditions
# =============================================================================


def check_preconditions(repo_root: Path, new_name: str) -> list[str]:
    """Reasons this repo is not ready for a new attempt. Empty == ready.

    A new attempt starts from a settled repo. Renaming the branch out from
    under uncommitted work, or leaving a worktree pinned to the old attempt,
    reproduces exactly the debris the clean gate exists to refuse.
    """
    problems: list[str] = []

    if not (repo_root / ".git").exists():
        return [f"{repo_root} is not a git repository root"]

    # #2146 / standard 0027: classify before refusing. Machinery-owned dirt
    # (untracked, under the pipeline-emission allowlist) is the janitor's to
    # preserve-and-clear -- main() runs it under --apply before this check,
    # so anything still here means the janitor failed or was not allowed to
    # run, and the message says so. Operator-owned dirt refuses BY NAME:
    # that refusal is the safeguard working.
    machinery, operator = classify_dirt(repo_root)
    for path in machinery:
        problems.append(
            f"{path}: pipeline-authored leaving -- preserved and cleared "
            "automatically under --apply (a rename must not strand work)"
        )
    for entry in operator:
        problems.append(
            f"{entry}: not machinery-owned -- commit, stash, or resolve it "
            "first (a rename must not strand work)"
        )

    worktrees = _run(["git", "worktree", "list", "--porcelain"], cwd=repo_root)
    if worktrees.returncode != 0:
        wt_err = (
            f"git worktree list failed (rc={worktrees.returncode}): "
            f"{worktrees.stderr.strip()}"
        )
        print(f"ERROR: {wt_err}", file=sys.stderr)
        alert.alert_operator(
            what=f"list worktrees in {repo_root}",
            where="tools/speedrun_new_attempt.py check_preconditions",
            cause=wt_err,
            consequence="precondition check failed rather than assuming zero extra worktrees",
            repo=str(repo_root),
        )
        problems.append(wt_err)
    else:
        extra = [
            line.split(" ", 1)[1]
            for line in worktrees.stdout.splitlines()
            if line.startswith("worktree ")
        ][1:]
        if extra:
            problems.append(
                f"{len(extra)} extra worktree(s) still registered: "
                f"{', '.join(Path(p).name for p in extra)}"
            )

    # A detached HEAD is NOT a blocker: there is no checked-out attempt branch,
    # so the fresh attempt is cut from the default branch as usual (#1919).
    # However, standing on a non-default branch that holds commits beyond
    # origin/<base> is refused rather than parked under a graveyard ref
    # (ADR-0217 Option G' was withdrawn on 2026-11-15, #4797).
    base = default_branch(repo_root)
    if not base:
        problems.append(
            "cannot resolve origin/HEAD -- run "
            "`git remote set-head origin --auto` so the default branch is known"
        )
    elif worktrees.returncode == 0:
        old_name = current_branch(repo_root)
        if old_name and old_name != base:
            ahead = commits_ahead(repo_root, old_name, f"origin/{base}")
            if ahead != 0:
                tip_res = _run(["git", "rev-parse", "--short", old_name], cwd=repo_root)
                tip = tip_res.stdout.strip() if tip_res.returncode == 0 and tip_res.stdout.strip() else "unknown"
                count_desc = (
                    f"{ahead} commit(s)"
                    if ahead is not None
                    else "commits (count unavailable)"
                )
                problems.append(
                    f"checked-out branch '{old_name}' (tip {tip}) carries {count_desc} "
                    f"beyond origin/{base}; ADR-0217 Option G' was withdrawn on 2026-11-15 "
                    f"so prior attempts are not parked -- archive '{old_name}' with "
                    f"tools/speedrun_archive.py and switch to '{base}' before creating '{new_name}'"
                )

    if local_branch_exists(repo_root, new_name):
        problems.append(f"local branch '{new_name}' already exists")
    if remote_branch_exists(repo_root, new_name):
        problems.append(f"origin already has a branch named '{new_name}'")

    return problems


# =============================================================================
# Postconditions -- the point of the tool
# =============================================================================


def verify_postconditions(
    repo_root: Path, new_name: str, base: str
) -> list[str]:
    """Assert the new attempt is actually usable. Empty == verified.

    Each check corresponds to a failure that is invisible locally and only
    surfaces mid-run:

    - branch missing on origin -> `gh pr create --base <name>` fails on the
      first PR (the 2026-07-30 hand-run defect);
    - upstream pointing at the DEFAULT branch rather than its own counterpart
      -> exactly the shape that hid that defect, since `git status` reports a
      perfectly healthy tracking branch;
    - not level with the default branch -> the base carries work and the roll
      would rebuild what already exists.
    """
    problems: list[str] = []

    # #2012: the attempt is a REF, so the assertion is the inverse of what it
    # used to be -- the checkout must be on the DEFAULT branch, not on the
    # attempt. Being handed back on a branch is the defect this closes.
    if base and current_branch(repo_root) != base:
        problems.append(
            f"checkout ended on '{current_branch(repo_root) or 'detached'}', "
            f"expected the default branch '{base}'"
        )
    if not remote_branch_exists(repo_root, new_name):
        problems.append(
            f"origin has no branch '{new_name}' -- PRs targeting it would fail"
        )

    upstream = upstream_of(repo_root, new_name)
    if upstream != f"origin/{new_name}":
        problems.append(
            f"upstream of '{new_name}' is '{upstream or 'unset'}', expected "
            f"'origin/{new_name}' (tracking the default branch is what made "
            f"the 2026-07-30 breakage invisible)"
        )

    ahead = commits_ahead(repo_root, new_name, f"origin/{base}")
    if ahead is None:
        problems.append(f"cannot compare '{new_name}' against origin/{base}")
    elif ahead != 0:
        problems.append(
            f"'{new_name}' is {ahead} commit(s) ahead of origin/{base} -- a "
            f"fresh attempt must start level with the default branch"
        )

    return problems


# =============================================================================
# The operation
# =============================================================================


def plan_steps(old_name: str, new_name: str, base: str) -> list[list[str]]:
    """The exact git commands, in order. Printed on dry runs, executed on --apply.

    Never renames a branch into a graveyard namespace (ADR-0217 Option G' was
    withdrawn on 2026-11-15, #4797). When the checkout is not on ``base``, steps
    onto ``base`` first, then creates and pushes ``new_name`` from ``origin/<base>``.
    """
    steps: list[list[str]] = [["git", "fetch", "origin"]]
    if old_name != base:
        steps.append(["git", "checkout", base])
    # #2012: create the ref WITHOUT checking it out. Nothing needs the main
    # checkout to stand on the attempt branch -- the worktree is cut from an
    # explicit base and PRs target it by name. Parking the operator on it was a
    # leftover from the manual ritual this tool replaced.
    steps.append(["git", "branch", new_name, f"origin/{base}"])
    steps.append(["git", "push", "-u", "origin", new_name])
    return steps


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Establish a fresh speedrun attempt branch from origin's default (#1986, #4797)."
        )
    )
    parser.add_argument("--repo", required=True, help="Target repo root path")
    parser.add_argument(
        "--name", required=True,
        help="Name for the new attempt branch (e.g. hardening-run-13)",
    )
    parser.add_argument(
        "--apply", action="store_true",
        help="Actually perform the change. Without it, print the plan and exit.",
    )
    args = parser.parse_args(argv)

    repo_root = Path(args.repo).resolve()
    new_name = args.name

    # #2146: the janitor runs before the preconditions, so a tree dirty only
    # with pipeline leavings does not stop a launch. Mutation, so --apply
    # only; a dry run classifies and reports instead (via the precondition
    # message). Nothing is cleared without first being preserved on a pushed
    # ref -- preserve_and_clear leaves files in place on any failure.
    if args.apply:
        machinery, _operator = classify_dirt(repo_root)
        if machinery:
            print(f"Janitor: {len(machinery)} pipeline-authored leaving(s):")
            preserve_and_clear(repo_root, machinery, log=print)

    problems = check_preconditions(repo_root, new_name)
    if problems:
        print(f"BLOCKED: {repo_root.name} is not ready for a new attempt:")
        for p in problems:
            print(f"  - {p}")
        cause = "; ".join(problems)
        print(
            f"ERROR: BLOCKED: {repo_root.name} failed preconditions: {cause}",
            file=sys.stderr,
        )
        alert.alert_operator(
            what=f"establish speedrun attempt branch '{new_name}' in {repo_root.name}",
            where="tools/speedrun_new_attempt.py main",
            cause=cause,
            consequence="preconditions failed; exiting with code 1",
            repo=str(repo_root),
        )
        return 1

    old_name = current_branch(repo_root)
    base = default_branch(repo_root)

    print(f"Repo:            {repo_root}")
    if old_name and old_name != base:
        print(
            f"Current branch:  {old_name} (level with origin/{base}; "
            f"stepping onto '{base}')"
        )
    elif old_name:
        print(f"Current branch:  {old_name} (default branch)")
    else:
        print("Current branch:  (detached HEAD)")
    print(f"New attempt:     {new_name} (from origin/{base})")
    print()

    steps = plan_steps(old_name, new_name, base)
    if not args.apply:
        print("DRY RUN -- would execute:")
        for cmd in steps:
            print(f"  {' '.join(cmd)}")
        print("\nRe-run with --apply to perform it.")
        return 0

    for cmd in steps:
        print(f"  $ {' '.join(cmd)}")
        result = _run(cmd, cwd=repo_root)
        if result.returncode != 0:
            err_detail = (result.stderr or result.stdout).strip()
            print(f"FAILED: {' '.join(cmd)}")
            print(err_detail)
            try:
                branch_now = current_branch(repo_root) or "detached"
            except RuntimeError:
                branch_now = "unknown"
            print(
                "\nThe repo may be part-way through the change. "
                f"Current branch: {branch_now}"
            )
            cause = f"git step failed (`{' '.join(cmd)}`, rc={result.returncode}): {err_detail}"
            print(f"ERROR: {cause}", file=sys.stderr)
            alert.alert_operator(
                what=f"run git step for speedrun attempt '{new_name}' in {repo_root.name}",
                where="tools/speedrun_new_attempt.py main",
                cause=cause,
                consequence=f"repo may be part-way through change (branch={branch_now}); exiting 2",
                repo=str(repo_root),
            )
            return 2

    failures = verify_postconditions(repo_root, new_name, base)
    if failures:
        print(f"\nUNVERIFIED: '{new_name}' was created but is not usable:")
        for f in failures:
            print(f"  - {f}")
        cause = "; ".join(failures)
        print(
            f"ERROR: UNVERIFIED: '{new_name}' failed postconditions: {cause}",
            file=sys.stderr,
        )
        alert.alert_operator(
            what=f"verify speedrun attempt branch '{new_name}' in {repo_root.name}",
            where="tools/speedrun_new_attempt.py main",
            cause=cause,
            consequence="postconditions failed; exiting with code 2",
            repo=str(repo_root),
        )
        return 2

    # #3245: the checkout is NOT on the attempt -- verify_postconditions just
    # proved it is on the default branch (#2012). The headline states what was
    # established; the lines beneath it say where the checkout stands.
    print(f"\nVERIFIED: '{new_name}' is established for {repo_root.name}.")
    print(f"  exists on origin, tracks origin/{new_name}, level with origin/{base}.")
    print(f"  checkout on '{current_branch(repo_root)}' -- an attempt is a ref, not a place to stand.")
    print(
        f"\nPass --base-branch {new_name} to BOTH speedrun_clean_check.py and "
        f"orchestrate.py\n  so the gate and the roll judge the same tree "
        f"(#1963/#1968)."
    )
    return 0


def _cli_entry(argv: list[str] | None = None) -> int:
    """Entry-point wrapper that alerts the operator on unhandled exceptions."""
    try:
        return main(argv)
    except Exception as exc:  # noqa: BLE001
        print(
            f"ERROR: Unhandled exception in speedrun_new_attempt: "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        alert.alert_operator(
            what="run speedrun_new_attempt CLI",
            where="tools/speedrun_new_attempt.py _cli_entry",
            cause=f"{type(exc).__name__}: {exc}",
            consequence="attempt setup aborted with exit code 2",
        )
        return 2


if __name__ == "__main__":
    sys.exit(_cli_entry())
