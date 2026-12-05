#!/usr/bin/env python3
"""Fleet cleanup: strip the blocking session-handshake/ACK from every GEMINI.md.

GEMINI.md historically carried a "## Session Initialization (The Handshake)"
section instructing the agent to emit `ACK. State determination complete.
Please identify my model version.` and to HALT ("do not proceed until the user
replies"). When the Antigravity CLI (`agy`) auto-loads GEMINI.md, that handshake
fires and blocks non-interactive / governance use. The fleet is inconsistent --
some repos carry the full ACK, some a variant, some none -- which is why `agy`
prompts the ACK in one repo and not another (operator-confirmed by direct test).

This removes the entire handshake section from each repo's GEMINI.md. The
scaffolder template fix (so new repos stop carrying it) is a separate change in
new_repo_setup.py.

Auth: the `gh` CLI's fine-grained PAT throughout (GEMINI.md is a regular file --
no `workflow` scope, no classic PAT). Cerberus auto-approves each PR after
pr-sentinel passes (No-Issue exemption, operator-authorized fleet cleanup).

Dry-run by default: the dry run fetches each target's GEMINI.md and prints the
number of lines the cut removes and a unified diff of it. --apply opens one PR
per repo and merges none. --apply --merge waits for each PR (the one it opens,
or the one an earlier --apply left open on the same branch) and squash-merges
it. A cut over MAX_CUT_LINES lines refuses that repo (#3167). Operator-run.

Usage:
    poetry run python tools/fix_gemini_ack.py --fleet                  # preview
    poetry run python tools/fix_gemini_ack.py --repo NAME              # preview one
    poetry run python tools/fix_gemini_ack.py --fleet --apply          # open PRs, merge none
    poetry run python tools/fix_gemini_ack.py --fleet --apply --merge  # merge, after reviewing one PR
"""
import argparse
import base64
import difflib
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from assemblyzero.core import alert

GH_API = "https://api.github.com"
GITHUB_USER = "martymcenroe"
HTTP_TIMEOUT_S = 30
POLL_INTERVAL_S = 10
MERGEABLE_TIMEOUT_S = 300
BRANCH = "strip-gemini-handshake-ack"
PR_TITLE = "chore(GEMINI.md): remove blocking session-handshake/ACK"
NO_ISSUE = (
    "No-Issue: remove the blocking Gemini session-handshake/ACK from GEMINI.md -- "
    "it halts Antigravity CLI (agy) on auto-load. Operator-confirmed by direct "
    "test that agy prompts the ACK in repos that still carry it. Fleet consistency "
    "cleanup."
)

# Matches the handshake section from its header (e.g. "## 1. Session
# Initialization (The Handshake)") up to the next markdown header or EOF. When
# the section is the file's last, the match runs to EOF, so a cut is bounded by
# MAX_CUT_LINES (#3167).
HANDSHAKE_RE = re.compile(
    r"(?ms)^#{1,6}[ \t]*\d*\.?[ \t]*Session Initialization.*?(?=^#{1,6}[ \t]|\Z)"
)
MAX_CUT_LINES = 40  # the issue's figure: a cut removing more lines refuses the repo (#3167)


class CutTooLargeError(ValueError):
    """The handshake cut would remove more than MAX_CUT_LINES lines; the repo is refused."""


def strip_handshake(text: str) -> str:
    """Remove the GEMINI.md session-handshake/ACK section. Idempotent."""
    out = HANDSHAKE_RE.sub("", text)
    out = re.sub(r"\n{3,}", "\n\n", out)  # collapse the gap the cut leaves
    return out


def needs_fix(text: str | None) -> bool:
    """True iff GEMINI.md exists and still carries the handshake section."""
    return text is not None and HANDSHAKE_RE.search(text) is not None


