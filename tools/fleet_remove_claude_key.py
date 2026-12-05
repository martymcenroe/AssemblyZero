#!/usr/bin/env python3
"""Fleet-wide removal of an inert `.unleashed.json` `claude.<key>` field.

AssemblyZero #1730 (model sweep), generalized in #1733 (`--key {model,effort}`).

The Claude wrapper retired both `--model` and `--effort` injection: session
shaping belongs to Claude Code's native settings hierarchy (the operator's
`/model` and `effortLevel` user defaults; a committed `.claude/settings.json`
for a deliberate per-repo pin). Any `claude.model` or `claude.effort` left in
a repo's `.unleashed.json` is dead config that misleads readers into thinking
it decides something. The scaffolder stopped minting the fields in #1727 and
#1732; this tool sweeps the existing fleet, one key per run.

For each named repo this tool:

  1. Skips if the repo or its `.unleashed.json` does not exist on origin.
  2. Skips if `claude.<key>` is absent (idempotent re-runs).
  3. Skips if an open PR from a prior run FOR THIS KEY exists (idempotent).
  4. Files a per-repo issue describing the change.
  5. Creates a branch from the default-branch HEAD.
  6. Removes ONLY `claude.<key>` via the Contents API — key order, sibling
     fields, 2-space indent, LF endings, trailing newline preserved.
  7. Opens a PR carrying `Closes #N` for that repo's issue.
  8. Polls `mergeable_state` until clean/unstable, then squash-merges.
  9. Verifies the merge actually landed before reporting success.

All GitHub access goes through the ambient `gh` CLI auth: `.unleashed.json`
is a plain contents path, so no elevated scopes are needed (contrast
`fleet_set_permission_mode.py`, which predates that distinction and uses the
classic-PAT session). Every `gh` call goes through an injectable runner so
the logic is unit-testable with a scripted fake — no live GitHub required.

Generated issue/PR bodies carry no cross-repo references: each repo's
artifacts describe the change in that repo only.

Usage:
    poetry run python tools/fleet_remove_claude_key.py --key model  --repos a,b
    poetry run python tools/fleet_remove_claude_key.py --key effort --repos a,b --apply

Dry-run is the default: prints the per-repo plan and the exact resulting
JSON, takes no action. `--apply` mutates.

A --repos list longer than --limit (default MAX_REPOS_PER_RUN) is refused whole
with exit 2: no repo is processed and nothing is dropped silently (#3177).
"""
from __future__ import annotations

import argparse
import base64
import json
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from assemblyzero.core import alert

GITHUB_USER = "martymcenroe"
TARGET_PATH = ".unleashed.json"
VALID_KEYS = ("model", "effort")
HTTP_TIMEOUT_S = 60
POLL_INTERVAL_S = 10
MERGEABLE_TIMEOUT_S = 300
MAX_REPOS_PER_RUN = 100

# Mergeable states that never resolve by waiting (mirrors tracked_pr_land).
TERMINAL_BAD_STATES = {"dirty", "draft"}
# States good enough to merge: `unstable` means non-required checks are still
# running; required ones passed (fleet merges gate on a single required check).
MERGEABLE_OK_STATES = {"clean", "unstable"}

# Per-key rationale sentence used in generated issue/PR bodies.
KEY_CONTEXT = {
    "model": (
        "model choice belongs to Claude Code's native settings hierarchy "
        "(the operator's `/model` default; a committed "
        "`.claude/settings.json` for a deliberate per-repo pin)"
    ),
    "effort": (
        "effort belongs to the operator's `effortLevel` user setting "
        "(a committed `.claude/settings.json` covers a deliberate "
        "per-repo pin)"
    ),
}

ISSUE_BODY_TEMPLATE = """## Context

The Claude wrapper no longer reads `claude.{key}` from `.unleashed.json` —
{context}. This repo's `.unleashed.json` still carries the key, where it is
dead config that misleads readers.

## Scope

Remove ONLY `claude.{key}`. Sibling fields are preserved, as are key order,
indent, and line endings. No behavior change: the wrapper ignores the key at
every version still in service.

Filed and processed automatically by `tools/fleet_remove_claude_key.py`
in AssemblyZero.
"""

