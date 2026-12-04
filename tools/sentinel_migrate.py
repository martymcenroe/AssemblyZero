#!/usr/bin/env python3
"""Migrate outlier repos to fleet-standard pr-sentinel branch protection.

Issue #960 / #886 Phase 2.

The target set is every repo whose row in `data/branch-protection-audit.csv`
gates branch protection on the legacy `issue-reference` check (app_id
15368, GitHub Actions workflow). Another tool regenerates that file, so the
set is whatever it lists on the day of the run, not a fixed count (#3243).
The fleet-standard is `pr-sentinel / issue-reference` (the pr-sentinel App,
whose ID is in config/fleet-ids.json; Cloudflare Worker), which recognizes the `No-Issue:` exemption that
dependabot and other automated tools rely on.

This script swaps that one required check for the fleet-standard one on
each target repo and keeps every other required check (#3242).
It uses the in-process classic-PAT pattern from #959: the PAT is
gpg-decrypted inside this Python process, lives only as a local heap
variable in the with-block, and is consumed by `requests` directly —
never via `gh` subprocess, never via env, never via argv.

Defensive checks (per repo):
  1. Confirm the repo is in the expected outlier state (currently
     gated on `issue-reference`); refuse to touch repos already on
     the fleet-standard.
  2. Refuse a repo whose protection requires other checks besides
     `issue-reference`, unless `--allow-other-checks` is passed; with it,
     those checks are carried through the PUT unchanged (#3242).
  3. Confirm the worker check (`pr-sentinel / issue-reference`) is
     SUCCESS on the latest commit on `main`; refuse to migrate to a
     check that would block all subsequent PRs.
  4. After the PUT, confirm the required set equals the intended one:
     every other check kept, `issue-reference` gone, the worker check
     added (#3242).

Usage:
    poetry run python tools/sentinel_migrate.py [--apply] [--allow-other-checks]

Without `--apply` the run is a dry run: it prints the GET → diff →
would-PUT plan for each repo and makes no PUT call (#3243). `--dry-run` is
accepted as a no-op alias for that default. `--apply` makes the PUT. The
run exits 1 when any repo errors or is refused.

The gpg-encrypted PAT must exist at ~/.secrets/classic-pat.gpg.
gpg-agent prompts on first call and caches the passphrase per its TTL.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path
from typing import Any

import requests

_TOOLS_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _TOOLS_DIR.parent
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import fleet_ids
from _pat_session import classic_pat_session

from assemblyzero.core import alert

GITHUB_USER = "martymcenroe"
GH_API = "https://api.github.com"
OLD_CONTEXT = "issue-reference"
NEW_CONTEXT = "pr-sentinel / issue-reference"
WORKER_APP_ID = int(fleet_ids.get("pr_sentinel_app_id"))  # the fleet's identifier file (#4165)
AUDIT_CSV = Path(__file__).resolve().parent.parent / "data" / "branch-protection-audit.csv"
HTTP_TIMEOUT_S = 30


def _gh_headers(pat: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {pat}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def find_outliers(audit_csv: Path = AUDIT_CSV) -> list[str]:
    """Return repo names where branch protection gates on OLD_CONTEXT."""
    outliers: list[str] = []
    with audit_csv.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row.get("contexts") == OLD_CONTEXT:
                outliers.append(row["repo"])
    return outliers


def get_branch_protection(repo: str, pat: str) -> dict[str, Any]:
    r = requests.get(
        f"{GH_API}/repos/{GITHUB_USER}/{repo}/branches/main/protection",
        headers=_gh_headers(pat),
        timeout=HTTP_TIMEOUT_S,
    )
    r.raise_for_status()
    return r.json()


def get_worker_check_status(repo: str, pat: str) -> str | None:
    """Return the conclusion of the worker check on the most recent PR.

    The Cloudflare Worker posts `pr-sentinel / issue-reference` only on PR
    events (opened, synchronize, edited, reopened) — NOT on push-to-main.
    So we verify the worker is healthy by checking its conclusion on the
    most recent PR's head commit (any state — open, closed, or merged).

    Returns 'success', 'failure', 'neutral', etc., or None if no PR exists
    or the check is missing on the most recent PR's head commit.
    """
    pr_resp = requests.get(
        f"{GH_API}/repos/{GITHUB_USER}/{repo}/pulls",
        params={"state": "all", "per_page": 1, "sort": "updated", "direction": "desc"},
        headers=_gh_headers(pat),
        timeout=HTTP_TIMEOUT_S,
    )
    pr_resp.raise_for_status()
    prs = pr_resp.json()
    if not prs:
        return None
    head_sha = prs[0]["head"]["sha"]

    cr_resp = requests.get(
        f"{GH_API}/repos/{GITHUB_USER}/{repo}/commits/{head_sha}/check-runs",
        params={"per_page": 100},
        headers=_gh_headers(pat),
        timeout=HTTP_TIMEOUT_S,
    )
    cr_resp.raise_for_status()
    for run in cr_resp.json().get("check_runs", []):
        if run.get("name") == NEW_CONTEXT:
            return run.get("conclusion")
    return None


def _fail_missing_field(field: str) -> None:
    msg = f"ERROR: branch protection GET response missing required field {field!r}"
    print(msg, file=sys.stderr)
    alert.alert_operator(
        what="Branch protection GET response missing required field",
        where="tools/sentinel_migrate.py:build_put_payload",
        cause=msg,
        consequence="refused to synthesize default PUT payload; raised ValueError",
    )
    raise ValueError(msg)


def _existing_checks(rsc: dict[str, Any]) -> list[dict[str, Any]]:
    """The required checks a GET response lists, in PUT shape.

    Reads `checks` when present, else the legacy `contexts` list, the same
    order `current_contexts` uses. An entry keeps its app_id only when GitHub
    reported one.
    """
    if rsc.get("checks"):
        checks: list[dict[str, Any]] = []
        for c in rsc["checks"]:
            entry: dict[str, Any] = {"context": c["context"]}
            if c.get("app_id") is not None:
                entry["app_id"] = c["app_id"]
            checks.append(entry)
        return checks
    return [{"context": c} for c in (rsc.get("contexts") or [])]


def build_put_payload(current: dict[str, Any]) -> dict[str, Any]:
    """Build the PUT payload from a GET response, swapping the required check.

    Every required check other than OLD_CONTEXT is carried through unchanged,
    and NEW_CONTEXT is added once (#3242): the PUT replaces the whole list, so
    a check left out of it stops being required.

    PUT body shape differs from GET response shape (GitHub API quirk):
      - GET nests fields under `required_status_checks` / `required_pull_request_reviews`
        with extra metadata (urls, etc.)
      - PUT expects flatter, normalized objects with only the writable fields.

    Raises ValueError (and alerts) when a required field is absent from the GET
    response, rather than silently writing defaults into branch protection.
    """
    rsc_in = current.get("required_status_checks")
    if not isinstance(rsc_in, dict) or "strict" not in rsc_in:
        _fail_missing_field("required_status_checks.strict")
    kept = [
        c for c in _existing_checks(rsc_in)
        if c["context"] not in (OLD_CONTEXT, NEW_CONTEXT)
    ]
    payload_rsc = {
        "strict": rsc_in["strict"],
        "checks": kept + [{"context": NEW_CONTEXT, "app_id": WORKER_APP_ID}],
    }

    if "enforce_admins" not in current or not isinstance(current["enforce_admins"], dict) or "enabled" not in current["enforce_admins"]:
        _fail_missing_field("enforce_admins.enabled")

    if "required_pull_request_reviews" not in current:
        _fail_missing_field("required_pull_request_reviews")
    rprv_in = current["required_pull_request_reviews"]
    payload_rprv: dict[str, Any] | None = None
    if rprv_in is not None:
        if not isinstance(rprv_in, dict):
            _fail_missing_field("required_pull_request_reviews")
        for key in (
            "dismiss_stale_reviews",
            "require_code_owner_reviews",
            "required_approving_review_count",
        ):
            if key not in rprv_in:
                _fail_missing_field(f"required_pull_request_reviews.{key}")
        payload_rprv = {
            "dismiss_stale_reviews": rprv_in["dismiss_stale_reviews"],
            "require_code_owner_reviews": rprv_in["require_code_owner_reviews"],
            "required_approving_review_count": rprv_in["required_approving_review_count"],
        }
        if "require_last_push_approval" in rprv_in:
            payload_rprv["require_last_push_approval"] = rprv_in["require_last_push_approval"]

    if "restrictions" not in current:
        _fail_missing_field("restrictions")
    restrictions_in = current["restrictions"]
    payload_restrictions: dict[str, Any] | None = None
    if restrictions_in is not None:
        if not isinstance(restrictions_in, dict):
            _fail_missing_field("restrictions")
        payload_restrictions = {
            "users": [u["login"] for u in restrictions_in.get("users", [])],
            "teams": [t["slug"] for t in restrictions_in.get("teams", [])],
            "apps": [a["slug"] for a in restrictions_in.get("apps", [])],
        }

    payload: dict[str, Any] = {
        "required_status_checks": payload_rsc,
        "enforce_admins": current["enforce_admins"]["enabled"],
        "required_pull_request_reviews": payload_rprv,
        "restrictions": payload_restrictions,
    }

    # GitHub allows a few optional extras to pass through if they were set.
    for opt in ("required_linear_history", "allow_force_pushes",
                "allow_deletions", "block_creations",
                "required_conversation_resolution", "lock_branch",
                "allow_fork_syncing"):
        v = current.get(opt)
        if isinstance(v, dict) and "enabled" in v:
            payload[opt] = v["enabled"]
        elif v is not None:
            payload[opt] = v

    return payload


def put_branch_protection(repo: str, payload: dict[str, Any], pat: str) -> dict[str, Any]:
    r = requests.put(
        f"{GH_API}/repos/{GITHUB_USER}/{repo}/branches/main/protection",
        headers=_gh_headers(pat),
        json=payload,
        timeout=HTTP_TIMEOUT_S,
    )
    r.raise_for_status()
    return r.json()


def current_contexts(protection: dict[str, Any]) -> list[str]:
    """Return the list of context names currently required, regardless of
    whether they live in `contexts` (legacy) or `checks` (new)."""
    rsc = protection.get("required_status_checks") or {}
    if rsc.get("checks"):
        return [c["context"] for c in rsc["checks"]]
    return list(rsc.get("contexts") or [])


def _is_failure_status(status: str) -> bool:
    return ": ERROR" in status or ": REFUSING" in status


def migrate_repo(
    repo: str, pat: str, dry_run: bool, allow_other_checks: bool = False
) -> str:
    """Migrate one repo. Returns a one-line status string.

    A repo that requires checks besides OLD_CONTEXT is refused unless
    `allow_other_checks` is set; with it, those checks are kept (#3242).
    """
    try:
        current = get_branch_protection(repo, pat)
    except requests.RequestException as e:
        msg = f"{repo}: ERROR fetching current protection — {type(e).__name__}: {e}"
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what="Failed to fetch current branch protection",
            where="tools/sentinel_migrate.py:migrate_repo",
            cause=f"{type(e).__name__}: {e}",
            consequence="migration failed for repo; run will exit 1",
            repo=repo,
        )
        return msg

    contexts_now = current_contexts(current)
    if NEW_CONTEXT in contexts_now and OLD_CONTEXT not in contexts_now:
        return f"{repo}: already on fleet-standard, skipping"
    if OLD_CONTEXT not in contexts_now:
        msg = (
            f"{repo}: REFUSING — current contexts={contexts_now} "
            f"do not match expected outlier shape (expected {OLD_CONTEXT!r})"
        )
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what="Refused sentinel migration due to unexpected protection shape",
            where="tools/sentinel_migrate.py:migrate_repo",
            cause=msg,
            consequence="migration refused for repo; run will exit 1",
            repo=repo,
        )
        return msg

    others = [c for c in contexts_now if c not in (OLD_CONTEXT, NEW_CONTEXT)]
    if others and not allow_other_checks:
        msg = (
            f"{repo}: REFUSING — protection also requires {others}; "
            f"pass --allow-other-checks to migrate it and keep them"
        )
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what="Refused sentinel migration because other required checks are present",
            where="tools/sentinel_migrate.py:migrate_repo",
            cause=msg,
            consequence="migration refused for repo; run will exit 1",
            repo=repo,
        )
        return msg

    worker_status = get_worker_check_status(repo, pat)
    if worker_status != "success":
        msg = (
            f"{repo}: REFUSING — worker check {NEW_CONTEXT!r} on main is "
            f"{worker_status!r} (must be 'success' before migration)"
        )
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what="Refused sentinel migration because worker check is not green",
            where="tools/sentinel_migrate.py:migrate_repo",
            cause=msg,
            consequence="migration refused for repo; run will exit 1",
            repo=repo,
        )
        return msg

    payload = build_put_payload(current)
    intended = [c["context"] for c in payload["required_status_checks"]["checks"]]

    if dry_run:
        diff = json.dumps(
            {
                "current_contexts": contexts_now,
                "would_set": payload["required_status_checks"],
                "kept": [c for c in intended if c in contexts_now],
                "removed": [c for c in contexts_now if c not in intended],
                "added": [c for c in intended if c not in contexts_now],
            },
            indent=2,
        )
        return f"{repo}: DRY-RUN\n{diff}"

    try:
        put_branch_protection(repo, payload, pat)
    except requests.RequestException as e:
        resp_text = getattr(getattr(e, "response", None), "text", "")[:200]
        msg = f"{repo}: ERROR applying protection — {type(e).__name__}: {e} {resp_text}".rstrip()
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what="Failed to apply branch protection via PUT",
            where="tools/sentinel_migrate.py:migrate_repo",
            cause=msg,
            consequence="migration failed for repo; run will exit 1",
            repo=repo,
        )
        return msg

    # #3242: the surviving set must equal the intended one; "new present, old
    # gone" also holds after a PUT that dropped every other required check.
    after = get_branch_protection(repo, pat)
    after_contexts = current_contexts(after)
    missing = sorted(set(intended) - set(after_contexts))
    unexpected = sorted(set(after_contexts) - set(intended))
    if not missing and not unexpected:
        kept = f" (kept {others})" if others else ""
        return f"{repo}: {OLD_CONTEXT} → {NEW_CONTEXT}  ✓{kept}"
    msg = (
        f"{repo}: ERROR — PUT succeeded but verification did not show expected state — "
        f"after={after_contexts} missing={missing} unexpected={unexpected}"
    )
    print(f"ERROR: {msg}", file=sys.stderr)
    alert.alert_operator(
        what="Post-PUT branch protection verification failed",
        where="tools/sentinel_migrate.py:migrate_repo",
        cause=msg,
        consequence="verification failed for repo; run will exit 1",
        repo=repo,
    )
    return msg


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--apply", action="store_true",
        help="Make the PUT. Without it the run is a dry run (#3243).",
    )
    mode.add_argument(
        "--dry-run", action="store_true",
        help="No-op alias for the default dry run, kept so existing invocations keep their meaning.",
    )
    parser.add_argument(
        "--allow-other-checks", action="store_true",
        help="Migrate a repo that requires other checks besides issue-reference, keeping them (#3242).",
    )
    args = parser.parse_args(argv)
    dry_run = not args.apply

    try:
        outliers = find_outliers(AUDIT_CSV)
        if not outliers:
            print("No outlier repos found in audit CSV. Nothing to do.")
            return 0

        print(f"Found {len(outliers)} outlier repo(s): {outliers}")

        failures: list[str] = []
        with classic_pat_session() as pat:
            for repo in outliers:
                status = migrate_repo(repo, pat, dry_run, args.allow_other_checks)
                print(status)
                if _is_failure_status(status):
                    failures.append(status)

        if dry_run:
            print("Dry run: no PUT was made. Pass --apply to make it.")

        if failures:
            summary = f"ERROR: sentinel_migrate failed on {len(failures)} of {len(outliers)} repo(s)"
            print(summary, file=sys.stderr)
            alert.alert_operator(
                what="sentinel_migrate completed with failures",
                where="tools/sentinel_migrate.py:main",
                cause="; ".join(failures),
                consequence="sentinel_migrate exited 1",
            )
            return 1

        return 0
    except Exception as exc:  # noqa: BLE001
        cause = f"{type(exc).__name__}: {exc}"
        print(f"ERROR: sentinel_migrate failed: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="sentinel_migrate failed with an unhandled exception",
            where="tools/sentinel_migrate.py:main",
            cause=cause,
            consequence="sentinel_migrate exited 1",
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
