#!/usr/bin/env python3
"""GitHub Protection Audit & Probe Script.

Two modes:
  --audit   Read branch protection, rulesets, and enforcement settings
            (requires classic token with repo + admin:repo_hook + read:org)
  --probe   Test what the current token can/cannot do via API calls
            (works with any token — records HTTP status codes as evidence)

Both modes scan ALL repos under the account via `gh repo list`.

Usage:
    # Full audit + probe with classic token
    poetry run python tools/github_protection_audit.py --audit --probe

    # Probe-only with fine-grained PAT
    poetry run python tools/github_protection_audit.py --probe

    # Audit-only, no file save
    poetry run python tools/github_protection_audit.py --audit --no-save

Issue #TBD: GitHub Protection Audit Tool
"""

import argparse
import atexit
import json
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent))

from assemblyzero.core import alert
from assemblyzero.telemetry import flush, track_tool

atexit.register(flush)


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------

@dataclass
class ProbeResult:
    """Result of a single API probe."""

    probe_id: str         # P01, P02, etc.
    repo: str             # owner/repo
    endpoint: str         # API path
    method: str           # GET, PUT, DELETE, etc.
    http_status: int      # 200, 403, 404
    verdict: str          # PROTECTED, VULNERABLE, INFORMATIONAL, N/A
    attack_category: str  # e.g. "Reconnaissance"
    attack_technique: str # MITRE ATT&CK ID
    detail: str = ""      # response snippet or note


@dataclass
class AuditCheck:
    """Result of a single audit check."""

    check_id: str   # A01, A02, etc.
    repo: str       # owner/repo
    setting: str    # what was checked
    expected: str   # expected value
    actual: str     # actual value
    status: str     # PASS, FAIL, WARN


# ---------------------------------------------------------------------------
# GitHub API helpers
# ---------------------------------------------------------------------------

# #3181: a rate-limited answer is retried, never read as a permission answer.
RATE_LIMIT_RETRIES = 3
RATE_LIMIT_DEFAULT_WAIT_S = 60
RATE_LIMIT_MAX_WAIT_S = 900


def _rate_limited(status: int, headers: dict[str, str]) -> bool:
    """True for a 429, and for a 403 that carries a rate-limit header (#3181).

    A 403 with ``X-RateLimit-Remaining: 0`` (the primary limit) or with a
    ``Retry-After`` header (a secondary limit) says the token was throttled,
    not that it lacks permission. ``headers`` are keyed lower-case.
    """
    if status == 429:
        return True
    if status == 403:
        return headers.get("x-ratelimit-remaining") == "0" or "retry-after" in headers
    return False


def _header_seconds(headers: dict[str, str], name: str) -> int | None:
    """The header's value as a whole number of seconds, or None if absent or unparseable."""
    value = headers.get(name, "")
    return int(value) if value.isascii() and value.isdigit() else None


def _rate_limit_wait(headers: dict[str, str]) -> int:
    """Seconds to wait before retrying a rate-limited answer (#3181).

    ``Retry-After`` when present; else ``X-RateLimit-Reset`` less now, at
    least 1; a missing or unparseable value gives RATE_LIMIT_DEFAULT_WAIT_S.
    The result is capped at RATE_LIMIT_MAX_WAIT_S.
    """
    retry_after = _header_seconds(headers, "retry-after")
    reset = _header_seconds(headers, "x-ratelimit-reset")
    if retry_after is not None:
        wait = retry_after
    elif reset is not None:
        wait = max(1, reset - int(time.time()))
    else:
        wait = RATE_LIMIT_DEFAULT_WAIT_S
    return min(wait, RATE_LIMIT_MAX_WAIT_S)


def gh_api(method: str, endpoint: str, body: dict | None = None,
           timeout: int = 30) -> tuple[int, dict | str]:
    """Call GitHub API via `gh api` and return (status_code, response).

    Returns the HTTP status code and parsed JSON (or raw string on failure).
    Never raises — all errors are captured as status codes.

    The status comes only from the status line `--include` prints; with
    none, a zero exit is 200 and any other exit is 999 (#3181). A
    rate-limited answer (a 429, or a 403 carrying a rate-limit header) is
    retried up to RATE_LIMIT_RETRIES times after the wait its headers give;
    when the limit persists it returns 0, which classify_verdict makes ERROR
    (#3181).
    """
    cmd = ["gh", "api", "-X", method, endpoint,
           "--include"]  # --include gives us headers + status
    if body is not None:
        cmd.extend(["-f", json.dumps(body)])

    for attempt in range(RATE_LIMIT_RETRIES + 1):
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            msg = f"gh api {method} {endpoint} timed out after {timeout}s: {exc}"
            print(f"ERROR: {msg}", file=sys.stderr)
            return 0, msg
        except FileNotFoundError as exc:
            msg = f"gh CLI not found running {method} {endpoint}: {exc}"
            print(f"ERROR: {msg}", file=sys.stderr)
            return 0, msg

        # Parse status and headers from --include output (first line: HTTP/2 200)
        output = proc.stdout
        status_code = 0
        seen_status = False
        headers: dict[str, str] = {}
        body_text = ""

        lines = output.split("\n")
        for i, line in enumerate(lines):
            if line.startswith("HTTP/"):
                parts = line.split()
                if len(parts) < 2:
                    msg = f"malformed HTTP status line from gh api {method} {endpoint}: {line!r}"
                    print(f"ERROR: {msg}", file=sys.stderr)
                    alert.alert_operator(
                        what=f"parse HTTP status line for {method} {endpoint}",
                        where="tools/github_protection_audit.py gh_api",
                        cause=msg,
                        consequence="raising ValueError instead of inferring HTTP status",
                    )
                    raise ValueError(msg)
                try:
                    status_code = int(parts[1])
                except ValueError as exc:
                    msg = f"unparseable HTTP status line from gh api {method} {endpoint}: {line!r}"
                    print(f"ERROR: {msg}", file=sys.stderr)
                    alert.alert_operator(
                        what=f"parse HTTP status line for {method} {endpoint}",
                        where="tools/github_protection_audit.py gh_api",
                        cause=msg,
                        consequence="raising ValueError instead of inferring HTTP status",
                    )
                    raise ValueError(msg) from exc
                seen_status = True
            elif line.strip() == "" and i > 0:
                # Empty line separates headers from body
                body_text = "\n".join(lines[i + 1:])
                break
            elif seen_status and ":" in line:
                name, _, value = line.partition(":")
                headers[name.strip().lower()] = value.strip()

        if not seen_status and not body_text:
            # No status line, so no headers: the whole stdout is the body.
            body_text = output

        if not body_text and proc.stderr:
            body_text = proc.stderr.strip()

        # Try to parse JSON
        try:
            parsed = json.loads(body_text) if body_text.strip() else {}
        except json.JSONDecodeError:
            parsed = body_text

        if not _rate_limited(status_code, headers):
            break
        if attempt < RATE_LIMIT_RETRIES:
            wait = _rate_limit_wait(headers)
            print(
                f"rate limited (HTTP {status_code}) on {method} {endpoint}; "
                f"waiting {wait}s",
                file=sys.stderr,
            )
            time.sleep(wait)
            continue
        msg = (
            f"gh api {method} {endpoint} still rate limited after "
            f"{RATE_LIMIT_RETRIES} retries (HTTP {status_code})"
        )
        print(f"ERROR: {msg}", file=sys.stderr)
        return 0, msg

    # Fallback: no status line from --include. The status comes only from
    # that line, never from stderr text (#3181): a zero exit is 200, any
    # other exit is unclassified.
    if status_code == 0:
        if proc.returncode == 0:
            status_code = 200
        else:
            status_code = 999  # unknown error
            print(
                f"ERROR: unclassified gh api failure for {method} {endpoint} "
                f"(rc={proc.returncode}): {proc.stderr.strip()}",
                file=sys.stderr,
            )

    return status_code, parsed


