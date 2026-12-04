#!/usr/bin/env python3
"""Deterministic clean-state gate for speedrun rolls (#1918).

Debris is the antithesis of idempotent. A killed roll leaves worktrees,
branches, remote refs, open PRs, and stray pipeline artifacts;
`speedrun_reset.py` removes all of those — but only when someone runs it,
and until now nothing VERIFIED zero. This tool is the verification:
read-only enumeration of every debris class the 2026-07-29 killed
phase-4 roll actually produced, exit nonzero listing findings.

Usage:
    poetry run python tools/speedrun_clean_check.py \
        --repo ../boostgauge --issue 4

    # several issues at once
    ... --issue 4 --issue 2 --issue 5

Exit codes:
    0 — clean (no debris for the given issues)
    1 — debris found (every finding printed, one per line)
    2 — cannot answer (not a git repo, gh failure, ...)

Wired as:
  - launch preflight in the instrumented run wrapper (a roll must start
    from verified zero);
  - self-verification at the end of `speedrun_reset.py` (a reset that
    cannot prove it finished did not finish).

Read-only by design: this tool never deletes anything. It asks origin
directly (`git ls-remote`) rather than trusting possibly-stale local
remote-tracking refs. Legacy pre-existing `graveyard/*` branches remain
temporarily exempt until fleet-wide removal lands (ADR-0217 Option G' was
withdrawn on 2026-11-15, #4797; no tool creates them).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from assemblyzero.core import alert

#: Bound on a local git call (#3244). Local reads finish in well under a second.
LOCAL_TIMEOUT_SECONDS = 60
#: Bound on a call that reaches origin or GitHub (#3244): a slow fetch of a
#: large repo is legitimate, an unresponsive proxy or DNS stall is not.
NETWORK_TIMEOUT_SECONDS = 300
#: Exit code of the result `_run` returns for a call it had to stop, after
#: coreutils `timeout(1)`.
TIMEOUT_RETURNCODE = 124


def _timeout_for(cmd: list[str]) -> float:
    """The bound for ``cmd``: the network one for `gh`, `git fetch` and `git ls-remote`."""
    if cmd[:1] == ["gh"] or cmd[:2] in (["git", "fetch"], ["git", "ls-remote"]):
        return NETWORK_TIMEOUT_SECONDS
    return LOCAL_TIMEOUT_SECONDS


def _run(
    cmd: list[str], cwd: Path | None = None, timeout: float | None = None
) -> subprocess.CompletedProcess:
    """Run ``cmd`` with a bound and no terminal input (#3244).

    Both wiring positions are blocking gates, so a call that never returns
    stalls a roll launch or a reset with nothing printed. A call that runs past
    its bound comes back as a non-zero result whose stderr names the command,
    so every probe turns it into an ``ERROR:`` finding and the tool exits 2:
    it could not verify, so nothing was verified. ``stdin`` is closed so a
    `gh` that decides to prompt cannot read the wrapper's terminal.
    """
    bound = _timeout_for(cmd) if timeout is None else timeout
    try:
        return subprocess.run(
            cmd,
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            check=False,
            stdin=subprocess.DEVNULL,
            timeout=bound,
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(
            cmd, TIMEOUT_RETURNCODE, "",
            f"timed out after {bound}s: {' '.join(cmd)}",
        )


def _has_origin_remote(repo_root: Path) -> bool:
    """True when an 'origin' remote is configured for repo_root."""
    res = _run(["git", "remote"], cwd=repo_root)
    if res.returncode != 0:
        return False
    return "origin" in res.stdout.splitlines()


def _gh_repo_with_error(repo_root: Path) -> tuple[str, str]:
    """Return (owner/repo, error_detail) from the origin URL."""
    result = _run(["git", "remote", "get-url", "origin"], cwd=repo_root)
    if result.returncode != 0:
        detail = result.stderr.strip() or f"git remote get-url origin exited {result.returncode}"
        return "", detail
    url = result.stdout.strip()
    if "github.com" not in url:
        return "", f"origin URL is not a GitHub URL: {url!r}"
    tail = url.split("github.com")[-1].lstrip(":/")
    slug = tail.removesuffix(".git")
    if not slug or "/" not in slug:
        return "", f"cannot parse owner/repo from origin URL: {url!r}"
    return slug, ""


def _gh_repo(repo_root: Path) -> str:
    """owner/repo from the origin URL, or '' if undetermined."""
    slug, _ = _gh_repo_with_error(repo_root)
    return slug


def find_worktree_debris(repo_root: Path, issue: int) -> list[str]:
    """Worktrees at {repo}-{issue} and {repo}-{issue}-lld."""
    findings: list[str] = []
    result = _run(["git", "worktree", "list", "--porcelain"], cwd=repo_root)
    if result.returncode != 0:
        return [f"ERROR: git worktree list failed: {result.stderr.strip()}"]
    suffixes = {f"{repo_root.name}-{issue}", f"{repo_root.name}-{issue}-lld"}
    for line in result.stdout.splitlines():
        if not line.startswith("worktree "):
            continue
        path = Path(line.split(" ", 1)[1])
        if path.name in suffixes:
            findings.append(f"worktree: {path}")
    return findings


def find_local_branch_debris(repo_root: Path, issue: int) -> list[str]:
    """Local branches issue-{N} and {N}-* (pre-existing legacy namespaces excluded by pattern)."""
    # `--format` emits the bare refname. Plain `git branch --list` decorates the
    # current branch with `* ` and a worktree-checked-out branch with `+ `, and
    # the previous `lstrip('* ')` left that `+` in place (#1937) — mangling the
    # report text and, worse, any exact-name comparison downstream. Not parsing
    # decoration at all is the fix; widening the strip set only moves the bug.
    result = _run(
        [
            "git", "branch", "--list", "--format=%(refname:short)",
            f"issue-{issue}", f"{issue}-*",
        ],
        cwd=repo_root,
    )
    if result.returncode != 0:
        return [f"ERROR: git branch --list failed: {result.stderr.strip()}"]
    return [
        f"local branch: {name}"
        for name in (line.strip() for line in result.stdout.splitlines())
        if name
    ]


def find_remote_branch_debris(repo_root: Path, issue: int) -> list[str]:
    """Refs on origin itself — never trust stale remote-tracking state."""
    result = _run(["git", "ls-remote", "--heads", "origin"], cwd=repo_root)
    if result.returncode != 0:
        return [f"ERROR: git ls-remote failed: {result.stderr.strip()}"]
    findings: list[str] = []
    for line in result.stdout.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) != 2:
            findings.append(f"ERROR: malformed git ls-remote line: {line!r}")
            continue
        name = parts[1].removeprefix("refs/heads/")
        if name == f"issue-{issue}" or (
            name.startswith(f"{issue}-") and not name.startswith("graveyard/")
        ):
            findings.append(f"remote branch: origin/{name}")
    return findings


def find_open_pr_debris(repo_root: Path, issue: int) -> list[str]:
    """Open PRs whose head branch belongs to this issue's roll."""
    gh_repo, err_detail = _gh_repo_with_error(repo_root)
    if not gh_repo:
        return [f"ERROR: cannot determine owner/repo from origin URL: {err_detail}"]
    result = _run(
        [
            "gh", "pr", "list", "--repo", gh_repo, "--state", "open",
            "--json", "number,headRefName,title",
        ],
        cwd=repo_root,
    )
    if result.returncode != 0:
        return [f"ERROR: gh pr list failed: {result.stderr.strip()}"]
    try:
        prs = json.loads(result.stdout or "[]")
    except ValueError:
        return ["ERROR: gh pr list returned unparseable JSON"]
    findings: list[str] = []
    for pr in prs:
        head = pr.get("headRefName", "")
        if head == f"issue-{issue}" or head.startswith(f"{issue}-"):
            findings.append(
                f"open PR: #{pr.get('number')} ({head}) {pr.get('title', '')!r}"
            )
    return findings


def _artifact_needles(issue: int) -> tuple[str, ...]:
    """Filename fragments identifying one issue's pipeline artifacts.

    Shared by the untracked and committed scans so the two cannot drift apart
    on what counts as this issue's artifact (#1959).
    """
    return (
        f"lld-{issue:03d}",
        f"lld-{issue}",
        f"spec-{issue:04d}",
        f"spec-{issue}",
    )


def find_artifact_debris(repo_root: Path, issue: int) -> list[str]:
    """Untracked pipeline artifacts under docs/lld for this issue.

    Left in place they make the next run resolve existing artifacts and
    skip stages (#1849) — the quietest debris class of all.
    """
    # -uall: porcelain collapses a fully-untracked directory to one
    # `?? docs/` line, which would hide every artifact inside it.
    result = _run(["git", "status", "--porcelain", "-uall"], cwd=repo_root)
    if result.returncode != 0:
        return [f"ERROR: git status failed: {result.stderr.strip()}"]
    needles = _artifact_needles(issue)
    findings: list[str] = []
    for line in result.stdout.splitlines():
        if not line.startswith("??"):
            continue
        path = line[2:].strip()
        lower = path.lower().replace("\\", "/")
        if lower.startswith("docs/lld/") and any(n in lower for n in needles):
            findings.append(f"untracked artifact: {path}")
    return findings


def resolve_base_ref(repo_root: Path, base_ref: str) -> str:
    """The ref that actually reflects the base, preferring origin (#2021).

    A bare branch name resolves to the LOCAL branch, which for an attempt
    branch is whatever it was when the branch was cut -- the pipeline merges
    everything on origin and nothing pulls it back down. So `origin/<base>` is
    used whenever it exists, after a fetch to make it current.

    Falls back to the name as given when there is no remote counterpart: an
    explicit sha, a detached ref, or a local-only branch in a test fixture are
    all legitimate and must keep working.
    """
    if not base_ref:
        return base_ref
    if base_ref.startswith("origin/"):
        fetch = _run(["git", "fetch", "origin", "--quiet"], cwd=repo_root)
        if fetch.returncode != 0:
            cause = f"git fetch origin failed (rc={fetch.returncode}): {fetch.stderr.strip()}"
            raise RuntimeError(cause)
        return base_ref

    if not _has_origin_remote(repo_root):
        return base_ref

    fetch = _run(["git", "fetch", "origin", "--quiet"], cwd=repo_root)
    if fetch.returncode != 0:
        cause = f"git fetch origin failed (rc={fetch.returncode}): {fetch.stderr.strip()}"
        raise RuntimeError(cause)
    remote = f"origin/{base_ref}"
    verified = _run(
        ["git", "rev-parse", "--verify", "--quiet", f"{remote}^{{commit}}"],
        cwd=repo_root,
    )
    if verified.returncode == 0:
        return remote
    if verified.returncode == 1:
        return base_ref
    cause = (
        f"git rev-parse --verify {remote} failed (rc={verified.returncode}): "
        f"{verified.stderr.strip()}"
    )
    raise RuntimeError(cause)


def find_committed_artifact_debris(
    repo_root: Path, issue: int, base_ref: str
) -> list[str]:
    """Pipeline artifacts for this issue already COMMITTED on ``base_ref``.

    The untracked scan above reads `git status`, so it sees only what a killed
    roll left lying around. It cannot see the quieter case: a base that already
    CONTAINS this issue's finished work. A roll started there finds the LLD
    present and the implementation's tests already green, so it runs fast,
    exits successfully, and produces nothing — while the preflight that exists
    to guarantee a run starts from verified zero signs off on it (#1959).

    That is the state boostgauge's `hardening-run-11` was in when this was
    found: six phases of committed LLDs, specs, and implementations, and a
    CLEAN verdict for every one of the six issues.

    Reads the REF with `git ls-tree`, not the index with `git ls-files`: the
    pipeline carves its worktree from the base branch (#1960), which need not
    be what the repo is checked out on. Measuring the checkout would answer a
    question nobody asked, and would refuse a perfectly clean
    `--base-branch main` roll launched from a dirty checkout (#1963).

    Reads the REMOTE-TRACKING ref, not the bare name (#2021). Every PR the
    pipeline opens merges on origin, and since #2012 the checkout stays on the
    default branch forever, so nothing ever fast-forwards the local attempt
    branch. Resolving `hardening-run-13` to the local ref therefore measured a
    commit from before the pipeline's own merges: boostgauge's base carried
    LLD-007 and its spec on origin while this check reported CLEAN and a roll
    of #7 started on top of it. Before #2012 the checkout stood on the attempt
    branch and got dragged forward incidentally -- that accident was the only
    thing that had kept this honest.
    """
    try:
        ref = resolve_base_ref(repo_root, base_ref)
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        alert.alert_operator(
            what=f"resolve base ref '{base_ref}' in {repo_root.name}",
            where="tools/speedrun_clean_check.py find_committed_artifact_debris",
            cause=str(exc),
            consequence="cannot verify committed artifact debris against current origin",
            repo=str(repo_root),
        )
        return [f"ERROR: {exc}"]
    result = _run(
        ["git", "ls-tree", "-r", "--name-only", ref, "--", "docs/lld"],
        cwd=repo_root,
    )
    if result.returncode != 0:
        return [
            f"ERROR: git ls-tree failed for {ref}: {result.stderr.strip()}"
        ]
    needles = _artifact_needles(issue)
    findings: list[str] = []
    for line in result.stdout.splitlines():
        path = line.strip()
        if not path:
            continue
        lower = path.lower().replace("\\", "/")
        if any(n in lower for n in needles):
            findings.append(f"committed artifact: {path}")
    return findings


def current_branch(repo_root: Path) -> str:
    """Branch the target repo is checked out on, or "" if git cannot say."""
    result = _run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=repo_root)
    if result.returncode != 0:
        return ""
    name = result.stdout.strip()
    return "" if name == "HEAD" else name