PR_BODY_TEMPLATE = """## Summary

Removes the inert `claude.{key}` key from `.unleashed.json`. The Claude
wrapper no longer reads it; {context}. Sibling fields, key order, indent,
and line endings are preserved. No behavior change.

Filed and processed automatically by `tools/fleet_remove_claude_key.py`
in AssemblyZero.

Closes #{issue_number}
"""


class GhError(RuntimeError):
    """A gh api call failed in a way the caller did not expect."""


Runner = Callable[..., subprocess.CompletedProcess]


def branch_suffix(key: str) -> str:
    return f"remove-claude-{key}"


def issue_title(key: str) -> str:
    return f"Remove inert claude.{key} from .unleashed.json"


def run(cmd: list[str], *, timeout: int = HTTP_TIMEOUT_S,
        input: str | None = None) -> subprocess.CompletedProcess:
    """Default runner. UTF-8 + replace-errors so gh output never crashes on
    the Windows cp1252 default console encoding."""
    return subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8",
        errors="replace", check=False, timeout=timeout, input=input,
    )


def gh_api(runner: Runner, path: str, *, method: str = "GET",
           payload: dict | None = None, ok_404: bool = False) -> Any | None:
    """One gh api call. Returns parsed JSON, or None on 404 when ok_404."""
    cmd = ["gh", "api", path]
    if method != "GET":
        cmd += ["-X", method]
    kwargs: dict[str, Any] = {}
    if payload is not None:
        cmd += ["--input", "-"]
        kwargs["input"] = json.dumps(payload)
    proc = runner(cmd, timeout=HTTP_TIMEOUT_S, **kwargs)
    if proc.returncode != 0:
        if ok_404 and "404" in (proc.stderr or ""):
            return None
        raise GhError(f"gh api {method} {path} failed: {proc.stderr.strip()[:300]}")
    out = (proc.stdout or "").strip()
    return json.loads(out) if out else {}


def compute_new_content(current_b64: str, key: str) -> str | None:
    """New `.unleashed.json` text with `claude.<key>` removed.

    Returns None when there is nothing to do (no claude block / no such
    key). Preserves key order and sibling fields; emits the fleet house
    style: 2-space indent, LF-only, trailing newline, non-ASCII unescaped.
    """
    raw = base64.b64decode(current_b64).decode("utf-8")
    cfg = json.loads(raw)
    claude = cfg.get("claude")
    if not isinstance(claude, dict) or key not in claude:
        return None
    del claude[key]
    return json.dumps(cfg, indent=2, ensure_ascii=False) + "\n"


def find_existing_pr(runner: Runner, repo: str, key: str) -> int | None:
    """Open PR from a prior run of this tool FOR THIS KEY, if any."""
    prs = gh_api(runner, f"repos/{GITHUB_USER}/{repo}/pulls?state=open&per_page=50")
    for pr in prs or []:
        if pr.get("head", {}).get("ref", "").endswith(branch_suffix(key)):
            return pr["number"]
    return None


def wait_for_mergeable(runner: Runner, repo: str, pr_number: int,
                       *, timeout_s: int = MERGEABLE_TIMEOUT_S,
                       interval_s: int = POLL_INTERVAL_S,
                       sleep: Callable[[float], None] = time.sleep,
                       clock: Callable[[], float] = time.monotonic) -> str:
    """Poll mergeable_state until an OK state, a terminal-bad state, or timeout."""
    deadline = clock() + timeout_s
    state = "unknown"
    while clock() < deadline:
        pr = gh_api(runner, f"repos/{GITHUB_USER}/{repo}/pulls/{pr_number}")
        state = pr.get("mergeable_state") or "unknown"
        if state in MERGEABLE_OK_STATES:
            return state
        if state in TERMINAL_BAD_STATES:
            return state
        print(f"  PR #{pr_number} mergeable_state={state} -> wait")
        sleep(interval_s)
    print(
        f"ERROR: {repo} PR #{pr_number} timed out waiting for mergeable_state "
        f"(last state: {state})",
        file=sys.stderr,
    )
    alert.alert_operator(
        what=f"wait for {repo} PR #{pr_number} to become mergeable",
        where="tools/fleet_remove_claude_key.py wait_for_mergeable",
        cause=f"mergeable poll timed out after {timeout_s}s (last state: {state})",
        consequence="PR left unmerged; repo reported as STUCK",
        repo=repo,
    )
    return f"timeout:{state}"