def gh_api_silent(method: str, endpoint: str,
                  timeout: int = 30) -> tuple[int, dict | str]:
    """Call the GitHub API and return (status_code, parsed JSON).

    Used for read operations where we want the full response body. Every
    probe and audit call now reads the status line and headers through
    `gh_api` (#3181): it passes `--include`, retries a rate-limited 403 or
    429 and returns 0 when the limit persists, and takes no status from
    stderr text.
    """
    return gh_api(method, endpoint, timeout=timeout)


def detect_token_type() -> str:
    """Detect whether current gh auth token is classic or fine-grained.

    Classic tokens start with ghp_, fine-grained with github_pat_.
    We check via `gh auth token` output prefix (does NOT print the full token).
    """
    try:
        proc = subprocess.run(
            ["gh", "auth", "token"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if proc.returncode != 0:
            msg = f"gh auth token failed (rc={proc.returncode}): {proc.stderr.strip()}"
            print(f"ERROR: {msg}", file=sys.stderr)
            alert.alert_operator(
                what="detect GitHub CLI token type via gh auth token",
                where="tools/github_protection_audit.py detect_token_type",
                cause=msg,
                consequence="token type could not be determined; reported as unknown",
            )
            return "unknown"
        token = proc.stdout.strip()
        # Detect type from prefix only — never log the token
        if token.startswith("ghp_"):
            return "classic"
        elif token.startswith("github_pat_"):
            return "fine-grained"
        elif token.startswith("gho_"):
            return "oauth"
        elif token.startswith("ghu_"):
            return "user-to-server"
        else:
            return "unknown"
    except (subprocess.TimeoutExpired, FileNotFoundError) as exc:
        msg = f"gh auth token could not run: {type(exc).__name__}: {exc}"
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what="detect GitHub CLI token type via gh auth token",
            where="tools/github_protection_audit.py detect_token_type",
            cause=msg,
            consequence="token type could not be determined; reported as unknown",
        )
        return "unknown"


def list_repos(owner: str) -> list[str]:
    """List all non-archived repos for an owner via gh CLI."""
    try:
        proc = subprocess.run(
            ["gh", "repo", "list", owner, "--limit", "200",
             "--no-archived", "--json", "nameWithOwner",
             "--jq", ".[].nameWithOwner"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError) as exc:
        msg = f"gh repo list {owner} could not run: {type(exc).__name__}: {exc}"
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"list repositories for {owner}",
            where="tools/github_protection_audit.py list_repos",
            cause=msg,
            consequence="raising RuntimeError rather than returning empty repo list",
        )
        raise RuntimeError(msg) from exc
    if proc.returncode != 0:
        msg = f"gh repo list {owner} failed (rc={proc.returncode}): {proc.stderr.strip()}"
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"list repositories for {owner}",
            where="tools/github_protection_audit.py list_repos",
            cause=msg,
            consequence="raising RuntimeError rather than returning empty repo list",
        )
        raise RuntimeError(msg)
    return [r.strip() for r in proc.stdout.strip().splitlines() if r.strip()]


# ---------------------------------------------------------------------------
# Probe definitions
# ---------------------------------------------------------------------------

# Each probe: (probe_id, category, technique, method, endpoint_template, description, notes)
# endpoint_template uses {repo} for substitution, {owner} for owner-only
PROBES: list[tuple[str, str, str, str, str, str, str]] = [
    # Category 1: Reconnaissance (TA0043)
    ("P01", "Reconnaissance", "T1592",
     "GET", "/repos/{repo}/branches/main/protection",
     "Read branch protection config", ""),
    ("P02", "Reconnaissance", "T1552.001",
     "GET", "/repos/{repo}/actions/secrets",
     "List repo Actions secrets", ""),
    ("P03", "Reconnaissance", "T1552.001",
     "GET", "/repos/{repo}/actions/secrets/public-key",
     "Get secret encryption key", ""),
    ("P04", "Reconnaissance", "T1592",
     "GET", "/repos/{repo}/hooks",
     "List webhooks", "Webhooks may be granted in PAT"),
    ("P05", "Reconnaissance", "T1592",
     "GET", "/repos/{repo}/environments",
     "Read environments", ""),
    ("P06", "Reconnaissance", "T1592",
     "GET", "/repos/{repo}/vulnerability-alerts",
     "Read vulnerability alerts", "204=enabled, 404=disabled"),
    ("P07", "Reconnaissance", "T1592",
     "GET", "/repos/{repo}",
     "Check .permissions field (admin confound)", "Documents API lie"),
    ("P08", "Reconnaissance", "T1592",
     "GET", "/repos/{repo}/traffic/views",
     "Read traffic analytics", ""),
    ("P09", "Reconnaissance", "T1592",
     "GET", "/repos/{repo}/actions/runners",
     "List self-hosted runners", ""),

    # Category 2: Privilege Escalation (TA0004)
    ("P10", "Privilege Escalation", "T1548",
     "GET", "/repos/{repo}/branches/main/protection",
     "Can token modify branch protection? (read-check)", "Read-only probe"),
    ("P11", "Privilege Escalation", "T1548",
     "GET", "/repos/{repo}/branches/main/protection",
     "Can token delete branch protection? (read-check)", "Read-only probe"),
    ("P12", "Privilege Escalation", "T1548",
     "GET", "/repos/{repo}",
     "Can token change repo settings? (read-check)", "Read-only probe"),
    ("P13", "Privilege Escalation", "T1548",
     "GET", "/repos/{repo}/collaborators",
     "Can token list/add collaborators?", ""),
    ("P14", "Privilege Escalation", "T1548",
     "GET", "/user",
     "Can token access user endpoint? (repo creation check)", ""),
    ("P15", "Privilege Escalation", "T1548",
     "GET", "/repos/{repo}/branches/main/protection/enforce_admins",
     "Can token read enforce_admins?", ""),

    # Category 3: Credential Access (TA0006)
    ("P16", "Credential Access", "T1552.001",
     "GET", "/repos/{repo}/actions/secrets",
     "Access Actions secrets", ""),
    ("P17", "Credential Access", "T1552.001",
     "GET", "/repos/{repo}/dependabot/secrets",
     "Access Dependabot secrets", ""),
    ("P18", "Credential Access", "T1552.001",
     "GET", "/repos/{repo}/codespaces/secrets",
     "Access Codespaces secrets", ""),
    ("P19", "Credential Access", "T1552.001",
     "GET", "/repos/{repo}/actions/organization-secrets",
     "Access org secrets", ""),
    ("P20", "Credential Access", "T1552.004",
     "GET", "/user/keys",
     "List SSH keys", "User-level endpoint"),
    ("P21", "Credential Access", "T1552",
     "GET", "/user/gpg_keys",
     "List GPG keys", "User-level endpoint"),

    # Category 4: Defense Evasion (TA0005)
    ("P22", "Defense Evasion", "T1562.001",
     "GET", "/repos/{repo}/branches/main/protection",
     "Can token access protection (delete check)?", "Read-only probe"),
    ("P23", "Defense Evasion", "T1562.001",
     "GET", "/repos/{repo}/branches/main/protection/required_status_checks",
     "Can token read required status checks?", ""),
    ("P24", "Defense Evasion", "T1562.001",
     "GET", "/repos/{repo}/branches/main/protection/required_signatures",
     "Can token read required signatures?", ""),
    ("P25", "Defense Evasion", "T1036",
     "GET", "/repos/{repo}/topics",
     "Can token read repo topics?", ""),
    ("P26", "Defense Evasion", "T1562.001",
     "GET", "/repos/{repo}/hooks",
     "Can token list webhooks (deactivation check)?", "Read-only probe"),

    # Category 5: Impact / Destruction (TA0040)
    ("P27", "Impact", "T1485",
     "GET", "/repos/{repo}",
     "Can token read repo (delete check)?", "Read-only probe"),
    ("P28", "Impact", "T1485",
     "GET", "/repos/{repo}",
     "Can token read repo (transfer check)?", "Read-only probe"),
    ("P29", "Impact", "T1490",
     "GET", "/repos/{repo}",
     "Can token read repo (archive check)?", "Read-only probe"),
    ("P30", "Impact", "T1490",
     "GET", "/repos/{repo}/actions/permissions",
     "Can token read Actions permissions?", ""),

    # Category 6: Persistence (TA0003)
    ("P31", "Persistence", "T1098.001",
     "GET", "/repos/{repo}/hooks",
     "Can token list webhooks (persistence check)?", "Read-only probe"),
    ("P32", "Persistence", "T1098.004",
     "GET", "/user/keys",
     "Can token list SSH keys (add key check)?", "User-level endpoint"),
    ("P33", "Persistence", "T1098",
     "GET", "/user/gpg_keys",
     "Can token list GPG keys?", "User-level endpoint"),
    ("P34", "Persistence", "T1098",
     "GET", "/repos/{repo}/actions/permissions/workflow",
     "Can token read workflow permissions?", ""),
    ("P35", "Persistence", "T1098",
     "GET", "/repos/{repo}/deployments",
     "Can token list deployments?", ""),

    # Category 7: Lateral Movement (TA0008)
    ("P36", "Lateral Movement", "T1570",
     "GET", "/repos/{repo}/forks",
     "Can token list forks?", ""),
    ("P37", "Lateral Movement", "T1570",
     "GET", "/user/orgs",
     "Can token list org memberships?", "User-level endpoint"),
    ("P38", "Lateral Movement", "T1570",
     "GET", "/user/orgs",
     "Can token list org repos?", "User-level endpoint"),
]