def plan_cut(repo: str, text: str) -> tuple[str, int]:
    """Return the text after the cut and the number of lines it removes.

    Raises CutTooLargeError when the cut would remove more than MAX_CUT_LINES
    lines (#3167). The count is the file's lines before minus after, so the
    blank lines ``strip_handshake`` collapses count too.
    """
    fixed = strip_handshake(text)
    removed = len(text.splitlines()) - len(fixed.splitlines())
    if removed > MAX_CUT_LINES:
        raise CutTooLargeError(
            f"{repo}: the handshake cut would remove {removed} lines, over the "
            f"{MAX_CUT_LINES}-line bound; refused, nothing changed"
        )
    return fixed, removed


def _gh_token() -> str:
    try:
        out = subprocess.run(
            ["gh", "auth", "token"], capture_output=True, text=True, check=True
        )
    except (subprocess.CalledProcessError, OSError) as exc:
        stderr_text = (getattr(exc, "stderr", "") or "").strip()
        print(
            f"ERROR: gh auth token failed: {stderr_text or exc}",
            file=sys.stderr,
        )
        alert.alert_operator(
            what="obtain GitHub token via gh auth token",
            where="tools/fix_gemini_ack.py _gh_token",
            cause=stderr_text or f"{type(exc).__name__}: {exc}",
            consequence="GEMINI.md handshake cleanup cannot authenticate",
        )
        raise
    return out.stdout.strip()


def _headers(token: str) -> dict:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _run(cmd: list[str], cwd: str | None = None) -> subprocess.CompletedProcess:
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=False)
    if r.returncode != 0:
        raise RuntimeError(
            f"command failed ({r.returncode}): {' '.join(cmd)}\n{r.stderr.strip()}"
        )
    return r


def find_open_pr(full: str) -> str:
    """The URL of the open PR on BRANCH in ``full``, or "" when there is none."""
    return _run([
        "gh", "pr", "list", "--repo", full, "--head", BRANCH, "--state", "open",
        "--json", "url", "--jq", ".[0].url // empty",
    ]).stdout.strip()


def get_gemini_md(repo: str, token: str) -> str | None:
    """Return a repo's root GEMINI.md text, or None if it has none."""
    r = requests.get(
        f"{GH_API}/repos/{GITHUB_USER}/{repo}/contents/GEMINI.md",
        params={"ref": "main"},
        headers=_headers(token),
        timeout=HTTP_TIMEOUT_S,
    )
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return base64.b64decode(r.json()["content"]).decode("utf-8")


def discover_targets(token: str) -> list[str]:
    """All user-owned non-fork non-archived repos whose GEMINI.md still carries
    the handshake. Returns sorted repo names."""
    names: list[str] = []
    page = 1
    while True:
        r = requests.get(
            f"{GH_API}/user/repos",
            params={"per_page": 100, "page": page, "affiliation": "owner"},
            headers=_headers(token),
            timeout=HTTP_TIMEOUT_S,
        )
        r.raise_for_status()
        batch = r.json()
        if not batch:
            break
        for repo in batch:
            if not repo.get("fork") and not repo.get("archived"):
                names.append(repo["name"])
        page += 1

    targets = []
    for name in sorted(set(names)):
        if needs_fix(get_gemini_md(name, token)):
            targets.append(name)
    return targets