def process_repo(runner: Runner, repo: str, apply: bool, key: str) -> str:
    """Run the full cycle for one repo. Returns a one-line outcome."""
    print(f"\n=== {repo} ===")

    meta = gh_api(runner, f"repos/{GITHUB_USER}/{repo}", ok_404=True)
    if meta is None:
        print(f"ERROR: {repo}: repo not found on origin", file=sys.stderr)
        alert.alert_operator(
            what=f"inspect repository {repo}",
            where="tools/fleet_remove_claude_key.py process_repo",
            cause=f"repository {GITHUB_USER}/{repo} returned 404 (not found on origin)",
            consequence="named repository treated as an error; run will exit 1",
            repo=repo,
        )
        return "ERROR: repo not found on origin"
    default_branch = meta.get("default_branch")
    if not default_branch:
        cause = f"missing 'default_branch' in repository metadata for {repo}"
        alert.alert_operator(
            what=f"read default branch for {repo}",
            where="tools/fleet_remove_claude_key.py process_repo",
            cause=cause,
            consequence="refusing to assume 'main'; aborting repo",
            repo=repo,
        )
        raise KeyError(cause)

    info = gh_api(
        runner,
        f"repos/{GITHUB_USER}/{repo}/contents/{TARGET_PATH}?ref={default_branch}",
        ok_404=True,
    )
    if info is None:
        return f"skip: no {TARGET_PATH} on {default_branch}"

    new_content = compute_new_content(info["content"], key)
    if new_content is None:
        return f"skip: claude.{key} already absent"

    existing = find_existing_pr(runner, repo, key)
    if existing is not None:
        return f"skip: open PR #{existing} from a prior run"

    if not apply:
        print(new_content, end="")
        return "dry-run: would file issue, branch, edit, PR, merge"

    issue = gh_api(
        runner, f"repos/{GITHUB_USER}/{repo}/issues", method="POST",
        payload={
            "title": issue_title(key),
            "body": ISSUE_BODY_TEMPLATE.format(key=key, context=KEY_CONTEXT[key]),
        },
    )
    issue_number = issue["number"]
    print(f"  issue #{issue_number}")

    head = gh_api(runner, f"repos/{GITHUB_USER}/{repo}/git/ref/heads/{default_branch}")
    head_sha = head["object"]["sha"]
    branch = f"{issue_number}-{branch_suffix(key)}"
    gh_api(
        runner, f"repos/{GITHUB_USER}/{repo}/git/refs", method="POST",
        payload={"ref": f"refs/heads/{branch}", "sha": head_sha},
    )
    print(f"  branch {branch} @ {head_sha[:8]}")

    title = f"chore: remove inert claude.{key} from .unleashed.json (Closes #{issue_number})"
    gh_api(
        runner, f"repos/{GITHUB_USER}/{repo}/contents/{TARGET_PATH}", method="PUT",
        payload={
            "message": title,
            "content": base64.b64encode(new_content.encode("utf-8")).decode("ascii"),
            "sha": info["sha"],
            "branch": branch,
        },
    )
    print(f"  {TARGET_PATH} updated on {branch}")

    pr = gh_api(
        runner, f"repos/{GITHUB_USER}/{repo}/pulls", method="POST",
        payload={
            "title": title,
            "head": branch,
            "base": default_branch,
            "body": PR_BODY_TEMPLATE.format(
                key=key, context=KEY_CONTEXT[key], issue_number=issue_number,
            ),
        },
    )
    pr_number = pr["number"]
    print(f"  PR #{pr_number}")

    state = wait_for_mergeable(runner, repo, pr_number)
    if state not in MERGEABLE_OK_STATES:
        return (f"STUCK: PR #{pr_number} mergeable_state={state} -- "
                f"branch + issue retained for human review")

    gh_api(
        runner, f"repos/{GITHUB_USER}/{repo}/pulls/{pr_number}/merge", method="PUT",
        payload={"merge_method": "squash"},
    )

    merged = gh_api(runner, f"repos/{GITHUB_USER}/{repo}/pulls/{pr_number}")
    if not merged.get("merged"):
        msg = f"STUCK: PR #{pr_number} merge reported but merged=false -- verify by hand"
        print(f"ERROR: {repo}: {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"confirm squash merge of PR #{pr_number} in {repo}",
            where="tools/fleet_remove_claude_key.py process_repo",
            cause=msg,
            consequence="merge did not land; operator must verify by hand",
            repo=repo,
        )
        return msg
    sha = (merged.get("merge_commit_sha") or "")[:8]
    return f"merged: issue #{issue_number}, PR #{pr_number}, squash {sha}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--key", required=True, choices=VALID_KEYS,
                        help="Which claude.<key> field to remove fleet-wide")
    parser.add_argument("--repos", required=True,
                        help="Comma-separated owner-less repo names to sweep")
    parser.add_argument("--apply", action="store_true",
                        help="Mutate. Default is dry-run: print plan, take no action.")
    parser.add_argument("--limit", type=int, default=MAX_REPOS_PER_RUN,
                        help="Refuse the run (exit 2) when --repos names more repos than this.")
    args = parser.parse_args(argv)

    repos = [r.strip() for r in args.repos.split(",") if r.strip()]
    if not repos:
        print("ERROR: no repos given", file=sys.stderr)
        alert.alert_operator(
            what="validate --repos argument for fleet_remove_claude_key",
            where="tools/fleet_remove_claude_key.py main",
            cause="--repos resolved to empty list",
            consequence="sweep aborted with exit code 2",
        )
        return 2
    if len(repos) > args.limit:
        msg = (
            f"Refusing: {len(repos)} repos given, the cap is {args.limit}; "
            f"no repo was processed. Split the list into runs of at most {args.limit}."
        )
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what="validate --repos length for fleet_remove_claude_key",
            where="tools/fleet_remove_claude_key.py main",
            cause=msg,
            consequence="sweep aborted with exit code 2",
        )
        return 2

    mode = "APPLY" if args.apply else "DRY-RUN"
    print(f"fleet_remove_claude_key [{mode}] key={args.key} over {len(repos)} repo(s)")

    outcomes: dict[str, str] = {}
    for repo in repos:
        try:
            outcomes[repo] = process_repo(run, repo, args.apply, args.key)
        except (GhError, KeyError, json.JSONDecodeError) as exc:
            outcomes[repo] = f"ERROR: {type(exc).__name__}: {exc}"
            print(
                f"ERROR: {repo} failed during sweep (key={args.key}): "
                f"{type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
            alert.alert_operator(
                what=f"remove claude.{args.key} in {repo}",
                where="tools/fleet_remove_claude_key.py main",
                cause=f"{type(exc).__name__}: {exc}",
                consequence="repo failed mid-cycle (partial issue/branch may exist); exiting 1",
                repo=repo,
            )
        print(f"  -> {outcomes[repo]}")

    print("\n===== summary =====")
    stuck = 0
    for repo, outcome in outcomes.items():
        print(f"{repo}: {outcome}")
        if outcome.startswith(("STUCK", "ERROR")):
            stuck += 1
    return 1 if stuck else 0


def _cli_entry(argv: list[str] | None = None) -> int:
    """Entry-point wrapper that alerts the operator on unhandled exceptions."""
    try:
        return main(argv)
    except Exception as exc:  # noqa: BLE001
        print(
            f"ERROR: Unhandled exception in fleet_remove_claude_key: "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        alert.alert_operator(
            what="run fleet_remove_claude_key CLI",
            where="tools/fleet_remove_claude_key.py _cli_entry",
            cause=f"{type(exc).__name__}: {exc}",
            consequence="sweep aborted with exit code 1",
        )
        return 1


if __name__ == "__main__":
    sys.exit(_cli_entry())
