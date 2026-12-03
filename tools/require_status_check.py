#!/usr/bin/env python3
"""Add one context to a branch's required status checks (#3447).

Generalizes the `--require-check` phase of a one-shot lander, since deleted
(#3154), which did this correctly but has owner, repo, branch and check name welded in
as module constants. A second repository needed the same operation; copying the
file again would have made three.

The target arrives entirely through argv. ADR-0216 is explicit about why: this
repository is public and some targets are not, so a hardcoded target name in a
tool, a docstring or a commit message is a membrane leak.

## Why this needs the classic PAT

The fleet's fine-grained PAT gets a 403 on branch protection in both directions,
reading as well as writing. So both calls here go through the admin-scope
classic PAT that this process gpg-decrypts in-heap per ADR-0216: the PAT lives
only as a local variable inside the `with classic_pat_session()` block, is
consumed by `requests` directly, and never reaches env, argv, disk or a log.

## Two traps this encodes

**Required checks are keyed by JOB, not by workflow.** A workflow named `Tests`
containing a job `pytest` registers a check called `pytest`. Requiring `Tests`
produces a check that never reports and a branch nothing can merge into. The
same keying trap appears from the other direction in `land_staged_workflow.py`,
where polling by check-run name silently reports a workflow as never registered.
This tool cannot tell which name you meant, so it prints the contexts already
present before writing: if the list holds job names and you are about to add
something that is not one, that is the moment to notice.

**Never require a check that has not been seen green.** It blocks every open PR
in the repository until somebody with admin scope removes it again. Land the
workflow, watch one run go green, then run this.

## What it refuses to do

Two states stop it rather than being improvised through, because each is a
decision about the repository and not a step in a task:

  - the branch has no protection at all
  - the branch is protected but required status checks are switched off

Turning either on changes what every pull request in that repo must satisfy.

## Usage

RUN THIS YOURSELF in your own Git Bash, never through an agent's Bash tool
(ADR-0216 section 6.1): a Python process an agent spawns is the agent's child,
and its heap is theoretically readable while the PAT is in scope.

    poetry run python tools/require_status_check.py --repo <R> --context <name>
    poetry run python tools/require_status_check.py --repo <R> --context <name> --apply

Dry-run by default per standard 0017; `--apply` is the mutation flag. The
addition is additive: contexts already required are left alone.

Rollback, with the same PAT:

    DELETE /repos/<owner>/<repo>/branches/<branch>/protection/required_status_checks/contexts
    body: {"contexts": ["<name>"]}
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import requests

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from _pat_session import classic_pat_session

from assemblyzero.core import alert

GH_API = "https://api.github.com"
DEFAULT_OWNER = "martymcenroe"
HTTP_TIMEOUT_S = 30


def _headers(pat: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {pat}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _protection_url(cfg: argparse.Namespace, suffix: str = "") -> str:
    return (
        f"{GH_API}/repos/{cfg.owner}/{cfg.repo}"
        f"/branches/{cfg.branch}/protection{suffix}"
    )


def read_protection(pat: str, cfg: argparse.Namespace) -> dict | None:
    """Return the branch's protection record, or None if it has none."""
    r = requests.get(_protection_url(cfg), headers=_headers(pat), timeout=HTTP_TIMEOUT_S)
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return dict(r.json())


def add_context(pat: str, cfg: argparse.Namespace) -> list[str]:
    """POST one context onto the existing list and return the new list.

    The POST .../required_status_checks/contexts endpoint appends. A PUT to
    /protection would replace the entire protection payload, so every setting
    not restated in the body would be silently dropped -- enforce_admins,
    review requirements, force-push blocks. Appending cannot do that.
    """
    r = requests.post(
        _protection_url(cfg, "/required_status_checks/contexts"),
        headers=_headers(pat),
        json={"contexts": [cfg.context]},
        timeout=HTTP_TIMEOUT_S,
    )
    r.raise_for_status()
    return list(r.json())


PASTE = "paste this output to the agent"