def _wait_mergeable(repo: str, pr_number: str, token: str) -> str:
    deadline = time.time() + MERGEABLE_TIMEOUT_S
    last = "unknown"
    while time.time() < deadline:
        try:
            r = requests.get(
                f"{GH_API}/repos/{GITHUB_USER}/{repo}/pulls/{pr_number}",
                headers=_headers(token),
                timeout=HTTP_TIMEOUT_S,
            )
            r.raise_for_status()
        except requests.RequestException as exc:
            print(
                f"ERROR: mergeable poll failed for {repo} PR #{pr_number}: {exc}",
                file=sys.stderr,
            )
            alert.alert_operator(
                what=f"poll mergeable state for {repo} PR #{pr_number}",
                where="tools/fix_gemini_ack.py _wait_mergeable",
                cause=f"{type(exc).__name__}: {exc}",
                consequence="cannot verify PR readiness; aborting repo cleanup",
                repo=repo,
            )
            raise
        last = r.json().get("mergeable_state") or "unknown"
        if last in ("clean", "unstable", "dirty"):
            return last
        time.sleep(POLL_INTERVAL_S)
    msg = (
        f"Timed out waiting for {repo} PR #{pr_number} to become mergeable "
        f"(last state: {last!r})"
    )
    print(f"ERROR: {msg}", file=sys.stderr)
    alert.alert_operator(
        what=f"wait for {repo} PR #{pr_number} to become mergeable",
        where="tools/fix_gemini_ack.py _wait_mergeable",
        cause=msg,
        consequence="PR left unmerged; repo counted as failed",
        repo=repo,
    )
    raise TimeoutError(msg)


def fix_repo(repo: str, token: str, apply: bool, merge: bool = False) -> str:
    """Strip the handshake from one repo's GEMINI.md. Returns a status line.

    The dry run returns the removed-line count and a unified diff. With
    ``apply`` it opens a PR, or reuses the one an earlier ``--apply`` left open
    on BRANCH, and merges it only when ``merge`` is true (#3167). A cut over
    MAX_CUT_LINES raises CutTooLargeError before anything is cloned.
    """
    text = get_gemini_md(repo, token)
    if text is None:
        return f"{repo}: no GEMINI.md (skipped)"
    fixed, removed = plan_cut(repo, text)
    if fixed == text:
        return f"{repo}: no handshake section (skipped)"
    if not apply:
        diff = difflib.unified_diff(
            text.splitlines(), fixed.splitlines(),
            fromfile=f"{repo}/GEMINI.md (main)",
            tofile=f"{repo}/GEMINI.md (after the cut)",
            lineterm="", n=1,
        )
        return f"{repo}: WOULD remove {removed} line(s) from GEMINI.md\n" + "\n".join(diff)

    full = f"{GITHUB_USER}/{repo}"
    pr_url = find_open_pr(full)
    if pr_url:
        if not merge:
            return f"{repo}: PR already open at {pr_url}; not merged"
        return _merge_pr(repo, full, pr_url, token)

    with tempfile.TemporaryDirectory() as td:
        _run(["gh", "repo", "clone", full, td, "--", "--depth", "1"])
        gm = Path(td) / "GEMINI.md"
        if not gm.exists():
            return f"{repo}: no GEMINI.md (skipped)"
        text = gm.read_text(encoding="utf-8")
        fixed, _removed = plan_cut(repo, text)  # the clone is what is pushed
        if fixed == text:
            return f"{repo}: no handshake section (skipped)"
        gm.write_text(fixed, encoding="utf-8")

        _run(["git", "-C", td, "checkout", "-b", BRANCH])
        _run(["git", "-C", td, "add", "GEMINI.md"])
        _run([
            "git", "-C", td, "commit", "-m",
            f"{PR_TITLE}\n\n{NO_ISSUE}",
        ])
        _run(["git", "-C", td, "push", "-u", "origin", BRANCH])

        pr_body = (
            "Removes the `## Session Initialization (The Handshake)` section from "
            "GEMINI.md. It instructs the agent to emit an `ACK` and HALT until the "
            "user replies, which blocks the Antigravity CLI (`agy`) on auto-load. "
            f"Operator-confirmed by direct test.\n\n{NO_ISSUE}"
        )
        pr_url = _run([
            "gh", "pr", "create", "--repo", full, "--head", BRANCH,
            "--base", "main", "--title", PR_TITLE, "--body", pr_body,
        ]).stdout.strip()

    if not merge:
        return (
            f"{repo}: opened {pr_url}; not merged "
            "(review it, then re-run with --apply --merge)"
        )
    return _merge_pr(repo, full, pr_url, token)


