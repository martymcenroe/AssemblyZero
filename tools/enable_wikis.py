#!/usr/bin/env python3
"""Re-enable wikis on all repos via the in-process classic-PAT pattern (ADR-0216).

Enabling a wiki is a repo-settings PATCH (`Administration: write`) which the
fleet's fine-grained PAT cannot perform — it returns 403 (verified 2026-05-31,
#1474). This tool decrypts the classic PAT in-process and calls the GitHub REST
API directly via `requests`; it never sets os.environ, never passes the PAT via
argv, never logs it.

Defaults to DRY-RUN; pass --apply to mutate (standard 0017).

OPERATOR-RUN ONLY (ADR-0216 §6.1): run this yourself in your own Git Bash. NEVER
let an agent invoke it via its Bash tool — the spawned Python process would be
the agent's child and its heap is theoretically readable while the PAT is in
scope.

Usage:
    poetry run python tools/enable_wikis.py            # dry-run (default)
    poetry run python tools/enable_wikis.py --apply    # enable wikis
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

import requests

_REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (str(_REPO_ROOT), str(Path(__file__).resolve().parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _pat_session import classic_pat_session

from assemblyzero.core import alert

GITHUB_USER = "martymcenroe"
GH_API = "https://api.github.com"
HTTP_TIMEOUT_S = 30


def _gh_headers(pat: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {pat}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def get_all_repos() -> list[tuple[str, bool]]:
    """List repos + current wiki status.

    Read-only — a fine-grained PAT via the gh CLI is sufficient here; only the
    PATCH (enable_wiki) needs the classic PAT.
    """
    try:
        result = subprocess.run(
            ["gh", "repo", "list", GITHUB_USER, "--limit", "200",
             "--json", "name,hasWikiEnabled",
             "--jq", r'.[] | "\(.name)\t\(.hasWikiEnabled)"'],
            capture_output=True, text=True, check=True,
        )
    except subprocess.CalledProcessError as exc:
        stderr = (exc.stderr or "").strip()
        cause = f"gh repo list failed (exit {exc.returncode}): {stderr}"
        print(f"ERROR: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="enable_wikis failed listing repos",
            where="tools/enable_wikis.py:get_all_repos",
            cause=cause,
            consequence="wiki enablement aborted",
        )
        raise
    repos = []
    for raw_line in result.stdout.strip().split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split("\t")
        if len(parts) != 2:
            raise ValueError(f"unexpected gh repo list output line (expected 2 tab fields): {line!r}")
        name, enabled = parts
        repos.append((name, enabled == "true"))
    return sorted(repos)


def enable_wiki(repo: str, pat: str) -> tuple[bool, str]:
    """PATCH has_wiki=true via the classic PAT. Returns (ok, detail)."""
    try:
        resp = requests.patch(
            f"{GH_API}/repos/{GITHUB_USER}/{repo}",
            headers=_gh_headers(pat),
            json={"has_wiki": True},
            timeout=HTTP_TIMEOUT_S,
        )
    except requests.RequestException as exc:
        cause = f"{repo}: network error during PATCH: {type(exc).__name__}: {exc}"
        print(f"ERROR: {cause}", file=sys.stderr)
        return (False, cause)
    if resp.status_code == 200:
        return (True, "enabled")
    detail = f"HTTP {resp.status_code}: {resp.text[:160]}"
    print(f"ERROR: {repo}: PATCH has_wiki=true failed: {detail}", file=sys.stderr)
    return (False, detail)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--apply", action="store_true",
        help="Actually enable wikis (default: dry-run preview).",
    )
    args = parser.parse_args(argv)

    try:
        print("Fetching repo list...")
        repos = get_all_repos()
        needs_fix = [name for name, enabled in repos if not enabled]
        print(f"Found {len(repos)} repos; {len(needs_fix)} with wiki disabled.\n")

        if not needs_fix:
            print("Nothing to do.")
            return 0

        if not args.apply:
            print("DRY-RUN (pass --apply to enable). Would enable wikis on:")
            for repo in needs_fix:
                print(f"  - {repo}")
            return 0

        succeeded = 0
        failed: list[tuple[str, str]] = []
        with classic_pat_session() as pat:
            for i, repo in enumerate(needs_fix, 1):
                ok, detail = enable_wiki(repo, pat)
                if ok:
                    print(f"  [{i}/{len(needs_fix)}] {repo}: {detail}")
                    succeeded += 1
                else:
                    print(f"ERROR: [{i}/{len(needs_fix)}] {repo}: FAILED — {detail}", file=sys.stderr)
                    failed.append((repo, detail))

        print(f"\nDone: {succeeded}/{len(needs_fix)} wikis enabled")
        if failed:
            summary = "; ".join(f"{r} ({d})" for r, d in failed[:10])
            print(f"ERROR: Failed: {', '.join(r for r, _ in failed)}", file=sys.stderr)
            alert.alert_operator(
                what="enable_wikis failed on one or more repos",
                where="tools/enable_wikis.py:main",
                cause=summary,
                consequence=f"{len(failed)}/{len(needs_fix)} repo(s) failed; exited 1",
            )
            return 1
        return 0
    except subprocess.CalledProcessError:
        return 1
    except Exception as exc:  # noqa: BLE001
        cause = f"{type(exc).__name__}: {exc}"
        print(f"ERROR: enable_wikis failed: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="enable_wikis failed",
            where="tools/enable_wikis.py:main",
            cause=cause,
            consequence="wiki enablement aborted with exit 1",
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
