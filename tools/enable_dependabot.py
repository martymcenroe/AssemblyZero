#!/usr/bin/env python3
"""Enable Dependabot on existing repos via REST API (#1331).

The defect this addresses: private repos created via runbooks 0901+0927
land with `.github/dependabot.yml` in place but Dependabot itself
disabled at the repo settings level. Result: yml is inert, no PRs emit,
the wedge starves. Confirmed 2026-05-26 on a private decorative-deps
fixture repo — 11+ hours after yml landed + 65 decorative deps pinned to
~12-18mo old versions, zero dependabot PRs opened.

What this tool does (per target repo):
  1. GET /repos/{owner}/{repo} — read current security_and_analysis state
  2. PATCH /repos/{owner}/{repo} with security_and_analysis enabling
     Dependabot security updates
  3. PUT /repos/{owner}/{repo}/vulnerability-alerts — enable alerts
  4. PUT /repos/{owner}/{repo}/automated-security-fixes — enable
     automated fixes
  5. With --apply, GET each of those settings back and fail the repo on
     any that does not read "enabled" (#5106 R3, #1340)

Per ADR-0216: classic PAT decrypted in-process via classic_pat_session().
The PAT lives only in this Python process's heap; never in env, never in
subprocess argv, never via `gh auth`. **The OPERATOR runs this script,
not the agent** — the in-process protection assumes the Python process is
the operator's, not an agent's child.

Per AssemblyZero standard 0017: `--apply` flag required to mutate. Default
behavior is dry-run that reports what WOULD change.

Usage:
  poetry run python tools/enable_dependabot.py --repo OWNER/NAME
  poetry run python tools/enable_dependabot.py --repo OWNER/NAME --apply
  poetry run python tools/enable_dependabot.py --fleet
  poetry run python tools/enable_dependabot.py --fleet --apply

Exit codes:
  0 — completed (dry-run or apply); all targets processed without errors
  1 — argument or input error
  2 — one or more per-repo errors during processing (partial state)

Related:
  - #1331 — this issue
  - ADR-0216 — in-process classic PAT pattern
  - runbook 0901 — new project setup (to be updated to call this)
  - runbook 0927 — new repo human checklist (to be updated)
  - sibling: companion integration in new_repo_setup.py for new-repo creation
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests

# Captured at import time so exception handlers keep working even when unit
# tests patch `enable_dependabot.requests` with a MagicMock.
_REQUEST_EXCEPTION = requests.RequestException
_TRANSIENT_RETRY_DELAYS_S: tuple[float, ...] = (1.0, 2.0, 4.0)
_READ_BACK_RETRY_DELAYS_S: tuple[float, ...] = (1.0, 2.0)
_MAX_RETRY_AFTER_S = 30

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from assemblyzero.core import alert

try:
    from _pat_session import classic_pat_session
except ImportError:
    sys.path.insert(0, str(Path(__file__).parent))
    from _pat_session import classic_pat_session


GITHUB_USER = "martymcenroe"
FLEET_REPO_LIMIT = 200
HTTP_TIMEOUT_S = 30
READ_BACK_EP = "READ-BACK"
LANE_EP = "LANE"


# Two lanes by repository visibility (#5106). A private repository pays for
# every Dependabot updater run, rebase and CI run in billed Actions minutes,
# and ungrouped PRs rebase each other in a cascade, so its dependabot.yml
# groups minor+patch version updates, monthly, with at most 2 open PRs, and
# groups security updates per ecosystem (`applies-to: security-updates`). A
# public repository runs Actions at no cost and each reviewed PR counts on its
# own, so it gets ungrouped weekly updates with the fleet's limit of 5 and no
# security-updates group. GitHub has no REST endpoint for the repository's
# "Grouped security updates" Settings-page switch, so no tool sets it: the
# file does the grouping. new_repo.py renders the file from these names.
DEPENDABOT_PRIVATE_INTERVAL = "monthly"
DEPENDABOT_PRIVATE_PR_LIMIT = 2
DEPENDABOT_PUBLIC_INTERVAL = "weekly"
DEPENDABOT_PUBLIC_PR_LIMIT = 5
GROUPED_SECURITY_SWITCH_NOTE = (
    'the Settings-page switch "Grouped security updates" is not set by this tool'
)


def dependabot_lane(private: bool) -> str:
    """One-line description of the dependabot.yml lane for a visibility."""
    if private:
        return (
            f"private lane: grouped minor+patch, {DEPENDABOT_PRIVATE_INTERVAL}, "
            f"open-pull-requests-limit {DEPENDABOT_PRIVATE_PR_LIMIT}, "
            "one security-updates group per ecosystem"
        )
    return (
        f"public lane: ungrouped, {DEPENDABOT_PUBLIC_INTERVAL}, "
        f"open-pull-requests-limit {DEPENDABOT_PUBLIC_PR_LIMIT}, "
        "no security-updates group"
    )


# ────────────────────────────────────────────────────────────────────
# Public-API helper (the part new_repo_setup.py imports)
# ────────────────────────────────────────────────────────────────────


@dataclass
class EnableResult:
    """Per-repo result. One per target."""
    repo: str
    before: dict[str, Any]  # `security_and_analysis` block from GET
    actions: dict[str, str]  # endpoint -> "HTTP NNN" or "DRY-RUN" or "ERROR: ..."
    ok: bool  # True iff all actions succeeded (or all were dry-run)


def _is_transient_response(resp: Any) -> bool:
    """True when an HTTP response is transient and worth retrying."""
    status = getattr(resp, "status_code", 0)
    if status >= 500 or status == 429:
        return True
    if status == 403:
        headers = getattr(resp, "headers", None)
        if isinstance(headers, dict):
            for key, value in headers.items():
                if key.lower() == "x-ratelimit-remaining" and str(value).strip() == "0":
                    return True
    return False


def _retry_delay_for_response(resp: Any, default_delay: float) -> float:
    """Honor numeric Retry-After on 429 (bounded), else use default_delay."""
    headers = getattr(resp, "headers", None)
    if isinstance(headers, dict):
        for key, value in headers.items():
            if key.lower() == "retry-after":
                raw = str(value).strip()
                if raw.isascii() and raw.isdigit():
                    return float(min(int(raw), _MAX_RETRY_AFTER_S))
    return default_delay


def _http_with_retry(verb: str, url: str, **kwargs: Any) -> Any:
    """Call `requests.<verb>` with bounded backoff on transient 5xx/429/network errors.

    Routes through module-level `requests.<verb>` so existing tests that patch
    `enable_dependabot.requests` keep exercising the same seam. Permanent 4xx
    responses (404, non-ratelimit 403, 422) return immediately on attempt 1.
    """
    call = getattr(requests, verb)
    last_resp: Any = None
    for attempt in range(len(_TRANSIENT_RETRY_DELAYS_S) + 1):
        try:
            resp = call(url, **kwargs)
        except _REQUEST_EXCEPTION:
            if attempt >= len(_TRANSIENT_RETRY_DELAYS_S):
                raise
            time.sleep(_TRANSIENT_RETRY_DELAYS_S[attempt])
            continue
        last_resp = resp
        if not _is_transient_response(resp) or attempt >= len(_TRANSIENT_RETRY_DELAYS_S):
            return resp
        time.sleep(_retry_delay_for_response(resp, _TRANSIENT_RETRY_DELAYS_S[attempt]))
    return last_resp


def _evaluate_read_back(observed: dict[str, str], private: bool) -> tuple[bool, list[str]]:
    """Evaluate read-back settings; return (private_sa_omitted, mismatches)."""
    private_sa_omitted = (
        private
        and observed.get("dependabot_security_updates") == "absent"
        and observed.get("vulnerability-alerts") == "enabled"
        and observed.get("automated-security-fixes") == "enabled"
    )
    mismatches = [
        f"{setting} expected enabled, got {state}"
        for setting, state in observed.items()
        if state != "enabled"
        and not (private_sa_omitted and setting == "dependabot_security_updates")
    ]
    return private_sa_omitted, mismatches


def _is_read_back_propagation_lag(observed: dict[str, str], private: bool) -> bool:
    """True when mismatches look like transient disabled/absent lag, not an HTTP error."""
    bad_states = [
        state
        for setting, state in observed.items()
        if state != "enabled"
        and not (private and setting == "dependabot_security_updates" and state == "absent")
    ]
    return bool(bad_states) and all(state in ("disabled", "absent") for state in bad_states)


def _fail_repo_step(repo: str, endpoint: str, detail: str, consequence: str) -> None:
    """Emit a loud stderr ERROR and alert the operator for a failed repo step."""
    print(f"ERROR: enable_dependabot {repo} ({endpoint}): {detail}", file=sys.stderr)
    alert.alert_operator(
        what=f"Dependabot enablement failed on {endpoint}",
        where="tools/enable_dependabot.py:enable_dependabot_for_repo",
        cause=detail,
        consequence=consequence,
        repo=repo,
    )


def enable_dependabot_for_repo(
    owner: str,
    name: str,
    pat: str,
    apply: bool,
) -> EnableResult:
    """Enable Dependabot for one repo. Single-public function the
    scaffolder + the CLI both call.

    apply=False is a dry-run: reads current state, reports what would
    change, makes NO mutations.
    apply=True executes the three API calls, stopping on the first failure,
    then reads each setting back; any setting not "enabled" fails the repo.
    """
    repo = f"{owner}/{name}"
    headers = {
        "Authorization": f"token {pat}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }

    # Step 1: read current state. Always done, even in dry-run.
    actions: dict[str, str] = {}
    before: dict[str, Any] = {}
    try:
        r = _http_with_retry(
            "get",
            f"https://api.github.com/repos/{owner}/{name}",
            headers=headers, timeout=HTTP_TIMEOUT_S,
        )
        if r.status_code != 200:
            detail = f"HTTP {r.status_code} — {r.text[:200]}"
            _fail_repo_step(
                repo,
                "GET /repos",
                detail,
                "stopped Dependabot enablement for this repo",
            )
            return EnableResult(
                repo=repo,
                before={},
                actions={"GET /repos": detail},
                ok=False,
            )
        body = r.json()
        before = body.get("security_and_analysis") or {}
        private = body.get("private")
    except _REQUEST_EXCEPTION as e:
        detail = f"ERROR: {type(e).__name__}: {e}"
        _fail_repo_step(
            repo,
            "GET /repos",
            detail,
            "stopped Dependabot enablement for this repo",
        )
        return EnableResult(
            repo=repo,
            before={},
            actions={"GET /repos": detail},
            ok=False,
        )

    # Visibility picks the lane (#5106). Unknown visibility fails closed: the
    # lane line would otherwise name a lane the repo may not be in.
    if not isinstance(private, bool):
        detail = (
            f"FAILED: GET /repos gave no boolean 'private' (got {private!r}); "
            "the repo's visibility and lane are unknown"
        )
        _fail_repo_step(
            repo,
            "GET /repos",
            detail,
            "stopped Dependabot enablement for this repo",
        )
        return EnableResult(
            repo=repo,
            before=before,
            actions={"GET /repos": detail},
            ok=False,
        )
    visibility = "private" if private else "public"
    lane_line = (
        f"visibility={visibility}; {dependabot_lane(private)}; security-update "
        f"grouping comes from the {visibility} lane's dependabot.yml, and "
        f"{GROUPED_SECURITY_SWITCH_NOTE}"
    )
    actions[LANE_EP] = lane_line if apply else f"DRY-RUN {lane_line}"

    # Step 2: PATCH security_and_analysis to enable dependabot_security_updates.
    patch_ep = "PATCH security_and_analysis.dependabot_security_updates"
    if apply:
        try:
            r = _http_with_retry(
                "patch",
                f"https://api.github.com/repos/{owner}/{name}",
                headers=headers,
                json={
                    "security_and_analysis": {
                        "dependabot_security_updates": {"status": "enabled"},
                    }
                },
                timeout=HTTP_TIMEOUT_S,
            )
            if r.status_code not in (200, 204):
                detail = f"HTTP {r.status_code} — {r.text[:200]}"
                actions[patch_ep] = detail
                _fail_repo_step(
                    repo,
                    patch_ep,
                    detail,
                    "stopped remaining Dependabot steps for this repo",
                )
                return EnableResult(repo=repo, before=before, actions=actions, ok=False)
            actions[patch_ep] = f"HTTP {r.status_code}"
        except _REQUEST_EXCEPTION as e:
            detail = f"ERROR: {type(e).__name__}: {e}"
            actions[patch_ep] = detail
            _fail_repo_step(
                repo,
                patch_ep,
                detail,
                "stopped remaining Dependabot steps for this repo",
            )
            return EnableResult(repo=repo, before=before, actions=actions, ok=False)
    else:
        actions[patch_ep] = (
            "DRY-RUN (would PATCH dependabot_security_updates.status=enabled)"
        )

    # Step 3: PUT /vulnerability-alerts (no body — toggle).
    alerts_ep = "PUT vulnerability-alerts"
    if apply:
        try:
            r = _http_with_retry(
                "put",
                f"https://api.github.com/repos/{owner}/{name}/vulnerability-alerts",
                headers=headers, timeout=HTTP_TIMEOUT_S,
            )
            if r.status_code not in (204,):
                detail = f"HTTP {r.status_code} — {r.text[:200]}"
                actions[alerts_ep] = detail
                _fail_repo_step(
                    repo,
                    alerts_ep,
                    detail,
                    "stopped remaining Dependabot steps for this repo",
                )
                return EnableResult(repo=repo, before=before, actions=actions, ok=False)
            actions[alerts_ep] = f"HTTP {r.status_code}"
        except _REQUEST_EXCEPTION as e:
            detail = f"ERROR: {type(e).__name__}: {e}"
            actions[alerts_ep] = detail
            _fail_repo_step(
                repo,
                alerts_ep,
                detail,
                "stopped remaining Dependabot steps for this repo",
            )
            return EnableResult(repo=repo, before=before, actions=actions, ok=False)
    else:
        actions[alerts_ep] = "DRY-RUN (would PUT)"

    # Step 4: PUT /automated-security-fixes (no body — toggle).
    fixes_ep = "PUT automated-security-fixes"
    if apply:
        try:
            r = _http_with_retry(
                "put",
                f"https://api.github.com/repos/{owner}/{name}/automated-security-fixes",
                headers=headers, timeout=HTTP_TIMEOUT_S,
            )
            if r.status_code not in (204,):
                detail = f"HTTP {r.status_code} — {r.text[:200]}"
                actions[fixes_ep] = detail
                _fail_repo_step(
                    repo,
                    fixes_ep,
                    detail,
                    "Dependabot automated security fixes were not enabled for this repo",
                )
                return EnableResult(repo=repo, before=before, actions=actions, ok=False)
            actions[fixes_ep] = f"HTTP {r.status_code}"
        except _REQUEST_EXCEPTION as e:
            detail = f"ERROR: {type(e).__name__}: {e}"
            actions[fixes_ep] = detail
            _fail_repo_step(
                repo,
                fixes_ep,
                detail,
                "Dependabot automated security fixes were not enabled for this repo",
            )
            return EnableResult(repo=repo, before=before, actions=actions, ok=False)
    else:
        actions[fixes_ep] = "DRY-RUN (would PUT)"

    # Step 5: read every applied setting back (#5106 R3, #1340), allowing a
    # brief propagation retry if freshly written toggles lag on a new repo.
    if not apply:
        actions[READ_BACK_EP] = (
            "DRY-RUN (would GET each applied setting and compare with enabled)"
        )
        return EnableResult(repo=repo, before=before, actions=actions, ok=True)
    try:
        observed = read_back_state(owner, name, headers)
        private_sa_omitted, mismatches = _evaluate_read_back(observed, private)
        for delay_s in _READ_BACK_RETRY_DELAYS_S:
            if not mismatches or not _is_read_back_propagation_lag(observed, private):
                break
            time.sleep(delay_s)
            observed = read_back_state(owner, name, headers)
            private_sa_omitted, mismatches = _evaluate_read_back(observed, private)
    except _REQUEST_EXCEPTION as e:
        detail = f"ERROR: {type(e).__name__}: {e}"
        actions[READ_BACK_EP] = detail
        _fail_repo_step(
            repo,
            READ_BACK_EP,
            detail,
            "the applied Dependabot settings could not be verified for this repo",
        )
        return EnableResult(repo=repo, before=before, actions=actions, ok=False)
    if mismatches:
        detail = "FAILED READ-BACK: " + "; ".join(mismatches)
        actions[READ_BACK_EP] = detail
        _fail_repo_step(
            repo,
            READ_BACK_EP,
            detail,
            "the repo's Dependabot settings do not match what was applied",
        )
        return EnableResult(repo=repo, before=before, actions=actions, ok=False)
    if private_sa_omitted:
        actions[READ_BACK_EP] = (
            "verified: dependabot_security_updates=omitted-on-private"
            "(verified via automated-security-fixes=enabled), "
            "vulnerability-alerts=enabled, automated-security-fixes=enabled"
        )
    else:
        actions[READ_BACK_EP] = "verified: " + ", ".join(
            f"{setting}=enabled" for setting in observed
        )
    return EnableResult(repo=repo, before=before, actions=actions, ok=True)


def read_back_state(owner: str, name: str, headers: dict[str, str]) -> dict[str, str]:
    """GET each setting the apply path changes; return setting -> observed state.

    An observed state is "enabled", "disabled", "absent", or "HTTP NNN" for
    a response that says neither. Only GETs: this never mutates.
      - GET /repos/{o}/{r}: security_and_analysis.dependabot_security_updates.status
      - GET /repos/{o}/{r}/vulnerability-alerts: 204 enabled, 404 disabled
      - GET /repos/{o}/{r}/automated-security-fixes: 200 with {"enabled": bool}
    """
    base = f"https://api.github.com/repos/{owner}/{name}"
    observed: dict[str, str] = {}

    r = _http_with_retry("get", base, headers=headers, timeout=HTTP_TIMEOUT_S)
    if r.status_code == 200:
        sa = r.json().get("security_and_analysis") or {}
        status = (sa.get("dependabot_security_updates") or {}).get("status")
        observed["dependabot_security_updates"] = status or "absent"
    else:
        observed["dependabot_security_updates"] = f"HTTP {r.status_code}"

    r = _http_with_retry(
        "get", f"{base}/vulnerability-alerts", headers=headers, timeout=HTTP_TIMEOUT_S,
    )
    observed["vulnerability-alerts"] = {204: "enabled", 404: "disabled"}.get(
        r.status_code, f"HTTP {r.status_code}"
    )

    r = _http_with_retry(
        "get", f"{base}/automated-security-fixes", headers=headers, timeout=HTTP_TIMEOUT_S,
    )
    if r.status_code == 200:
        enabled = r.json().get("enabled")
        observed["automated-security-fixes"] = (
            "enabled" if enabled is True else "disabled" if enabled is False else "absent"
        )
    else:
        observed["automated-security-fixes"] = f"HTTP {r.status_code}"
    return observed


# ────────────────────────────────────────────────────────────────────
# Fleet enumeration
# ────────────────────────────────────────────────────────────────────


def list_fleet_repos(user: str = GITHUB_USER) -> list[str]:
    """List user-owned, non-fork, non-archive repos as 'owner/name' strings.

    Mirrors dependabot_review.py topology but does NOT filter to Poetry —
    Dependabot version-updates can target any ecosystem (pip, npm, docker,
    github-actions, cargo, etc.). Anything with `.github/dependabot.yml`
    on `main` is a valid target. We let the API tell us which actually
    have the yml; this function just enumerates the candidate set.
    """
    result = subprocess.run(
        ["gh", "repo", "list", user,
         "--limit", str(FLEET_REPO_LIMIT),
         "--json", "name,nameWithOwner,isArchived,isFork"],
        check=False, capture_output=True, text=True, timeout=60,
    )
    if result.returncode != 0:
        detail = result.stderr.strip() or f"exit code {result.returncode}"
        print(f"ERROR: Failed to list fleet repos for {user}: {detail}", file=sys.stderr)
        alert.alert_operator(
            what="Failed to list fleet repos via gh",
            where="tools/enable_dependabot.py:list_fleet_repos",
            cause=f"gh repo list exited {result.returncode}: {detail}",
            consequence="enable_dependabot exited 1",
        )
        sys.exit(1)
    repos = json.loads(result.stdout or "[]")
    return [
        r["nameWithOwner"] for r in repos
        if not r.get("isArchived") and not r.get("isFork")
    ]


# ────────────────────────────────────────────────────────────────────
# CLI
# ────────────────────────────────────────────────────────────────────


def _format_result(r: EnableResult, apply: bool) -> str:
    """One-block summary per repo for human-readable output."""
    lines = [f"=== {r.repo} ==="]
    if r.before:
        current = r.before.get("dependabot_security_updates", {}).get("status", "unknown")
        lines.append(f"  Before: dependabot_security_updates = {current}")
    else:
        lines.append("  Before: (could not read state)")
    for endpoint, status in r.actions.items():
        lines.append(f"  {endpoint}: {status}")
    if not r.ok:
        lines.append("  >>> ERRORS encountered")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Enable Dependabot on existing repos via REST API (#1331). "
                    "Per ADR-0216 — operator runs, not the agent.",
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--repo",
        metavar="OWNER/NAME",
        help="Single repo to enable (e.g., martymcenroe/AssemblyZero)",
    )
    group.add_argument(
        "--fleet",
        action="store_true",
        help="All user-owned non-fork non-archive repos (mirrors dependabot_review.py)",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Mutate. Default: dry-run (reads state + reports what would change).",
    )
    parser.add_argument(
        "--user",
        default=GITHUB_USER,
        help=f"GitHub user for --fleet enumeration (default: {GITHUB_USER})",
    )
    args = parser.parse_args(argv)

    # Resolve targets.
    try:
        if args.repo:
            if "/" not in args.repo:
                msg = f"ERROR: --repo expects OWNER/NAME format, got {args.repo!r}"
                print(msg, file=sys.stderr)
                alert.alert_operator(
                    what="Invalid --repo argument",
                    where="tools/enable_dependabot.py:main",
                    cause=msg,
                    consequence="enable_dependabot exited 1",
                )
                return 1
            targets = [args.repo]
        else:
            targets = list_fleet_repos(args.user)

        print(f"Targets: {len(targets)} repo(s)")
        if not args.apply:
            print("DRY-RUN MODE (no mutations will be made). Pass --apply to enable.")
        print()

        n_errored = 0
        with classic_pat_session() as pat:
            for target in targets:
                owner, name = target.split("/", 1)
                result = enable_dependabot_for_repo(owner, name, pat, args.apply)
                print(_format_result(result, args.apply))
                print()
                if not result.ok:
                    n_errored += 1

        if n_errored:
            msg = f"ERROR: {n_errored} of {len(targets)} repo(s) had errors"
            print(msg, file=sys.stderr)
            alert.alert_operator(
                what="Dependabot enablement completed with per-repo errors",
                where="tools/enable_dependabot.py:main",
                cause=msg,
                consequence="enable_dependabot exited 2",
            )
            return 2
        if args.apply:
            print(f"Done. {len(targets)} repo(s) processed.")
        else:
            print(f"Dry-run complete. {len(targets)} repo(s) inspected. Re-run with --apply to mutate.")
        return 0
    except Exception as exc:  # noqa: BLE001
        cause = f"{type(exc).__name__}: {exc}"
        print(f"ERROR: enable_dependabot failed: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="enable_dependabot crashed with an unhandled exception",
            where="tools/enable_dependabot.py:main",
            cause=cause,
            consequence="enable_dependabot aborted with exit 1",
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