def run(pat: str, cfg: argparse.Namespace) -> int:
    """Do the work, then end with ONE verdict line on every path (#3734).

    The operator runs this. Its last line says whether it worked: `OK`, or
    `FAILED at: <step> -- paste this output to the agent`. The lines above it
    stay informative; the verdict is what he reads.
    """
    try:
        failed_at = _run(pat, cfg)
    except requests.RequestException as exc:
        print(f"  GitHub API error: {exc}")
        print(
            f"ERROR: GitHub API error for {cfg.owner}/{cfg.repo}@{cfg.branch}: {exc}",
            file=sys.stderr,
        )
        alert.alert_operator(
            what=f"query branch protection for {cfg.owner}/{cfg.repo}@{cfg.branch}",
            where="tools/require_status_check.py run",
            cause=f"{type(exc).__name__}: {exc}",
            consequence="required status check update failed with exit code 1",
            repo=cfg.repo,
        )
        failed_at = "the GitHub API call"
    if failed_at:
        print(f"FAILED at: {failed_at} -- {PASTE}")
        print(
            f"ERROR: FAILED at: {failed_at} ({cfg.owner}/{cfg.repo}@{cfg.branch})",
            file=sys.stderr,
        )
        alert.alert_operator(
            what=f"require status check '{cfg.context}' on {cfg.owner}/{cfg.repo}@{cfg.branch}",
            where="tools/require_status_check.py run",
            cause=f"stopped at {failed_at}",
            consequence="required status check was not added; exiting with code 1",
            repo=cfg.repo,
        )
        return 1
    print("OK")
    return 0


def _run(pat: str, cfg: argparse.Namespace) -> str | None:
    """The work. Returns the step that stopped it, or None when it finished."""
    target = f"{cfg.owner}/{cfg.repo}@{cfg.branch}"
    protection = read_protection(pat, cfg)

    if protection is None:
        print(
            f"{target} has no branch protection at all.\n"
            "Creating it decides what every pull request in that repository "
            "must satisfy, which is a decision about the repo rather than a "
            "step in this task. Stopping."
        )
        return "branch protection (none on this branch)"

    checks = protection.get("required_status_checks")
    if not isinstance(checks, dict):
        print(
            f"{target} is protected, but required status checks are switched "
            "off.\nTurning them on changes what every pull request must "
            "satisfy. Stopping."
        )
        return "required status checks (switched off on this branch)"

    contexts = list(checks.get("contexts") or [])
    print(f"  required status checks now : {contexts or '(none)'}")
    print(f"  adding                     : {cfg.context}")

    if cfg.context in contexts:
        print(f"  `{cfg.context}` is already required -- nothing to do.")
        return None

    if not cfg.apply:
        print("  DRY-RUN -- nothing written. Re-run with --apply.")
        return None

    try:
        now = add_context(pat, cfg)
    except requests.RequestException as exc:
        print(f"  GitHub API error: {exc}")
        print(
            f"ERROR: Failed adding required check '{cfg.context}' on "
            f"{cfg.owner}/{cfg.repo}@{cfg.branch}: {exc}",
            file=sys.stderr,
        )
        alert.alert_operator(
            what=f"add required status check '{cfg.context}' on {cfg.owner}/{cfg.repo}@{cfg.branch}",
            where="tools/require_status_check.py _run",
            cause=f"{type(exc).__name__}: {exc}",
            consequence="required status check was not added",
            repo=cfg.repo,
        )
        return "adding the required check"
    print(f"  required status checks are now: {now}")
    print(f"  `mergeable_state: clean` on {cfg.branch} now includes {cfg.context}.")
    return None


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--repo", required=True, help="Target repository name.")
    ap.add_argument(
        "--context",
        required=True,
        help="Check name to require. This is the JOB name, not the workflow name.",
    )
    ap.add_argument("--owner", default=DEFAULT_OWNER)
    ap.add_argument("--branch", default="main")
    ap.add_argument(
        "--apply",
        action="store_true",
        help="Actually write. Without it this reads and prints only.",
    )
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    cfg = parse_args(argv)
    reason = f"require check `{cfg.context}` on {cfg.owner}/{cfg.repo}@{cfg.branch}"
    with classic_pat_session(reason=reason) as pat:
        return run(pat, cfg)


def _cli_entry(argv: list[str] | None = None) -> int:
    """Entry-point wrapper that alerts the operator on unhandled exceptions."""
    try:
        return main(argv)
    except Exception as exc:  # noqa: BLE001
        print(
            f"ERROR: Unhandled exception in require_status_check: "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        alert.alert_operator(
            what="run require_status_check CLI",
            where="tools/require_status_check.py _cli_entry",
            cause=f"{type(exc).__name__}: {exc}",
            consequence="required status check tool aborted with exit code 1",
        )
        return 1


if __name__ == "__main__":
    sys.exit(_cli_entry())