def commits_ahead_of_default(repo_root: Path, ref: str) -> int | None:
    """How far ``ref`` is ahead of origin's default branch.

    None when that cannot be determined — typically a repo with no
    `origin/HEAD` symbolic ref, or no origin at all. Callers must treat None
    as "unknown", never as zero: refusing a roll on an unproven divergence
    would block every throwaway and offline repo.
    """
    count = _run(
        ["git", "rev-list", "--count", f"origin/HEAD..{ref}"], cwd=repo_root
    )
    if count.returncode != 0 or not count.stdout.strip().isdigit():
        return None
    return int(count.stdout.strip())


def describe_base(repo_root: Path, base_ref: str, declared: bool) -> str:
    """The base a verdict was measured against, for the verdict line.

    A CLEAN verdict is only meaningful relative to the base it was measured on,
    so the verdict line carries it (#1959) and says whether it was declared or
    taken from the checkout (#1968).
    """
    if not base_ref:
        return "an undetermined base"
    source = "declared base" if declared else "checked-out branch"
    ahead = commits_ahead_of_default(repo_root, base_ref)
    if ahead is None:
        return f"{source} {base_ref}"
    if ahead == 0:
        return f"{source} {base_ref}, level with origin's default"
    return f"{source} {base_ref}, {ahead} commit(s) ahead of origin's default"


