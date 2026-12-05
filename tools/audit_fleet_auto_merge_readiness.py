#!/usr/bin/env python3
"""Comprehensive fleet audit: is each repo ready for PRs to auto-merge?

THIS SCRIPT MUST BE RUN BY THE USER, NOT BY AN AGENT.
Uses an in-process classic PAT (ADR-0216).

A repo is auto-merge-ready iff its branch protection is strict
(>=1 review, status checks required, enforce_admins, no force pushes).

The Actions secrets REVIEWER_APP_ID + REVIEWER_APP_PRIVATE_KEY were a
dimension until #4724. Nothing reads them any more: their only readers were
the Auto Review caller and the reusable workflow it calls, whose only job is
`if: false` (#3663). The pr-sentinel Worker approves as Cerberus with its own
copy of the key (CERBERUS_PRIVATE_KEY_B64). The readers were searched on
#4724. The secrets are still reported in the TSV
(`actions_secrets_complete`) for visibility, and never factor into the
verdict.

The Auto Review caller (.github/workflows/auto-reviewer.yml) was a dimension
until #4719. The reusable workflow it calls is retired (#3663: every job
`if: false`) and the pr-sentinel Worker approves as Cerberus, so the caller
is being removed fleet-wide and a repository without it is ready. Its
presence is still reported in the TSV (`workflow_present`) for visibility,
and never factors into the verdict.

Dimension 4 (Dependabot-scope secrets) was originally included but
DROPPED per #1131. Cerberus is the agent fence -- it gates PRs created
by an agent acting under user credentials. Dependabot PRs have a
separate governance path via tools/dependabot_review.py and do not
go through Cerberus. The Dependabot scope's emptiness is therefore not
a readiness blocker; the noisy auto-reviewer failure on dependabot PRs
is fixed by the workflow-level skip landed in #1131.

The Dependabot-scope check is still reported in the TSV for visibility,
but no longer factors into the READY/NOT_READY verdict.

Output:
  - audit_fleet_auto_merge_readiness_results.tsv (one row per repo)
  - Summary printed listing every NOT_READY repo with the failing dims
    and every UNKNOWN repo with its error
  - A closing line giving the READY, NOT_READY and UNKNOWN counts (#3119)

Exit codes: 0 every audited repo READY; 1 any repo NOT_READY and none
UNKNOWN; 2 any repo UNKNOWN (could not be determined); 1 the audit itself
failed.

Issue: #1128 | Related: #1131 (architectural correction), #1124 (protection)
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

import requests

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _pat_session import classic_pat_session

from assemblyzero.core import alert
from tools._fleet_outcome import FleetOutcome

GITHUB_USER = "martymcenroe"
GH_API = "https://api.github.com"
HTTP_TIMEOUT_S = 30
WORKFLOW_PATH = ".github/workflows/auto-reviewer.yml"
# Reported, never required (#4724): nothing reads these since Auto Review's retirement.
CERBERUS_SECRETS = {"REVIEWER_APP_ID", "REVIEWER_APP_PRIVATE_KEY"}
DEFAULT_OUTPUT = Path("audit_fleet_auto_merge_readiness_results.tsv")


@dataclass
class RepoReadiness:
    name: str
    default_branch: str | None = None
    protection_strict: bool | None = None
    workflow_present: bool | None = None
    actions_secrets_complete: bool | None = None
    dependabot_secrets_complete: bool | None = None
    failures: list[str] = field(default_factory=list)
    informational_errors: list[str] = field(default_factory=list)
    error: str | None = None

    @property
    def verdict(self) -> str:
        if self.error:
            return "UNKNOWN"
        if self.failures:
            return "NOT_READY"
        return "READY"

    def tsv_row(self) -> str:
        return "\t".join([
            self.name,
            self.verdict,
            self.default_branch or "",
            _b(self.protection_strict),
            _b(self.workflow_present),
            _b(self.actions_secrets_complete),
            _b(self.dependabot_secrets_complete),
            ",".join(self.failures),
            self.error or "",
        ])


def _b(v: bool | None) -> str:
    return "" if v is None else str(v)


TSV_HEADER = (
    "repo\tverdict\tdefault_branch\tprotection_strict\tworkflow_present\t"
    "actions_secrets_complete\tdependabot_secrets_complete\tfailures\terror"
)


def _headers(pat: str) -> dict[str, str]:
    return {
        "Authorization": f"token {pat}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _api_get(url: str, pat: str) -> tuple[int, dict | list | None]:
    try:
        r = requests.get(url, headers=_headers(pat), timeout=HTTP_TIMEOUT_S)
    except requests.RequestException as e:
        print(f"ERROR: GitHub API GET {url} failed: {e}", file=sys.stderr)
        return 0, {"_error": str(e)}
    try:
        body = r.json() if r.text else None
    except ValueError as exc:
        raise ValueError(
            f"GitHub API GET {url} returned undecodable JSON (status {r.status_code}): "
            f"{r.text[:200]!r}"
        ) from exc
    return r.status_code, body


def list_repos() -> list[dict]:
    """List martymcenroe repos via gh CLI (read-only; fine-grained PAT OK)."""
    result = subprocess.run(
        ["gh", "repo", "list", GITHUB_USER, "--limit", "200",
         "--json", "name,defaultBranchRef,isArchived,isFork"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        check=False, timeout=60,
    )
    if result.returncode != 0:
        cause = f"gh repo list failed: {result.stderr.strip()[:300]}"
        print(f"ERROR: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="auto-merge readiness audit failed to list repos",
            where="tools/audit_fleet_auto_merge_readiness.py:list_repos",
            cause=cause,
            consequence="audit aborted with exit 1",
        )
        sys.exit(1)
    return json.loads(result.stdout or "[]")


def check_protection(repo: str, default: str, pat: str) -> tuple[bool | None, str | None]:
    """Return (is_strict, error). is_strict=None on error."""
    code, body = _api_get(
        f"{GH_API}/repos/{GITHUB_USER}/{repo}/branches/{default}/protection", pat,
    )
    if code == 404:
        return False, None  # unprotected
    if code == 0 or not isinstance(body, dict):
        return None, f"protection GET {code}"
    if code >= 300:
        return None, f"protection GET {code}"

    rpr = body.get("required_pull_request_reviews") or {}
    rsc = body.get("required_status_checks") or {}
    enforce = body.get("enforce_admins") or {}
    afp = body.get("allow_force_pushes") or {}

    reviews_ok = rpr.get("required_approving_review_count", 0) >= 1
    checks_ok = bool((rsc.get("contexts") or []) or (rsc.get("checks") or []))
    enforce_ok = bool(enforce.get("enabled")) if isinstance(enforce, dict) else False
    no_force = not (bool(afp.get("enabled")) if isinstance(afp, dict) else False)

    return (reviews_ok and checks_ok and enforce_ok and no_force), None


def check_workflow(repo: str, default: str, pat: str) -> tuple[bool | None, str | None]:
    """Return (workflow_present, error). Checks default-branch HEAD."""
    code, _body = _api_get(
        f"{GH_API}/repos/{GITHUB_USER}/{repo}/contents/{WORKFLOW_PATH}?ref={default}", pat,
    )
    if code == 404:
        return False, None
    if code == 200:
        return True, None
    return None, f"workflow GET {code}"


def check_secrets(repo: str, scope: str, pat: str) -> tuple[bool | None, str | None]:
    """scope: 'actions' or 'dependabot'. Returns (all_present, error)."""
    code, body = _api_get(
        f"{GH_API}/repos/{GITHUB_USER}/{repo}/{scope}/secrets", pat,
    )
    if code != 200 or not isinstance(body, dict):
        return None, f"{scope}/secrets GET {code}"
    present = {s["name"] for s in body.get("secrets", [])}
    return CERBERUS_SECRETS.issubset(present), None


def audit_one(repo_obj: dict, pat: str) -> RepoReadiness:
    name = repo_obj["name"]
    default = (repo_obj.get("defaultBranchRef") or {}).get("name")
    r = RepoReadiness(name=name, default_branch=default)

    if not default:
        r.error = "no_default_branch"
        print(f"ERROR: {name}: no_default_branch", file=sys.stderr)
        return r

    # 1. Branch protection
    is_strict, err = check_protection(name, default, pat)
    r.protection_strict = is_strict
    if err:
        r.error = err
        print(f"ERROR: {name}: {err}", file=sys.stderr)
        return r
    if not is_strict:
        r.failures.append("branch_protection_not_strict")

    # 2. The retired Auto Review caller -- informational only (#4719):
    # lookup errors are logged loudly to stderr without changing verdict.
    has_wf, wf_err = check_workflow(name, default, pat)
    if wf_err:
        print(f"ERROR: {name}: {wf_err}", file=sys.stderr)
        r.informational_errors.append(wf_err)
    r.workflow_present = None if wf_err else has_wf

    # 3. Actions secrets -- informational only (#4724):
    # lookup errors are logged loudly to stderr without changing verdict.
    has_act, act_err = check_secrets(name, "actions", pat)
    if act_err:
        print(f"ERROR: {name}: {act_err}", file=sys.stderr)
        r.informational_errors.append(act_err)
    r.actions_secrets_complete = None if act_err else has_act

    # 4. Dependabot secrets -- informational only (#1131, #4724):
    # lookup errors are logged loudly, recorded in informational_errors, and alerted (#4652).
    has_dep, dep_err = check_secrets(name, "dependabot", pat)
    r.dependabot_secrets_complete = None if dep_err else has_dep
    if dep_err:
        print(f"ERROR: {name}: {dep_err}", file=sys.stderr)
        r.informational_errors.append(dep_err)
        alert.alert_operator(
            what="auto-merge readiness audit dependabot secrets lookup failed",
            where="tools/audit_fleet_auto_merge_readiness.py:audit_one",
            cause=f"{name}: {dep_err}",
            consequence="dependabot_secrets_complete left blank (informational dimension)",
        )

    return r


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.strip().split("\n")[0])
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--limit", type=int, default=None,
                        help="Audit only the first N repos (smoke test)")
    parser.add_argument("--repos", default=None,
                        help="Comma-separated repo names; overrides full discovery")
    args = parser.parse_args(argv)

    try:
        print("Listing repos via gh CLI (read-only)...")
        all_repos = list_repos()

        if args.repos:
            names = {r.strip() for r in args.repos.split(",") if r.strip()}
            repos = [r for r in all_repos if r["name"] in names]
        else:
            repos = [r for r in all_repos if not r.get("isArchived") and not r.get("isFork")]
            if args.limit:
                repos = repos[: args.limit]

        print(f"Auditing {len(repos)} repos across 4 dimensions...\n")

        results: list[RepoReadiness] = []
        with classic_pat_session() as pat:
            for i, repo_obj in enumerate(repos, 1):
                r = audit_one(repo_obj, pat)
                results.append(r)
                tag = r.verdict
                extra = (f" -- {', '.join(r.failures)}" if r.failures else "")
                err = (f" ERROR: {r.error}" if r.error else "")
                print(f"  [{i}/{len(repos)}] {r.name}: {tag}{extra}{err}")

        args.output.write_text(
            TSV_HEADER + "\n" + "\n".join(r.tsv_row() for r in results) + "\n",
            encoding="utf-8",
        )
        print(f"\nTSV written: {args.output.resolve()}")

        by_verdict: dict[str, list[RepoReadiness]] = {}
        for r in results:
            by_verdict.setdefault(r.verdict, []).append(r)

        print("\n" + "=" * 60)
        print("SUMMARY")
        print("=" * 60)
        for v in ("READY", "NOT_READY", "UNKNOWN"):
            count = len(by_verdict.get(v, []))
            print(f"  {v}: {count}")

        not_ready = by_verdict.get("NOT_READY", [])
        unknown = by_verdict.get("UNKNOWN", [])
        # The exit code follows the scheme tools/check_requirements.py
        # documents (#3124): 1 any NOT_READY, 2 any UNKNOWN.
        outcome = FleetOutcome(
            checked=len(results), failed=len(not_ready), not_determined=len(unknown),
        )
        # The closing line counts every repo audited, ready or not or
        # undetermined (#3119).
        tally = (
            f"READY={len(by_verdict.get('READY', []))}, "
            f"NOT_READY={len(not_ready)}, UNKNOWN={len(unknown)}"
        )
        if not_ready or unknown:
            if not_ready:
                print("\nREPOS NOT READY FOR AUTO-MERGE:", file=sys.stderr)
                for r in not_ready:
                    print(f"  - {r.name}: {', '.join(r.failures)}", file=sys.stderr)
            if unknown:
                print("\nERROR: REPOS WITH UNKNOWN VERDICT (CHECK ERRORS):", file=sys.stderr)
                for r in unknown:
                    print(f"  - {r.name}: {r.error}", file=sys.stderr)
            alert.alert_operator(
                what="auto-merge readiness audit found NOT_READY or UNKNOWN repos",
                where="tools/audit_fleet_auto_merge_readiness.py:main",
                cause=tally,
                consequence=f"audit exited {outcome.exit_code()}",
            )
            print(
                f"\nNOT READY FOR AUTO-MERGE: {tally} (UNKNOWN: could not be determined).",
                file=sys.stderr,
            )
            return outcome.exit_code()

        print(f"\nAll audited repos ready for auto-merge: {tally}.")
        return 0
    except Exception as exc:  # noqa: BLE001
        cause = f"{type(exc).__name__}: {exc}"
        print(f"ERROR: auto-merge readiness audit failed: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="auto-merge readiness audit failed",
            where="tools/audit_fleet_auto_merge_readiness.py:main",
            cause=cause,
            consequence="audit aborted with exit 1",
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