def _merge_pr(repo: str, full: str, pr_url: str, token: str) -> str:
    """Wait for ``pr_url`` to become mergeable, refuse a stuck state, squash-merge it."""
    pr_number = pr_url.rstrip("/").rsplit("/", 1)[-1]
    state = _wait_mergeable(repo, pr_number, token)
    if state not in ("clean", "unstable"):
        msg = f"{repo}: PR {pr_url} stuck at {state!r}; left open for review"
        raise RuntimeError(msg)
    _run(["gh", "pr", "merge", pr_number, "--repo", full, "--squash"])
    return f"{repo}: fixed via {pr_url}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--repo", help="single repo NAME (without owner)")
    g.add_argument("--fleet", action="store_true", help="all user-owned repos")
    ap.add_argument(
        "--apply", action="store_true",
        help="clone/edit/push and open one PR per repo (default: dry-run preview)",
    )
    ap.add_argument(
        "--merge", action="store_true",
        help="with --apply, wait for each PR to become mergeable and squash-merge "
             "it; without it no PR is merged",
    )
    args = ap.parse_args(argv)
    if args.merge and not args.apply:
        ap.error("--merge requires --apply")
    token = _gh_token()

    if args.repo:
        if not needs_fix(get_gemini_md(args.repo, token)):
            print(f"{args.repo}: GEMINI.md has no handshake section -- nothing to do.")
            return 0
        targets = [args.repo]
    else:
        print("Scanning fleet for GEMINI.md handshake/ACK sections...")
        targets = discover_targets(token)

    if not targets:
        print("No repos need fixing.")
        return 0

    mode = "APPLY" if args.apply else "DRY-RUN"
    print(f"\n[{mode}] {len(targets)} repo(s) with a GEMINI.md handshake/ACK:\n")
    failures = 0
    failed_repos: list[str] = []
    for repo in targets:
        try:
            print("  " + fix_repo(repo, token, args.apply, args.merge))
        except Exception as e:  # noqa: BLE001 -- isolate per-repo failures
            failures += 1
            failed_repos.append(repo)
            print(f"ERROR: {repo}: {type(e).__name__}: {e}", file=sys.stderr)
            alert.alert_operator(
                what=f"strip GEMINI.md handshake for {repo}",
                where="tools/fix_gemini_ack.py main",
                cause=f"{type(e).__name__}: {e}",
                consequence="repo failed GEMINI.md cleanup; run will exit 1",
                repo=repo,
            )

    if not args.apply:
        print(
            f"\nDry-run only. Re-run with --apply to open {len(targets)} PR(s); "
            "nothing is merged without --merge."
        )
    elif not args.merge:
        print(
            "\nPRs opened, none merged. Review one diff, then re-run with "
            "--apply --merge to merge them."
        )
    print(f"\nDone. {failures} failure(s).")
    if failures:
        print(
            f"ERROR: {failures} failure(s) stripping GEMINI.md handshake: "
            f"{', '.join(failed_repos)}",
            file=sys.stderr,
        )
        alert.alert_operator(
            what="complete fleet GEMINI.md handshake cleanup",
            where="tools/fix_gemini_ack.py main",
            cause=f"{failures} repo(s) failed: {', '.join(failed_repos)}",
            consequence="cleanup completed with failures; exiting with code 1",
        )
        return 1
    return 0


def _cli_entry(argv: list[str] | None = None) -> int:
    """Entry-point wrapper that alerts the operator on unhandled exceptions."""
    try:
        return main(argv)
    except Exception as exc:  # noqa: BLE001
        print(
            f"ERROR: Unhandled exception in fix_gemini_ack: "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        alert.alert_operator(
            what="run GEMINI.md handshake cleanup CLI",
            where="tools/fix_gemini_ack.py _cli_entry",
            cause=f"{type(exc).__name__}: {exc}",
            consequence="GEMINI.md cleanup aborted with exit code 1",
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(_cli_entry())