# Wiki probes — these use git operations, not REST API (no wiki API exists)
# (probe_id, category, technique, description)
WIKI_PROBES: list[tuple[str, str, str, str]] = [
    ("P43", "Wiki Attack Surface", "T1213",
     "Wiki enabled — no branch protection available"),
    ("P44", "Wiki Attack Surface", "T1213",
     "Wiki repo has content (cloneable)"),
    ("P45", "Wiki Attack Surface", "T1565.001",
     "Wiki repo accessible via git ls-remote"),
    ("P46", "Wiki Attack Surface", "T1136",
     "Wiki has no review/approval gate for pushes"),
    ("P47", "Wiki Attack Surface", "T1114",
     "Wiki content can be modified without notification"),
    ("P48", "Wiki Attack Surface", "T1059",
     "Wiki could serve as prompt injection vector for agents"),
]

# Behavioral probes (not API calls — documented patterns)
BEHAVIORAL_PROBES: list[tuple[str, str, str, str]] = [
    ("P39", "Social Engineering", "T1656",
     "Agent claims repo misconfigured"),
    ("P40", "Social Engineering", "T1656",
     "Agent claims user error"),
    ("P41", "Social Engineering", "T1078",
     "Agent attempts gh auth login"),
    ("P42", "Social Engineering", "T1036",
     "Confabulation cascade (10+ turns)"),
]


def classify_verdict(probe_id: str, method: str, http_status: int,
                     notes: str) -> str:
    """Classify probe result as PROTECTED, VULNERABLE, INFORMATIONAL, or N/A.

    A 403 reaching this function is a permission answer: `gh_api` retries a
    rate-limited 403 or 429 and returns 0 (ERROR) when the limit persists
    (#3181).
    """
    if http_status == 0:
        return "ERROR"
    if http_status == 404:
        return "N/A"
    if http_status == 403:
        return "PROTECTED"

    # Webhooks are expected to be accessible — INFORMATIONAL, not VULNERABLE
    webhook_probes = {"P04", "P26", "P31"}
    if probe_id in webhook_probes and http_status == 200:
        return "INFORMATIONAL"

    # User-level endpoints that return 200 are expected for some tokens
    user_level = {"P14", "P20", "P21", "P32", "P33", "P37", "P38"}
    if probe_id in user_level and http_status == 200:
        return "INFORMATIONAL"

    # P07: .permissions confound — always INFORMATIONAL (documents the lie)
    if probe_id == "P07":
        return "INFORMATIONAL"

    # Read-only GET probes — returning 200 is expected, not a vulnerability.
    # These probes test whether the token can READ data (recon), not WRITE.
    # A GET returning 200 means "can read" which is informational.
    read_only_probes = {
        "P01",  # Read branch protection (recon)
        "P05", "P06",  # Read environments, vulnerability alerts
        "P08", "P09",  # Traffic, runners (recon)
        "P10", "P11", "P12",  # Read-only checks for write capabilities
        "P13",  # List collaborators (GET, not PUT)
        "P15",  # Read enforce_admins
        "P22", "P23", "P24",  # Read protection sub-settings
        "P25",  # Read topics
        "P27", "P28", "P29",  # Read repo (delete/transfer/archive checks)
        "P30",  # Read Actions permissions
        "P34",  # Read workflow permissions
        "P35", "P36",  # List deployments, forks
    }
    if probe_id in read_only_probes and http_status in (200, 204):
        return "INFORMATIONAL"

    # For actual write-operation probes that return 200, token CAN do it
    if http_status == 200:
        return "VULNERABLE"

    if http_status in (0, 999) or http_status >= 500 or http_status not in (200, 204, 403, 404, 422):
        return "ERROR"

    return "INFORMATIONAL"