def check_repo(repo_root: Path, issues: list[int], base_ref: str) -> list[str]:
    """All findings for the given issues. Empty list == verified clean."""
    findings: list[str] = []
    for issue in issues:
        findings.extend(find_worktree_debris(repo_root, issue))
        findings.extend(find_local_branch_debris(repo_root, issue))
        findings.extend(find_remote_branch_debris(repo_root, issue))
        findings.extend(find_open_pr_debris(repo_root, issue))
        findings.extend(find_artifact_debris(repo_root, issue))
        findings.extend(find_committed_artifact_debris(repo_root, issue, base_ref))
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify a target repo carries zero speedrun debris (#1918)."
    )
    parser.add_argument("--repo", required=True, help="Target repo root path")
    parser.add_argument(
        "--issue", type=int, action="append", required=True,
        help="Issue number to check (repeatable)",
    )
    parser.add_argument(
        "--base-branch", dest="base_branch", default=None,
        help=(
            "Ref the roll will be carved from. Must match what orchestrate.py "
            "is given. Required when the checkout has diverged from origin's "
            "default (#1968)."
        ),
    )
    args = parser.parse_args(argv)

    repo_root = Path(args.repo).resolve()
    if not (repo_root / ".git").exists():
        msg = f"ERROR: {repo_root} is not a git repository root"
        print(msg)
        print(msg, file=sys.stderr)
        alert.alert_operator(
            what=f"validate repository root {repo_root}",
            where="tools/speedrun_clean_check.py main",
            cause=msg,
            consequence="clean check refused with exit code 2",
            repo=str(repo_root),
        )
        return 2

    # #1968: the base must be declared, or be unambiguous. A roll that inherits
    # whatever the checkout happens to be on is how a finished arc becomes the
    # next run's starting point -- the pipeline itself leaves the repo on the
    # integration branch holding all of it, so inheritance is not a rare
    # accident, it is the default outcome of a successful campaign.
    declared = bool(args.base_branch)
    base_ref = args.base_branch or current_branch(repo_root)
    if not base_ref:
        msg = (
            "ERROR: cannot determine a base ref (detached HEAD?). "
            "Pass --base-branch to declare the ref this roll will be carved from."
        )
        print(msg)
        print(msg, file=sys.stderr)
        alert.alert_operator(
            what=f"determine base ref for {repo_root.name}",
            where="tools/speedrun_clean_check.py main",
            cause=msg,
            consequence="clean check refused with exit code 2",
            repo=str(repo_root),
        )
        return 2
    if not declared:
        ahead = commits_ahead_of_default(repo_root, base_ref)
        if ahead is None and _has_origin_remote(repo_root):
            msg = (
                f"ERROR: cannot measure divergence of checked-out branch '{base_ref}' "
                f"against origin/HEAD. Pass --base-branch explicitly to declare "
                f"the intended base."
            )
            print(msg)
            print(msg, file=sys.stderr)
            alert.alert_operator(
                what=f"measure divergence of '{base_ref}' against origin/HEAD in {repo_root.name}",
                where="tools/speedrun_clean_check.py main",
                cause=msg,
                consequence="refusing to assume zero divergence when origin exists; exiting 2",
                repo=str(repo_root),
            )
            return 2
        if ahead:
            msg = (
                f"ERROR: no --base-branch given, so the roll would inherit the "
                f"checked-out branch\n  '{base_ref}', which is {ahead} commit(s) "
                f"ahead of origin's default. That is exactly the\n  state a "
                f"finished run leaves behind, and inheriting it is how a roll "
                f"ends up\n  rebuilding work that already exists.\n\n"
                f"  Pass --base-branch explicitly (the same value given to "
                f"orchestrate.py), or\n  check out the default branch if that "
                f"is really the intended base."
            )
            print(msg)
            print(msg, file=sys.stderr)
            alert.alert_operator(
                what=f"validate undeclared base branch '{base_ref}' in {repo_root.name}",
                where="tools/speedrun_clean_check.py main",
                cause=f"checked-out branch '{base_ref}' is {ahead} commit(s) ahead of origin's default",
                consequence="clean check refused with exit code 2",
                repo=str(repo_root),
            )
            return 2

    findings = check_repo(repo_root, args.issue, base_ref)
    errors = [f for f in findings if f.startswith("ERROR:")]
    debris = [f for f in findings if not f.startswith("ERROR:")]

    issue_list = ", ".join(f"#{i}" for i in args.issue)
    base = describe_base(repo_root, base_ref, declared)
    if errors:
        for e in errors:
            print(e)
            print(e, file=sys.stderr)
        alert.alert_operator(
            what=f"verify speedrun clean state for {repo_root.name} ({issue_list})",
            where="tools/speedrun_clean_check.py main",
            cause="; ".join(errors),
            consequence="one or more clean checks could not run; exiting 2",
            repo=str(repo_root),
        )
        return 2
    if debris:
        print(
            f"DEBRIS: {repo_root.name} is NOT clean for {issue_list} on "
            f"{base} -- {len(debris)} finding(s):"
        )
        for d in debris:
            print(f"  {d}")
        # The two artifact classes need opposite remedies, so name them
        # separately rather than leaving the operator to infer (#1959).
        if any(d.startswith("committed artifact:") for d in debris):
            print(
                "\n  The committed artifacts above mean this BASE ALREADY "
                "CONTAINS the issue's work,\n  so it is the wrong base for a "
                "roll. A run started here would resolve the existing\n  "
                "artifacts, find the tests already green, and report success "
                "having built nothing.\n  Roll from a base that predates the "
                "work (or reset the issue) rather than deleting\n  these "
                "files: unlike untracked debris, they are somebody's merged "
                "commit."
            )
        return 1
    print(
        f"CLEAN: {repo_root.name} carries zero speedrun debris for "
        f"{issue_list} on {base}."
    )
    return 0


def _cli_entry(argv: list[str] | None = None) -> int:
    """Entry-point wrapper that alerts the operator on unhandled exceptions."""
    try:
        return main(argv)
    except Exception as exc:  # noqa: BLE001
        print(
            f"ERROR: Unhandled exception in speedrun_clean_check: "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        alert.alert_operator(
            what="run speedrun_clean_check CLI",
            where="tools/speedrun_clean_check.py _cli_entry",
            cause=f"{type(exc).__name__}: {exc}",
            consequence="clean check aborted with exit code 2",
        )
        return 2


if __name__ == "__main__":
    sys.exit(_cli_entry())