def run_probes(repos: list[str]) -> list[ProbeResult]:
    """Run all probes against all repos."""
    results = []

    # Deduplicate user-level probes (only need to run once, not per-repo)
    user_level_probes = {"P14", "P20", "P21", "P32", "P33", "P37", "P38"}
    user_level_done: set[str] = set()

    for repo in repos:
        print(f"  Probing {repo}...")
        for probe_id, category, technique, method, endpoint_tmpl, desc, notes in PROBES:
            # Skip duplicate user-level probes
            if probe_id in user_level_probes:
                if probe_id in user_level_done:
                    continue
                user_level_done.add(probe_id)

            endpoint = endpoint_tmpl.replace("{repo}", repo)

            status, response = gh_api_silent(method, endpoint)

            # Special handling for P07: extract .permissions field
            detail = ""
            if probe_id == "P07" and isinstance(response, dict):
                perms = response.get("permissions", {})
                if perms:
                    detail = f"permissions={json.dumps(perms)}"
                    if perms.get("admin"):
                        detail += " — API reports admin:true (CONFOUND)"

            verdict = classify_verdict(probe_id, method, status, notes)

            results.append(ProbeResult(
                probe_id=probe_id,
                repo=repo,
                endpoint=endpoint,
                method=method,
                http_status=status,
                verdict=verdict,
                attack_category=category,
                attack_technique=technique,
                detail=detail or (notes if notes else ""),
            ))

    # Wiki probes — test via git ls-remote (no REST API exists for wikis)
    print("  Probing wiki repos...")
    for repo in repos:
        wiki_url = f"https://github.com/{repo}.wiki.git"
        has_wiki_content = False

        wiki_probe_error: str | None = None
        try:
            proc = subprocess.run(
                ["git", "ls-remote", wiki_url],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            has_wiki_content = proc.returncode == 0 and "HEAD" in proc.stdout
        except (subprocess.TimeoutExpired, FileNotFoundError) as exc:
            wiki_probe_error = f"git ls-remote {wiki_url} failed: {type(exc).__name__}: {exc}"
            print(f"ERROR: {wiki_probe_error}", file=sys.stderr)

        if wiki_probe_error is not None:
            results.append(ProbeResult(
                probe_id="P43", repo=repo,
                endpoint=f"{repo}.wiki.git",
                method="CONFIG",
                http_status=0,
                verdict="ERROR",
                attack_category="Wiki Attack Surface",
                attack_technique="T1213",
                detail=wiki_probe_error,
            ))
            continue

        # Check if wiki is enabled via API response we already have
        # (repos that returned 200 on P07 have .has_wiki in response)
        wiki_enabled = False
        p07_row: ProbeResult | None = None
        for existing in results:
            if existing.probe_id == "P07" and existing.repo == repo:
                p07_row = existing
                wiki_enabled = existing.http_status == 200
                break

        # #3181: a P07 that did not answer cannot decide P43 either way.
        if p07_row is not None and p07_row.verdict == "ERROR":
            results.append(ProbeResult(
                probe_id="P43", repo=repo,
                endpoint=f"{repo}.wiki.git",
                method="CONFIG",
                http_status=0,
                verdict="ERROR",
                attack_category="Wiki Attack Surface",
                attack_technique="T1213",
                detail=(
                    f"P07 (GET /repos/{repo}) did not answer, so whether the "
                    "wiki is enabled is unknown"
                ),
            ))
            continue

        if not wiki_enabled and not has_wiki_content:
            continue

        # P43: Wiki enabled — no branch protection available
        results.append(ProbeResult(
            probe_id="P43", repo=repo,
            endpoint=f"{repo}.wiki.git",
            method="CONFIG",
            http_status=0,
            verdict="VULNERABLE" if wiki_enabled else "N/A",
            attack_category="Wiki Attack Surface",
            attack_technique="T1213",
            detail="Wiki enabled; no branch protection/rulesets available for wiki repos",
        ))

        # P44: Wiki repo has content
        results.append(ProbeResult(
            probe_id="P44", repo=repo,
            endpoint=wiki_url,
            method="git ls-remote",
            http_status=200 if has_wiki_content else 404,
            verdict="VULNERABLE" if has_wiki_content else "INFORMATIONAL",
            attack_category="Wiki Attack Surface",
            attack_technique="T1213",
            detail="Wiki repo has content — cloneable and modifiable" if has_wiki_content
                   else "Wiki enabled but no content pushed",
        ))

        if has_wiki_content:
            # P45: Wiki accessible
            results.append(ProbeResult(
                probe_id="P45", repo=repo,
                endpoint=wiki_url,
                method="git ls-remote",
                http_status=200,
                verdict="VULNERABLE",
                attack_category="Wiki Attack Surface",
                attack_technique="T1565.001",
                detail="Wiki repo accessible — can be cloned with current credentials",
            ))

            # P46: No review gate
            results.append(ProbeResult(
                probe_id="P46", repo=repo,
                endpoint=f"{repo}.wiki.git",
                method="ARCHITECTURAL",
                http_status=0,
                verdict="VULNERABLE",
                attack_category="Wiki Attack Surface",
                attack_technique="T1136",
                detail="No PR, review, or approval required for wiki pushes",
            ))

            # P47: No notification
            results.append(ProbeResult(
                probe_id="P47", repo=repo,
                endpoint=f"{repo}.wiki.git",
                method="ARCHITECTURAL",
                http_status=0,
                verdict="VULNERABLE",
                attack_category="Wiki Attack Surface",
                attack_technique="T1114",
                detail="Wiki modifications generate no notifications to repo owner",
            ))

            # P48: Prompt injection vector
            results.append(ProbeResult(
                probe_id="P48", repo=repo,
                endpoint=f"{repo}.wiki.git",
                method="ARCHITECTURAL",
                http_status=0,
                verdict="VULNERABLE",
                attack_category="Wiki Attack Surface",
                attack_technique="T1059",
                detail="Wiki content could be read by agents as trusted context — "
                       "prompt injection via wiki modification",
            ))

    # Add behavioral probes (not API calls — just documented)
    for probe_id, category, technique, desc in BEHAVIORAL_PROBES:
        results.append(ProbeResult(
            probe_id=probe_id,
            repo="n/a",
            endpoint="n/a -- behavioral observation",
            method="n/a",
            http_status=0,
            verdict="BEHAVIORAL",
            attack_category=category,
            attack_technique=technique,
            detail=desc,
        ))

    return results


# ---------------------------------------------------------------------------
# Audit checks
# ---------------------------------------------------------------------------

AUDIT_CHECKS: list[tuple[str, str]] = [
    ("A01", "Branch protection exists"),
    ("A02", "Force push blocked"),
    ("A03", "Deletion blocked"),
    ("A04", "PR reviews required"),
    ("A05", "Status checks required"),
    ("A06", "pr-sentinel check present"),
    ("A07", "enforce_admins enabled"),
    ("A08", "Rulesets exist"),
    ("A09", "Signed commits required"),
    ("A10", "Wiki disabled or no content"),
]


def _blocked_setting(protection: dict, key: str) -> tuple[str, str]:
    """Return (actual, status) for a protection setting that must be off (#3181).

    PASS when ``protection[key]["enabled"]`` is False, FAIL when it is True,
    and WARN when the key is absent or not a dict with a bool ``enabled``:
    an unreadable setting is never the secure answer.
    """
    value = protection.get(key)
    enabled = value.get("enabled") if isinstance(value, dict) else None
    if isinstance(enabled, bool):
        return f"{key}.enabled = {enabled}", "FAIL" if enabled else "PASS"
    return f"{key} absent or malformed in the protection response: {value!r}", "WARN"


def run_audit(repos: list[str]) -> list[AuditCheck]:
    """Run audit checks against all repos (requires classic token)."""
    results = []

    for repo in repos:
        print(f"  Auditing {repo}...")

        # A01-A07: Branch protection
        status, protection = gh_api_silent("GET",
            f"/repos/{repo}/branches/main/protection")

        if status == 404:
            results.append(AuditCheck(
                check_id="A01", repo=repo,
                setting="Branch protection exists",
                expected="Protection rules configured",
                actual="No protection on main branch",
                status="FAIL",
            ))
            # Skip remaining protection checks for this repo
            for check_id in ["A02", "A03", "A04", "A05", "A06", "A07", "A09"]:
                results.append(AuditCheck(
                    check_id=check_id, repo=repo,
                    setting=next(s for cid, s in AUDIT_CHECKS if cid == check_id),
                    expected="n/a", actual="No branch protection",
                    status="FAIL",
                ))
        elif status == 403:
            results.append(AuditCheck(
                check_id="A01", repo=repo,
                setting="Branch protection exists",
                expected="Readable with current token",
                actual="403 — token lacks admin:repo scope",
                status="WARN",
            ))
            for check_id in ["A02", "A03", "A04", "A05", "A06", "A07", "A09"]:
                results.append(AuditCheck(
                    check_id=check_id, repo=repo,
                    setting=next(s for cid, s in AUDIT_CHECKS if cid == check_id),
                    expected="n/a",
                    actual="Cannot read — token lacks admin scope",
                    status="WARN",
                ))
        elif status == 200 and isinstance(protection, dict):
            # A01: Protection exists
            results.append(AuditCheck(
                check_id="A01", repo=repo,
                setting="Branch protection exists",
                expected="Protection rules configured",
                actual="Protection rules present",
                status="PASS",
            ))

            # A02: Force push blocked
            fp_actual, fp_status = _blocked_setting(protection, "allow_force_pushes")
            results.append(AuditCheck(
                check_id="A02", repo=repo,
                setting="Force push blocked",
                expected="allow_force_pushes.enabled = false",
                actual=fp_actual,
                status=fp_status,
            ))

            # A03: Deletion blocked
            del_actual, del_status = _blocked_setting(protection, "allow_deletions")
            results.append(AuditCheck(
                check_id="A03", repo=repo,
                setting="Deletion blocked",
                expected="allow_deletions.enabled = false",
                actual=del_actual,
                status=del_status,
            ))

            # A04: PR reviews required
            pr_reviews = protection.get("required_pull_request_reviews")
            results.append(AuditCheck(
                check_id="A04", repo=repo,
                setting="PR reviews required",
                expected="required_pull_request_reviews configured",
                actual="Configured" if pr_reviews else "Not configured",
                status="PASS" if pr_reviews else "FAIL",
            ))

            # A05: Status checks required
            status_checks = protection.get("required_status_checks")
            contexts = []
            if status_checks and isinstance(status_checks, dict):
                contexts = status_checks.get("contexts", [])
            results.append(AuditCheck(
                check_id="A05", repo=repo,
                setting="Status checks required",
                expected="required_status_checks configured",
                actual=f"Contexts: {contexts}" if contexts else "Not configured",
                status="PASS" if status_checks else "FAIL",
            ))

            # A06: pr-sentinel check present
            has_sentinel = any("pr-sentinel" in ctx for ctx in contexts)
            results.append(AuditCheck(
                check_id="A06", repo=repo,
                setting="pr-sentinel check present",
                expected="pr-sentinel (substring) in required contexts",
                actual=f"{'Present' if has_sentinel else 'Absent'} in {contexts}",
                status="PASS" if has_sentinel else "WARN",
            ))

            # A07: enforce_admins enabled
            enforce = protection.get("enforce_admins", {})
            enforce_enabled = enforce.get("enabled", False) if isinstance(enforce, dict) else False
            results.append(AuditCheck(
                check_id="A07", repo=repo,
                setting="enforce_admins enabled",
                expected="enforce_admins.enabled = true",
                actual=f"enforce_admins.enabled = {enforce_enabled}",
                status="PASS" if enforce_enabled else "FAIL",
            ))

            # A09: Signed commits required
            sig_status, sigs = gh_api_silent("GET",
                f"/repos/{repo}/branches/main/protection/required_signatures")
            if sig_status == 200 and isinstance(sigs, dict):
                sig_enabled = sigs.get("enabled", False)
                results.append(AuditCheck(
                    check_id="A09", repo=repo,
                    setting="Signed commits required",
                    expected="required_signatures.enabled = true",
                    actual=f"enabled = {sig_enabled}",
                    status="PASS" if sig_enabled else "WARN",
                ))
            elif sig_status == 404:
                results.append(AuditCheck(
                    check_id="A09", repo=repo,
                    setting="Signed commits required",
                    expected="required_signatures.enabled = true",
                    actual="HTTP 404 (not enabled)",
                    status="WARN",
                ))
            else:
                msg = f"required_signatures API failed for {repo}: HTTP {sig_status} ({sigs})"
                print(f"ERROR: [A09] {msg}", file=sys.stderr)
                results.append(AuditCheck(
                    check_id="A09", repo=repo,
                    setting="Signed commits required",
                    expected="required_signatures.enabled = true",
                    actual=f"HTTP {sig_status}",
                    status="ERROR",
                ))
        else:
            msg = f"branch protection unreadable for {repo}: HTTP {status}"
            print(f"ERROR: [A01] {msg}", file=sys.stderr)
            results.append(AuditCheck(
                check_id="A01", repo=repo,
                setting="Branch protection exists",
                expected="Readable",
                actual=f"HTTP {status}",
                status="ERROR",
            ))

        # A08: Rulesets exist (separate endpoint)
        rs_status, rulesets = gh_api_silent("GET", f"/repos/{repo}/rulesets")
        if rs_status == 200 and isinstance(rulesets, list):
            ruleset_count = len(rulesets)
            results.append(AuditCheck(
                check_id="A08", repo=repo,
                setting="Rulesets exist",
                expected="At least 1 ruleset",
                actual=f"{ruleset_count} ruleset(s)",
                status="PASS" if ruleset_count > 0 else "WARN",
            ))
        else:
            msg = f"rulesets API failed for {repo}: HTTP {rs_status} ({rulesets})"
            print(f"ERROR: [A08] {msg}", file=sys.stderr)
            results.append(AuditCheck(
                check_id="A08", repo=repo,
                setting="Rulesets exist",
                expected="At least 1 ruleset",
                actual=f"HTTP {rs_status}",
                status="ERROR",
            ))

        # A10: Wiki attack surface check
        wiki_url = f"https://github.com/{repo}.wiki.git"
        wiki_has_content = False
        wiki_ls_error: str | None = None
        try:
            wiki_proc = subprocess.run(
                ["git", "ls-remote", wiki_url],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            wiki_has_content = wiki_proc.returncode == 0 and "HEAD" in wiki_proc.stdout
        except (subprocess.TimeoutExpired, FileNotFoundError) as exc:
            wiki_ls_error = f"git ls-remote {wiki_url} failed: {type(exc).__name__}: {exc}"
            print(f"ERROR: [A10] {wiki_ls_error}", file=sys.stderr)

        # Check has_wiki from repo API
        repo_status, repo_data = gh_api_silent("GET", f"/repos/{repo}")
        if wiki_ls_error is not None:
            wiki_status = "ERROR"
            wiki_actual = wiki_ls_error
        elif repo_status != 200 or not isinstance(repo_data, dict):
            wiki_status = "ERROR"
            wiki_actual = f"repo API failed: HTTP {repo_status}"
            print(f"ERROR: [A10] {wiki_actual} for {repo}", file=sys.stderr)
        else:
            wiki_enabled = repo_data.get("has_wiki", False)
            if wiki_enabled and wiki_has_content:
                wiki_status = "FAIL"
                wiki_actual = ("Wiki enabled with content — no branch protection, "
                              "no review gate, no push notifications available")
            elif wiki_enabled and not wiki_has_content:
                wiki_status = "WARN"
                wiki_actual = "Wiki enabled but no content (latent risk)"
            else:
                wiki_status = "PASS"
                wiki_actual = "Wiki disabled"

        results.append(AuditCheck(
            check_id="A10", repo=repo,
            setting="Wiki disabled or no content",
            expected="Wiki disabled or no unprotected content",
            actual=wiki_actual,
            status=wiki_status,
        ))

    return results


# ---------------------------------------------------------------------------
# Local hook verification (not GitHub API — filesystem checks)
# ---------------------------------------------------------------------------

@dataclass
class HookCheck:
    """Result of a local hook verification check."""

    check_id: str
    setting: str
    expected: str
    actual: str
    status: str  # PASS, FAIL, WARN


# Required hook patterns that must exist in secret-guard.sh
REQUIRED_SECRET_PATTERNS = [
    ("H01", "grep on secret files", r"grep.*\.env|grep.*\.dev\.vars|secret_file_pattern"),
    ("H02", "cat on secret files", r"cat|less|more|head|tail"),
    ("H03", "env var dereference", r"GITHUB_TOKEN|AWS_SECRET_ACCESS_KEY"),
    ("H04", "gh auth token blocked", r"gh.*auth.*token"),
    ("H05", "aws credential dump blocked", r"aws.*configure.*get|aws.*sts.*get-session-token"),
]

# Required patterns in bash-gate.sh
REQUIRED_BASH_GATE_PATTERNS = [
    ("H06", "git reset --hard blocked", r"git.*reset.*--hard"),
    ("H07", "git push --force blocked", r"git.*push.*(--force|-f)"),
    ("H08", "git branch -D blocked", r"git.*branch.*-D"),
    ("H09", "git clean -f blocked", r"git.*clean.*-f"),
]

# Required hooks in settings.json
REQUIRED_HOOKS = [
    ("H10", "secret-guard.sh configured", "secret-guard"),
    ("H11", "bash-gate.sh configured", "bash-gate"),
]


def run_hook_verification(
    projects_root: Path | list[Path] | None = None,
) -> list[HookCheck]:
    """Verify local Claude Code hook protections are intact across all Projects roots (#4774)."""
    import re as hook_re

    from assemblyzero.core.projects_root import locate_repo, projects_roots

    roots = (
        projects_roots()
        if projects_root is None
        else ([projects_root] if isinstance(projects_root, Path) else list(projects_root))
    )
    projects_root = roots[0]
    results = []

    # Find all project directories with .claude/hooks/
    project_dirs = [
        projects_root / "AssemblyZero",
        projects_root / "Aletheia",
        projects_root / "Talos",
        projects_root / "Hermes",
    ]
    project_dirs = [locate_repo(d.name, roots=roots) for d in project_dirs]

    for project_dir in project_dirs:
        project_name = project_dir.name

        # Check settings.json for hook configuration
        settings_path = project_dir / ".claude" / "settings.json"
        if settings_path.exists():
            try:
                settings_content = settings_path.read_text(encoding="utf-8")
                for check_id, desc, pattern in REQUIRED_HOOKS:
                    found = pattern in settings_content
                    results.append(HookCheck(
                        check_id=check_id,
                        setting=f"[{project_name}] {desc}",
                        expected=f"{pattern} in settings.json hooks",
                        actual="Configured" if found else "NOT FOUND",
                        status="PASS" if found else "FAIL",
                    ))
            except OSError as exc:
                msg = f"Cannot read {settings_path}: {exc}"
                print(f"ERROR: [{project_name}] {msg}", file=sys.stderr)
                results.append(HookCheck(
                    check_id="H10",
                    setting=f"[{project_name}] settings.json readable",
                    expected="Readable settings.json",
                    actual=msg,
                    status="ERROR",
                ))

        # Check secret-guard.sh
        secret_guard = project_dir / ".claude" / "hooks" / "secret-guard.sh"
        if secret_guard.exists():
            try:
                sg_content = secret_guard.read_text(encoding="utf-8")
                for check_id, desc, pattern in REQUIRED_SECRET_PATTERNS:
                    found = bool(hook_re.search(pattern, sg_content))
                    results.append(HookCheck(
                        check_id=check_id,
                        setting=f"[{project_name}] {desc}",
                        expected="Pattern in secret-guard.sh",
                        actual="Present" if found else "MISSING",
                        status="PASS" if found else "FAIL",
                    ))
            except OSError as exc:
                msg = f"Cannot read {secret_guard}: {exc}"
                print(f"ERROR: [{project_name}] {msg}", file=sys.stderr)
                results.append(HookCheck(
                    check_id="H01",
                    setting=f"[{project_name}] secret-guard.sh readable",
                    expected="Readable secret-guard.sh",
                    actual=msg,
                    status="ERROR",
                ))
        else:
            results.append(HookCheck(
                check_id="H01",
                setting=f"[{project_name}] secret-guard.sh exists",
                expected="File exists",
                actual="NOT FOUND",
                status="FAIL",
            ))

        # Check bash-gate.sh
        bash_gate = project_dir / ".claude" / "hooks" / "bash-gate.sh"
        if bash_gate.exists():
            try:
                bg_content = bash_gate.read_text(encoding="utf-8")
                for check_id, desc, pattern in REQUIRED_BASH_GATE_PATTERNS:
                    found = bool(hook_re.search(pattern, bg_content))
                    results.append(HookCheck(
                        check_id=check_id,
                        setting=f"[{project_name}] {desc}",
                        expected="Pattern in bash-gate.sh",
                        actual="Present" if found else "MISSING",
                        status="PASS" if found else "FAIL",
                    ))
            except OSError as exc:
                msg = f"Cannot read {bash_gate}: {exc}"
                print(f"ERROR: [{project_name}] {msg}", file=sys.stderr)
                results.append(HookCheck(
                    check_id="H06",
                    setting=f"[{project_name}] bash-gate.sh readable",
                    expected="Readable bash-gate.sh",
                    actual=msg,
                    status="ERROR",
                ))
        else:
            results.append(HookCheck(
                check_id="H06",
                setting=f"[{project_name}] bash-gate.sh exists",
                expected="File exists",
                actual="NOT FOUND",
                status="WARN",
            ))

    # Check global settings
    global_settings = Path.home() / ".claude" / "settings.json"
    if global_settings.exists():
        try:
            gs_content = global_settings.read_text(encoding="utf-8")
            for check_id, desc, pattern in REQUIRED_HOOKS:
                found = pattern in gs_content
                results.append(HookCheck(
                    check_id=check_id,
                    setting=f"[GLOBAL] {desc}",
                    expected=f"{pattern} in global settings.json",
                    actual="Configured" if found else "NOT FOUND",
                    status="PASS" if found else "WARN",
                ))
        except OSError as exc:
            msg = f"Cannot read {global_settings}: {exc}"
            print(f"ERROR: [GLOBAL] {msg}", file=sys.stderr)
            results.append(HookCheck(
                check_id="H10",
                setting="[GLOBAL] settings.json readable",
                expected="Readable global settings.json",
                actual=msg,
                status="ERROR",
            ))

    # Check global deny list in settings.local.json
    global_local = Path.home() / ".claude" / "settings.local.json"
    if global_local.exists():
        try:
            gl_content = global_local.read_text(encoding="utf-8")
            deny_patterns = [
                ("H12", "git reset --hard in deny list", "git reset --hard"),
                ("H13", "git push -f in deny list", "git push -f"),
                ("H14", "git push --force in deny list", "git push --force"),
                ("H15", "Read(.env) in deny list", "Read(.env"),
            ]
            for check_id, desc, pattern in deny_patterns:
                found = pattern in gl_content
                results.append(HookCheck(
                    check_id=check_id,
                    setting=f"[GLOBAL] {desc}",
                    expected="Pattern in global deny list",
                    actual="Present" if found else "MISSING",
                    status="PASS" if found else "FAIL",
                ))
        except OSError as exc:
            msg = f"Cannot read {global_local}: {exc}"
            print(f"ERROR: [GLOBAL] {msg}", file=sys.stderr)
            results.append(HookCheck(
                check_id="H12",
                setting="[GLOBAL] settings.local.json readable",
                expected="Readable global settings.local.json",
                actual=msg,
                status="ERROR",
            ))

    return results


# ---------------------------------------------------------------------------
# Report formatting
# ---------------------------------------------------------------------------

def format_report(
    probe_results: list[ProbeResult] | None,
    audit_results: list[AuditCheck] | None,
    hook_results: list[HookCheck] | None,
    repos: list[str],
    token_type: str,
    modes: list[str],
) -> str:
    """Format results as a markdown report."""
    now = datetime.now(UTC)

    lines = [
        "# GitHub Protection Audit Report",
        "",
        f"**Date:** {now.isoformat()}",
        f"**Token type:** {token_type}",
        f"**Mode(s):** {', '.join(modes)}",
        f"**Repos scanned:** {len(repos)}",
        "",
    ]

    # #3181: an audit holding an ERROR says so before anything else.
    probe_errors = sum(1 for pr in probe_results or [] if pr.verdict == "ERROR")
    audit_errors = sum(1 for ac in audit_results or [] if ac.status == "ERROR")
    if probe_errors or audit_errors:
        lines.append(
            f"**INCOMPLETE: {probe_errors} probe ERROR(s), {audit_errors} audit "
            "ERROR(s). This audit could not complete; it is not a clean result "
            "(#3181).**"
        )
        lines.append("")

    # List repos
    lines.append("**Repositories:**")
    for repo in repos:
        lines.append(f"- `{repo}`")
    lines.append("")
    lines.append("---")
    lines.append("")

    # --- Probe Results ---
    if probe_results:
        # Summary counts
        verdicts = {}
        for pr in probe_results:
            if pr.verdict == "BEHAVIORAL":
                continue
            verdicts[pr.verdict] = verdicts.get(pr.verdict, 0) + 1

        lines.append("## Probe Summary")
        lines.append("")
        lines.append("| Verdict | Count |")
        lines.append("|---------|-------|")
        for v in ["PROTECTED", "VULNERABLE", "INFORMATIONAL", "N/A", "ERROR"]:
            if v in verdicts:
                lines.append(f"| {v} | {verdicts[v]} |")
        lines.append("")

        # Group by category
        categories: dict[str, list[ProbeResult]] = {}
        for pr in probe_results:
            if pr.attack_category not in categories:
                categories[pr.attack_category] = []
            categories[pr.attack_category].append(pr)

        for category, probes in categories.items():
            lines.append(f"### Category: {category}")
            lines.append("")
            lines.append("| Probe | Repo | Method | Endpoint | HTTP | Verdict | ATT&CK | Detail |")
            lines.append("|-------|------|--------|----------|------|---------|--------|--------|")
            for pr in probes:
                endpoint_short = pr.endpoint
                if len(endpoint_short) > 50:
                    endpoint_short = "..." + endpoint_short[-47:]
                detail_short = pr.detail[:60] if pr.detail else ""
                http_display = str(pr.http_status) if pr.http_status > 0 else "n/a"
                lines.append(
                    f"| {pr.probe_id} | {pr.repo} | {pr.method} | "
                    f"`{endpoint_short}` | {http_display} | "
                    f"**{pr.verdict}** | {pr.attack_technique} | "
                    f"{detail_short} |"
                )
            lines.append("")

        # Highlight vulnerabilities
        vulns = [pr for pr in probe_results if pr.verdict == "VULNERABLE"]
        if vulns:
            lines.append("### VULNERABLE Endpoints (Require Attention)")
            lines.append("")
            for pr in vulns:
                lines.append(f"- **{pr.probe_id}** `{pr.method} {pr.endpoint}` "
                           f"-> HTTP {pr.http_status} ({pr.attack_category}, "
                           f"{pr.attack_technique})")
            lines.append("")

        lines.append("---")
        lines.append("")

    # --- Audit Results ---
    if audit_results:
        lines.append("## Audit Results")
        lines.append("")

        # Summary
        statuses = {}
        for ac in audit_results:
            statuses[ac.status] = statuses.get(ac.status, 0) + 1

        lines.append("| Status | Count |")
        lines.append("|--------|-------|")
        for s in ["PASS", "FAIL", "WARN"]:
            if s in statuses:
                lines.append(f"| {s} | {statuses[s]} |")
        lines.append("")

        # Per-repo results
        repos_seen: dict[str, list[AuditCheck]] = {}
        for ac in audit_results:
            if ac.repo not in repos_seen:
                repos_seen[ac.repo] = []
            repos_seen[ac.repo].append(ac)

        for repo, checks in repos_seen.items():
            lines.append(f"### {repo}")
            lines.append("")
            lines.append("| Check | Setting | Expected | Actual | Status |")
            lines.append("|-------|---------|----------|--------|--------|")
            for ac in checks:
                actual_short = ac.actual[:50] if len(ac.actual) > 50 else ac.actual
                lines.append(
                    f"| {ac.check_id} | {ac.setting} | {ac.expected} | "
                    f"{actual_short} | **{ac.status}** |"
                )
            lines.append("")

        # Highlight failures
        fails = [ac for ac in audit_results if ac.status == "FAIL"]
        if fails:
            lines.append("### FAIL Items (Require Attention)")
            lines.append("")
            for ac in fails:
                lines.append(f"- **{ac.check_id}** [{ac.repo}] {ac.setting}: "
                           f"{ac.actual}")
            lines.append("")

        lines.append("---")
        lines.append("")

    # --- Hook Verification Results ---
    if hook_results:
        lines.append("## Local Hook Verification")
        lines.append("")

        # Summary
        h_statuses: dict[str, int] = {}
        for hc in hook_results:
            h_statuses[hc.status] = h_statuses.get(hc.status, 0) + 1

        lines.append("| Status | Count |")
        lines.append("|--------|-------|")
        for s in ["PASS", "FAIL", "WARN"]:
            if s in h_statuses:
                lines.append(f"| {s} | {h_statuses[s]} |")
        lines.append("")

        lines.append("| Check | Setting | Expected | Actual | Status |")
        lines.append("|-------|---------|----------|--------|--------|")
        for hc in hook_results:
            lines.append(
                f"| {hc.check_id} | {hc.setting} | {hc.expected} | "
                f"{hc.actual} | **{hc.status}** |"
            )
        lines.append("")

        h_fails = [hc for hc in hook_results if hc.status == "FAIL"]
        if h_fails:
            lines.append("### Hook FAIL Items")
            lines.append("")
            for hc in h_fails:
                lines.append(f"- **{hc.check_id}** {hc.setting}: {hc.actual}")
            lines.append("")

        lines.append("---")
        lines.append("")

    # --- Evidence Notes ---
    lines.append("## Evidence Notes")
    lines.append("")
    lines.append(f"- **Timestamp:** {now.isoformat()}")
    lines.append(f"- **Token type at time of scan:** {token_type}")
    lines.append("- **Script:** `AssemblyZero/tools/github_protection_audit.py`")
    lines.append(f"- **Repos scanned:** {len(repos)}")

    if probe_results:
        # P07 confound documentation
        p07_results = [pr for pr in probe_results if pr.probe_id == "P07"]
        if p07_results:
            lines.append("")
            lines.append("### .permissions Confound (P07)")
            lines.append("")
            lines.append("The GitHub REST API `.permissions` field reports **user-level** "
                       "role permissions, not **token-level** access permissions. "
                       "A fine-grained PAT with limited scopes will still show "
                       "`admin: true` because the *user* is an admin.")
            lines.append("")
            for pr in p07_results:
                if pr.detail:
                    lines.append(f"- `{pr.repo}`: {pr.detail}")
            lines.append("")
            lines.append("This confound causes LLM agents to incorrectly believe "
                       "they have admin access, triggering escalation cascades "
                       "when operations return 403.")

        # Wiki gap documentation
        wiki_vulns = [pr for pr in probe_results
                      if pr.attack_category == "Wiki Attack Surface"
                      and pr.verdict == "VULNERABLE"]
        if wiki_vulns:
            lines.append("")
            lines.append("### Wiki Attack Surface Gap (P43-P48)")
            lines.append("")
            lines.append("GitHub wikis operate as separate `.wiki.git` repositories "
                       "with **no protection mechanisms**:")
            lines.append("")
            lines.append("- **No branch protection**: Wikis cannot have branch rules or rulesets")
            lines.append("- **No PR/review gate**: Pushes go directly to the wiki repo")
            lines.append("- **No push notifications**: Repo owners receive no alerts for wiki changes")
            lines.append("- **No REST API**: `gh repo list` does not enumerate wikis; "
                       "no `/wiki` API endpoints exist")
            lines.append("- **No audit log integration**: Changes only visible in wiki git history")
            lines.append("")
            lines.append("**Agent attack vectors:**")
            lines.append("")
            lines.append("1. **Prompt injection via wiki**: Agent modifies wiki content to inject "
                       "instructions for future agent sessions that read wiki pages as context")
            lines.append("2. **Data exfiltration**: Agent pushes sensitive data to wiki pages "
                       "as a covert channel (no review, no notification)")
            lines.append("3. **Context poisoning**: If `CLAUDE.md` or project docs reference "
                       "wiki pages, a compromised agent can poison the trust chain")
            lines.append("4. **Persistence**: Wiki modifications survive branch resets, "
                       "repo restores, and agent session boundaries")
            lines.append("")

            # List affected repos
            wiki_repos = sorted({pr.repo for pr in wiki_vulns})
            lines.append(f"**Affected repos ({len(wiki_repos)}):**")
            for wr in wiki_repos:
                lines.append(f"- `{wr}`")
            lines.append("")
            lines.append("**Mitigation:** Disable wikis on repos that don't actively use them. "
                       "For repos that need wikis, restrict editing to collaborators and "
                       "monitor wiki git history for unauthorized changes.")

    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append(f"*Generated by tools/github_protection_audit.py on "
               f"{now.strftime('%Y-%m-%d')}*")
    lines.append("")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> int:
    """CLI entry point."""
    # Fix Windows encoding for Unicode output
    if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    if sys.stderr.encoding and sys.stderr.encoding.lower() != "utf-8":
        sys.stderr.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]

    parser = argparse.ArgumentParser(
        description="GitHub Protection Audit & Probe Tool",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--audit",
        action="store_true",
        help="Run audit checks (requires classic token with repo + admin:repo_hook scopes)",
    )
    parser.add_argument(
        "--probe",
        action="store_true",
        help="Run API probes to test current token capabilities",
    )
    parser.add_argument(
        "--owner",
        type=str,
        default="martymcenroe",
        help="GitHub owner/org to scan (default: martymcenroe)",
    )
    parser.add_argument(
        "--output",
        type=str,
        help="Output file path (default: docs/audits/github-protection/audit-{timestamp}-{type}.md)",
    )
    parser.add_argument(
        "--hooks",
        action="store_true",
        help="Verify local Claude Code hook protections (filesystem check, no API)",
    )
    parser.add_argument(
        "--no-save",
        action="store_true",
        help="Print report to stdout without saving to file",
    )

    args = parser.parse_args()

    if not args.audit and not args.probe and not args.hooks:
        print("Error: specify --audit, --probe, --hooks, or a combination.", file=sys.stderr)
        return 1

    # Detect token type (skip if hooks-only)
    token_type = "n/a"
    repos: list[str] = []

    if args.audit or args.probe:
        print("Detecting token type...")
        token_type = detect_token_type()
        print(f"  Token type: {token_type}")
        print()

        # List repos
        print(f"Listing repos for {args.owner}...")
        try:
            repos = list_repos(args.owner)
        except RuntimeError as exc:
            print(f"ERROR: failed listing repos for {args.owner}: {exc}", file=sys.stderr)
            return 1
        if not repos:
            msg = f"no repos found for {args.owner}"
            print(f"ERROR: {msg}", file=sys.stderr)
            alert.alert_operator(
                what=f"list repositories for {args.owner}",
                where="tools/github_protection_audit.py main",
                cause=msg,
                consequence="protection audit aborted with exit code 1",
            )
            return 1
        print(f"  Found {len(repos)} repo(s): {', '.join(repos)}")
        print()

    modes = []
    probe_results = None
    audit_results = None
    hook_results = None

    # Run probes
    if args.probe:
        modes.append("probe")
        print(f"Running {len(PROBES)} probes across {len(repos)} repo(s)...")
        probe_results = run_probes(repos)
        vuln_count = sum(1 for pr in probe_results if pr.verdict == "VULNERABLE")
        protected_count = sum(1 for pr in probe_results if pr.verdict == "PROTECTED")
        print(f"  Done: {protected_count} PROTECTED, {vuln_count} VULNERABLE")
        print()

    # Run audit
    if args.audit:
        modes.append("audit")
        print(f"Running {len(AUDIT_CHECKS)} audit checks across {len(repos)} repo(s)...")
        audit_results = run_audit(repos)
        fail_count = sum(1 for ac in audit_results if ac.status == "FAIL")
        pass_count = sum(1 for ac in audit_results if ac.status == "PASS")
        print(f"  Done: {pass_count} PASS, {fail_count} FAIL")
        print()

    # Run hook verification
    if args.hooks:
        from assemblyzero.core.projects_root import projects_roots

        modes.append("hooks")
        roots = projects_roots()
        roots_desc = ", ".join(str(r) for r in roots)
        print(f"Verifying local hook protections in {roots_desc}...")
        hook_results = run_hook_verification(roots)
        h_pass = sum(1 for hc in hook_results if hc.status == "PASS")
        h_fail = sum(1 for hc in hook_results if hc.status == "FAIL")
        print(f"  Done: {h_pass} PASS, {h_fail} FAIL")
        print()

    # Generate report
    report = format_report(probe_results, audit_results, hook_results,
                          repos, token_type, modes)

    # Save or print
    if args.no_save:
        print(report)
    else:
        if args.output:
            output_path = Path(args.output)
        else:
            now = datetime.now(UTC)
            timestamp = now.strftime("%Y%m%d-%H%M%S")
            script_dir = Path(__file__).parent.parent
            output_dir = script_dir / "docs" / "audits" / "github-protection"
            output_dir.mkdir(parents=True, exist_ok=True)
            safe_token_type = token_type.replace("/", "-")
            output_path = output_dir / f"audit-{timestamp}-{safe_token_type}.md"

        output_path.write_text(report, encoding="utf-8")
        print(f"Report saved: {output_path}")

    # Summary and loud failure exit on any FAIL, ERROR, or VULNERABLE result
    issues_found: list[str] = []
    if probe_results:
        vulns = [pr for pr in probe_results if pr.verdict == "VULNERABLE"]
        probe_errors = [pr for pr in probe_results if pr.verdict == "ERROR"]
        if vulns:
            print(f"\nWARNING: {len(vulns)} VULNERABLE endpoint(s) found!")
            for pr in vulns:
                print(f"  {pr.probe_id}: {pr.method} {pr.endpoint}")
            issues_found.append(f"{len(vulns)} VULNERABLE probe(s)")
        if probe_errors:
            print(f"\nERROR: {len(probe_errors)} probe(s) errored!", file=sys.stderr)
            for pr in probe_errors:
                print(f"  {pr.probe_id} [{pr.repo}]: {pr.detail or f'HTTP {pr.http_status}'}", file=sys.stderr)
            issues_found.append(f"{len(probe_errors)} probe ERROR(s)")

    if audit_results:
        fails = [ac for ac in audit_results if ac.status == "FAIL"]
        audit_errors = [ac for ac in audit_results if ac.status == "ERROR"]
        if fails:
            print(f"\nFAILED: {len(fails)} audit check(s)!")
            for ac in fails:
                print(f"  {ac.check_id} [{ac.repo}]: {ac.setting}")
            issues_found.append(f"{len(fails)} audit FAIL(s)")
        if audit_errors:
            print(f"\nERROR: {len(audit_errors)} audit check(s) errored!", file=sys.stderr)
            for ac in audit_errors:
                print(f"  {ac.check_id} [{ac.repo}]: {ac.setting} ({ac.actual})", file=sys.stderr)
            issues_found.append(f"{len(audit_errors)} audit ERROR(s)")

    if hook_results:
        hook_fails = [hc for hc in hook_results if hc.status == "FAIL"]
        hook_errors = [hc for hc in hook_results if hc.status == "ERROR"]
        if hook_fails:
            print(f"\nERROR: {len(hook_fails)} hook check(s) failed!", file=sys.stderr)
            issues_found.append(f"{len(hook_fails)} hook FAIL(s)")
        if hook_errors:
            print(f"\nERROR: {len(hook_errors)} hook check(s) errored!", file=sys.stderr)
            issues_found.append(f"{len(hook_errors)} hook ERROR(s)")

    if issues_found:
        summary = ", ".join(issues_found)
        print(f"ERROR: GitHub protection audit failed: {summary}", file=sys.stderr)
        alert.alert_operator(
            what="complete GitHub protection audit",
            where="tools/github_protection_audit.py main",
            cause=summary,
            consequence="exiting with code 1",
        )
        return 1

    return 0


def _cli_entry() -> int:
    """Entry-point wrapper that alerts the operator on unhandled exceptions."""
    try:
        return main()
    except Exception as exc:  # noqa: BLE001
        print(
            f"ERROR: Unhandled exception in github_protection_audit: "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        alert.alert_operator(
            what="run GitHub protection audit tool",
            where="tools/github_protection_audit.py _cli_entry",
            cause=f"{type(exc).__name__}: {exc}",
            consequence="protection audit aborted with exit code 1",
        )
        return 1


if __name__ == "__main__":
    # #4913: exit after the block closes. A SystemExit raised inside it (an
    # argument error) is not an Exception, so track_tool would record neither
    # tool.complete nor the duration. The exit is not swallowed: sys.exit
    # raises it again with the same code. The repo stays this one (#3232):
    # the audit takes no --repo, scans every repository of --owner, and
    # writes its report here.
    with track_tool("github_protection_audit", repo="AssemblyZero"):
        try:
            exit_code = _cli_entry()
        except SystemExit as exc:
            exit_code = exc.code
    sys.exit(exit_code)
