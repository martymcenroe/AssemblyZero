#!/usr/bin/env python3
"""PR Governance System Test Suite.

Two modes:
  --mode local    Create real test PRs to verify happy/failure paths.
                  Works with fine-grained PAT. Targets a single repo.
  --mode audit    Fleet-wide branch protection comparison against canonical config.
                  Uses the in-process classic-PAT pattern (ADR-0216) — decrypts
                  the classic PAT in-process via gpg pinentry. Read-only; no
                  --apply gate needed.

OPERATOR-RUN ONLY for audit mode (ADR-0216 §6.1): run this yourself in your own
Git Bash terminal. NEVER let an agent invoke --mode audit via its Bash tool —
the spawned Python process would be the agent's child and its heap is
theoretically readable while the PAT is in scope.

Usage:
    # Local tests on a specific repo
    poetry run python tools/test_governance_system.py --mode local --repo martymcenroe/Sextant

    # Local tests on AssemblyZero (default)
    poetry run python tools/test_governance_system.py --mode local

    # Fleet-wide audit (decrypts classic PAT via gpg pinentry — run yourself)
    poetry run python tools/test_governance_system.py --mode audit

    # Dry run (show what would happen, don't create PRs)
    poetry run python tools/test_governance_system.py --mode local --dry-run

Issue: #887 | Related: #886
Standard: 0016-pr-sentinel-system-architecture.md
"""

from __future__ import annotations

import argparse
import base64
import json
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import requests

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from _branch_protection import (
    REQUIRED_CHECK_CONTEXT_FRAGMENT,
    REQUIRED_STATUS_CHECKS_STRICT,
)
from _pat_session import classic_pat_session

from assemblyzero.core import alert

GITHUB_USER = "martymcenroe"
DEFAULT_REPO = f"{GITHUB_USER}/AssemblyZero"
SENTINEL_HEALTH_URL = "https://pr-sentinel.mcwizard1.workers.dev/health"
GH_API = "https://api.github.com"
HTTP_TIMEOUT_S = 30

# Canonical branch protection settings (from standard 0016)
CANONICAL = {
    "required_approving_review_count": 1,
    "enforce_admins": True,
    "allow_force_pushes": False,
    "allow_deletions": False,
    # The value the branch-protection writers send (#3222, #4939).
    "strict": REQUIRED_STATUS_CHECKS_STRICT,
    # Context: either "pr-sentinel / issue-reference" (fleet) or
    # "issue-reference" with app_id filter (AZ/Sextant). Both valid.
    "context_must_contain": REQUIRED_CHECK_CONTEXT_FRAGMENT,
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _gh_headers(pat: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {pat}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


@dataclass
class TestResult:
    test_id: str
    name: str
    expected: str
    actual: str
    passed: bool
    detail: str = ""
    duration_s: float = 0.0


def run_gh(*args: str, timeout: int = 30, stdin: str | None = None) -> tuple[int, str]:
    """Run a gh CLI command and return (returncode, output)."""
    cmd = ["gh", *args]
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout,
            input=stdin, check=False,
        )
        output = (result.stdout or "") + (result.stderr or "")
        return result.returncode, output.strip()
    except subprocess.TimeoutExpired as exc:
        msg = f"gh command timed out after {timeout}s: {' '.join(cmd)}"
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"run gh {' '.join(args[:3])}",
            where="tools/test_governance_system.py run_gh",
            cause=msg,
            consequence="raising RuntimeError rather than hiding timeout",
        )
        raise RuntimeError(msg) from exc
    except FileNotFoundError as exc:
        msg = f"gh CLI not found running: {' '.join(cmd)}"
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what="invoke gh CLI",
            where="tools/test_governance_system.py run_gh",
            cause=msg,
            consequence="raising RuntimeError",
        )
        raise RuntimeError(msg) from exc


def run_curl(url: str, timeout: int = 10) -> tuple[int, str]:
    """Run curl and return (status_code, body)."""
    cmd = ["curl", "-s", "-o", "-", "-w", "\n%{http_code}", url]
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, check=False,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError) as exc:
        msg = f"curl failed for {url}: {type(exc).__name__}: {exc}"
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"curl {url}",
            where="tools/test_governance_system.py run_curl",
            cause=msg,
            consequence="raising RuntimeError",
        )
        raise RuntimeError(msg) from exc
    if result.returncode != 0:
        msg = f"curl exited {result.returncode} for {url}: {result.stderr.strip()}"
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"curl {url}",
            where="tools/test_governance_system.py run_curl",
            cause=msg,
            consequence="raising RuntimeError",
        )
        raise RuntimeError(msg)
    lines = result.stdout.strip().rsplit("\n", 1)
    if len(lines) != 2:
        msg = f"malformed curl output for {url}: {result.stdout!r}"
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"parse curl response from {url}",
            where="tools/test_governance_system.py run_curl",
            cause=msg,
            consequence="raising RuntimeError",
        )
        raise RuntimeError(msg)
    body, status = lines
    try:
        return int(status), body
    except ValueError as exc:
        msg = f"non-integer HTTP status from curl for {url}: {status!r}"
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"parse curl HTTP status for {url}",
            where="tools/test_governance_system.py run_curl",
            cause=msg,
            consequence="raising RuntimeError",
        )
        raise RuntimeError(msg) from exc


def get_all_repos() -> list[str]:
    """Get all non-archived, non-fork repos."""
    rc, output = run_gh(
        "repo", "list", GITHUB_USER,
        "--limit", "200",
        "--json", "nameWithOwner,isArchived,isFork",
        "--no-archived",
        timeout=60,
    )
    if rc != 0:
        msg = f"gh repo list {GITHUB_USER} failed (rc={rc}): {output[:200]}"
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"list repositories for {GITHUB_USER}",
            where="tools/test_governance_system.py get_all_repos",
            cause=msg,
            consequence="raising RuntimeError rather than returning empty list",
        )
        raise RuntimeError(msg)
    try:
        repos = json.loads(output)
    except ValueError as exc:
        msg = f"gh repo list returned invalid JSON: {exc}"
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"parse repository list JSON for {GITHUB_USER}",
            where="tools/test_governance_system.py get_all_repos",
            cause=msg,
            consequence="raising RuntimeError",
        )
        raise RuntimeError(msg) from exc
    return [r["nameWithOwner"] for r in repos if not r.get("isFork", False)]


# ---------------------------------------------------------------------------
# Local mode: PR-based integration tests
# ---------------------------------------------------------------------------

def create_test_issue(repo: str, title: str) -> int | None:
    """Create a test issue and return its number."""
    rc, output = run_gh(
        "issue", "create",
        "--repo", repo,
        "--title", title,
        "--body", "Auto-created by test_governance_system.py. Safe to close.",
    )
    if rc != 0:
        msg = f"failed to create test issue in {repo} (rc={rc}): {output[:200]}"
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"create governance test issue in {repo}",
            where="tools/test_governance_system.py create_test_issue",
            cause=msg,
            consequence="test case cannot proceed",
            repo=repo,
        )
        return None
    # Extract issue number from URL
    # Output is like: https://github.com/owner/repo/issues/123
    parts = output.strip().split("/")
    try:
        return int(parts[-1])
    except (ValueError, IndexError):
        msg = f"failed to parse issue number from gh output: {output!r}"
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"parse created issue number in {repo}",
            where="tools/test_governance_system.py create_test_issue",
            cause=msg,
            consequence="test case cannot proceed and test issue may remain open",
            repo=repo,
        )
        return None


def close_test_issue(repo: str, number: int) -> bool:
    """Close a test issue and report loudly if closing fails."""
    rc, output = run_gh("issue", "close", str(number), "--repo", repo)
    if rc != 0:
        msg = f"failed to close test issue #{number} in {repo} (rc={rc}): {output[:200]}"
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"close governance test issue #{number} in {repo}",
            where="tools/test_governance_system.py close_test_issue",
            cause=msg,
            consequence="test issue left open on GitHub",
            repo=repo,
            issue=number,
        )
        return False
    return True


def delete_test_branch(repo: str, branch: str) -> bool:
    """Delete a temporary test branch and report loudly on failure."""
    rc, output = run_gh("api", f"repos/{repo}/git/refs/heads/{branch}", "-X", "DELETE")
    if rc != 0:
        msg = f"failed to delete test branch {branch} in {repo} (rc={rc}): {output[:200]}"
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"delete governance test branch {branch} in {repo}",
            where="tools/test_governance_system.py delete_test_branch",
            cause=msg,
            consequence="temporary test branch left behind on GitHub",
            repo=repo,
        )
        return False
    return True


def create_test_branch(repo: str, branch_name: str) -> bool:
    """Create a branch with a trivial commit via the Contents API."""
    # Get the SHA of main
    rc, output = run_gh(
        "api", f"repos/{repo}/git/ref/heads/main",
        "--jq", ".object.sha",
    )
    if rc != 0:
        msg = f"failed getting main SHA for {repo} (rc={rc}): {output[:200]}"
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"read main SHA in {repo}",
            where="tools/test_governance_system.py create_test_branch",
            cause=msg,
            consequence="cannot create governance test branch",
            repo=repo,
        )
        return False
    main_sha = output.strip().strip('"')

    # Create the branch ref
    body = json.dumps({
        "ref": f"refs/heads/{branch_name}",
        "sha": main_sha,
    })
    rc, output = run_gh(
        "api", f"repos/{repo}/git/refs",
        "-X", "POST", "--input", "-",
        stdin=body,
    )
    if rc != 0:
        msg = f"failed creating branch {branch_name} in {repo} (rc={rc}): {output[:200]}"
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"create test branch {branch_name} in {repo}",
            where="tools/test_governance_system.py create_test_branch",
            cause=msg,
            consequence="cannot create governance test branch",
            repo=repo,
        )
        return False

    # Create a trivial file on the branch
    content = base64.b64encode(
        f"# Governance test\nCreated at {datetime.now(UTC).isoformat()}\n".encode()
    ).decode()
    file_body = json.dumps({
        "message": "test: governance system verification",
        "content": content,
        "branch": branch_name,
    })
    rc, output = run_gh(
        "api", f"repos/{repo}/contents/test-governance-{branch_name}.md",
        "-X", "PUT", "--input", "-",
        stdin=file_body,
    )
    if rc != 0:
        msg = f"failed creating test file on {branch_name} in {repo} (rc={rc}): {output[:200]}"
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"commit test file on branch {branch_name} in {repo}",
            where="tools/test_governance_system.py create_test_branch",
            cause=msg,
            consequence="deleting temporary branch and failing test setup",
            repo=repo,
        )
        delete_test_branch(repo, branch_name)
        return False

    return True


def create_test_pr(repo: str, branch: str, title: str, body: str) -> int | None:
    """Create a PR and return its number."""
    pr_body = json.dumps({
        "title": title,
        "head": branch,
        "base": "main",
        "body": body,
    })
    rc, output = run_gh(
        "api", f"repos/{repo}/pulls",
        "-X", "POST", "--input", "-",
        "--jq", ".number",
        stdin=pr_body,
    )
    if rc != 0:
        msg = f"failed creating PR for branch {branch} in {repo} (rc={rc}): {output[:200]}"
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"create governance test PR for {branch} in {repo}",
            where="tools/test_governance_system.py create_test_pr",
            cause=msg,
            consequence="test case failed; caller will clean up branch",
            repo=repo,
        )
        return None
    try:
        return int(output.strip())
    except ValueError:
        msg = f"failed parsing PR number from gh output for {branch}: {output!r}"
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"parse PR number for {branch} in {repo}",
            where="tools/test_governance_system.py create_test_pr",
            cause=msg,
            consequence="test case failed and PR may remain open",
            repo=repo,
        )
        return None


def wait_for_checks(repo: str, pr_number: int, max_wait: int = 120) -> dict:
    """Wait for check runs to appear and complete. Returns check state."""
    # Get head SHA
    rc, output = run_gh(
        "api", f"repos/{repo}/pulls/{pr_number}",
        "--jq", ".head.sha",
    )
    if rc != 0:
        msg = f"cannot get PR #{pr_number} SHA in {repo} (rc={rc}): {output[:200]}"
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"read head SHA for PR #{pr_number} in {repo}",
            where="tools/test_governance_system.py wait_for_checks",
            cause=msg,
            consequence="raising RuntimeError rather than silently returning error dict",
            repo=repo,
        )
        raise RuntimeError(msg)
    head_sha = output.strip().strip('"')

    start = time.time()
    while time.time() - start < max_wait:
        # Try check runs first (works if token has checks:read)
        rc, output = run_gh(
            "api", f"repos/{repo}/commits/{head_sha}/check-runs",
            "--jq", '.check_runs[] | {name, conclusion, status}',
        )
        if rc == 0 and output.strip():
            checks = []
            for line in output.strip().split("\n"):
                try:
                    checks.append(json.loads(line))
                except json.JSONDecodeError as exc:
                    msg = f"unparseable check-run JSON line for PR #{pr_number}: {line!r}: {exc}"
                    print(f"ERROR: {msg}", file=sys.stderr)
                    alert.alert_operator(
                        what=f"parse check-run output for PR #{pr_number} in {repo}",
                        where="tools/test_governance_system.py wait_for_checks",
                        cause=msg,
                        consequence="raising ValueError rather than skipping line",
                        repo=repo,
                    )
                    raise ValueError(msg) from exc

            sentinel_checks = [
                c for c in checks
                if "issue-reference" in (c.get("name") or "")
            ]
            if sentinel_checks:
                all_complete = all(
                    c.get("status") == "completed" for c in sentinel_checks
                )
                if all_complete:
                    return {
                        "checks": sentinel_checks,
                        "elapsed": time.time() - start,
                    }

        # Fallback: check mergeable_state
        rc, output = run_gh(
            "api", f"repos/{repo}/pulls/{pr_number}",
            "--jq", ".mergeable_state",
        )
        if rc != 0:
            msg = f"gh api failed polling mergeable_state for PR #{pr_number} in {repo} (rc={rc}): {output[:200]}"
            print(f"ERROR: {msg}", file=sys.stderr)
            alert.alert_operator(
                what=f"poll mergeable_state for PR #{pr_number} in {repo}",
                where="tools/test_governance_system.py wait_for_checks",
                cause=msg,
                consequence="raising RuntimeError rather than continuing poll as unknown",
                repo=repo,
            )
            raise RuntimeError(msg)
        state = output.strip().strip('"')
        if state in ("clean", "blocked", "unstable"):
            return {
                "mergeable_state": state,
                "elapsed": time.time() - start,
            }

        time.sleep(10)

    msg = f"timed out waiting {max_wait}s for checks on PR #{pr_number} in {repo}"
    print(f"ERROR: {msg}", file=sys.stderr)
    alert.alert_operator(
        what=f"wait for governance checks on PR #{pr_number} in {repo}",
        where="tools/test_governance_system.py wait_for_checks",
        cause=msg,
        consequence="test marked failed due to check timeout",
        repo=repo,
    )
    return {"timeout": True, "elapsed": max_wait}


def cleanup_test_pr(repo: str, pr_number: int, branch: str) -> bool:
    """Close PR and delete test branch; report loudly if either fails."""
    ok = True
    rc, output = run_gh(
        "api", f"repos/{repo}/pulls/{pr_number}",
        "-X", "PATCH", "--input", "-",
        stdin=json.dumps({"state": "closed"}),
    )
    if rc != 0:
        ok = False
        msg = f"failed to close test PR #{pr_number} in {repo} (rc={rc}): {output[:200]}"
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"close governance test PR #{pr_number} in {repo}",
            where="tools/test_governance_system.py cleanup_test_pr",
            cause=msg,
            consequence="test PR left open on GitHub",
            repo=repo,
        )
    if not delete_test_branch(repo, branch):
        ok = False
    return ok


def test_happy_path(repo: str) -> TestResult:
    """T01: PR with valid Closes #N should pass checks and reach clean state."""
    t0 = time.time()
    branch = f"test-gov-t01-{int(time.time())}"

    # Create issue
    issue_num = create_test_issue(repo, "test: governance T01 happy path")
    if not issue_num:
        return TestResult("T01", "Happy path (Closes #N)", "pass",
                          "Could not create issue", False)

    # Create branch + PR
    if not create_test_branch(repo, branch):
        close_test_issue(repo, issue_num)
        return TestResult("T01", "Happy path (Closes #N)", "pass",
                          "Could not create branch", False)

    pr_num = create_test_pr(
        repo, branch,
        f"test: governance T01 Closes #{issue_num}",
        f"## Summary\nGovernance test: happy path\n\nCloses #{issue_num}",
    )
    if not pr_num:
        delete_test_branch(repo, branch)
        close_test_issue(repo, issue_num)
        return TestResult("T01", "Happy path (Closes #N)", "pass",
                          "Could not create PR", False)

    print(f"    PR #{pr_num} created, waiting for checks...")

    # Wait for checks
    result = wait_for_checks(repo, pr_num, max_wait=180)

    # Evaluate
    passed = False
    actual = ""
    if "timeout" in result:
        actual = "Timed out waiting for checks (180s)"
    elif "error" in result:
        actual = result["error"]
    elif "checks" in result:
        conclusions = [c.get("conclusion") for c in result["checks"]]
        passed = "success" in conclusions
        actual = f"Check conclusions: {conclusions} ({result['elapsed']:.0f}s)"
    elif "mergeable_state" in result:
        passed = result["mergeable_state"] == "clean"
        actual = f"mergeable_state: {result['mergeable_state']} ({result['elapsed']:.0f}s)"

    # Cleanup
    cleanup_test_pr(repo, pr_num, branch)
    close_test_issue(repo, issue_num)

    return TestResult("T01", "Happy path (Closes #N)",
                      "Check passes, mergeable_state clean",
                      actual, passed, duration_s=time.time() - t0)


def test_no_issue_ref(repo: str) -> TestResult:
    """T02: PR with no issue reference should be blocked."""
    t0 = time.time()
    branch = f"test-gov-t02-{int(time.time())}"

    if not create_test_branch(repo, branch):
        return TestResult("T02", "No issue reference", "blocked",
                          "Could not create branch", False)

    pr_num = create_test_pr(
        repo, branch,
        "test: governance T02 no ref",
        "## Summary\nThis PR intentionally has no issue reference.",
    )
    if not pr_num:
        delete_test_branch(repo, branch)
        return TestResult("T02", "No issue reference", "blocked",
                          "Could not create PR", False)

    print(f"    PR #{pr_num} created, waiting for checks...")
    result = wait_for_checks(repo, pr_num, max_wait=120)

    passed = False
    actual = ""
    if "timeout" in result:
        actual = "Timed out — checks may not have run"
    elif "checks" in result:
        conclusions = [c.get("conclusion") for c in result["checks"]]
        passed = all(c != "success" for c in conclusions)
        actual = f"Check conclusions: {conclusions} ({result['elapsed']:.0f}s)"
    elif "mergeable_state" in result:
        passed = result["mergeable_state"] == "blocked"
        actual = f"mergeable_state: {result['mergeable_state']} ({result['elapsed']:.0f}s)"

    cleanup_test_pr(repo, pr_num, branch)

    return TestResult("T02", "No issue reference",
                      "Check fails, mergeable_state blocked",
                      actual, passed, duration_s=time.time() - t0)


def test_closed_issue_ref(repo: str) -> TestResult:
    """T03: PR referencing a closed issue should be blocked by the Worker."""
    t0 = time.time()
    branch = f"test-gov-t03-{int(time.time())}"

    # Create and immediately close an issue
    issue_num = create_test_issue(repo, "test: governance T03 closed issue")
    if not issue_num:
        return TestResult("T03", "Closed issue reference", "blocked",
                          "Could not create issue", False)
    close_test_issue(repo, issue_num)
    time.sleep(2)  # let GitHub propagate the close

    if not create_test_branch(repo, branch):
        return TestResult("T03", "Closed issue reference", "blocked",
                          "Could not create branch", False)

    pr_num = create_test_pr(
        repo, branch,
        f"test: governance T03 Closes #{issue_num}",
        f"## Summary\nReferences a closed issue.\n\nCloses #{issue_num}",
    )
    if not pr_num:
        delete_test_branch(repo, branch)
        return TestResult("T03", "Closed issue reference", "blocked",
                          "Could not create PR", False)

    print(f"    PR #{pr_num} created (refs closed #{issue_num}), waiting...")
    result = wait_for_checks(repo, pr_num, max_wait=120)

    passed = False
    actual = ""
    if "timeout" in result:
        actual = "Timed out — Worker may not have processed"
    elif "checks" in result:
        conclusions = [c.get("conclusion") for c in result["checks"]]
        # Worker should fail (action_required), Actions may pass (regex only)
        worker_failed = "action_required" in conclusions
        passed = worker_failed
        actual = f"Check conclusions: {conclusions} ({result['elapsed']:.0f}s)"
    elif "mergeable_state" in result:
        passed = result["mergeable_state"] == "blocked"
        actual = f"mergeable_state: {result['mergeable_state']} ({result['elapsed']:.0f}s)"

    cleanup_test_pr(repo, pr_num, branch)

    return TestResult("T03", "Closed issue reference",
                      "Worker check fails (action_required)",
                      actual, passed, duration_s=time.time() - t0)


def test_naked_hash(repo: str) -> TestResult:
    """T04: PR with naked (#N) instead of Closes #N should be blocked."""
    t0 = time.time()
    branch = f"test-gov-t04-{int(time.time())}"

    issue_num = create_test_issue(repo, "test: governance T04 naked hash")
    if not issue_num:
        return TestResult("T04", "Naked #N format", "blocked",
                          "Could not create issue", False)

    if not create_test_branch(repo, branch):
        close_test_issue(repo, issue_num)
        return TestResult("T04", "Naked #N format", "blocked",
                          "Could not create branch", False)

    pr_num = create_test_pr(
        repo, branch,
        f"test: governance T04 (#{issue_num})",
        f"## Summary\nUses naked hash format.\n\n(#{issue_num})",
    )
    if not pr_num:
        delete_test_branch(repo, branch)
        close_test_issue(repo, issue_num)
        return TestResult("T04", "Naked #N format", "blocked",
                          "Could not create PR", False)

    print(f"    PR #{pr_num} created (naked #{issue_num}), waiting...")
    result = wait_for_checks(repo, pr_num, max_wait=120)

    passed = False
    actual = ""
    if "timeout" in result:
        actual = "Timed out"
    elif "checks" in result:
        conclusions = [c.get("conclusion") for c in result["checks"]]
        passed = all(c != "success" for c in conclusions)
        actual = f"Check conclusions: {conclusions} ({result['elapsed']:.0f}s)"
    elif "mergeable_state" in result:
        passed = result["mergeable_state"] == "blocked"
        actual = f"mergeable_state: {result['mergeable_state']} ({result['elapsed']:.0f}s)"

    cleanup_test_pr(repo, pr_num, branch)
    close_test_issue(repo, issue_num)

    return TestResult("T04", "Naked #N format",
                      "Check fails, mergeable_state blocked",
                      actual, passed, duration_s=time.time() - t0)


def test_empty_body(repo: str) -> TestResult:
    """T05: PR with empty body should be blocked."""
    t0 = time.time()
    branch = f"test-gov-t05-{int(time.time())}"

    if not create_test_branch(repo, branch):
        return TestResult("T05", "Empty PR body", "blocked",
                          "Could not create branch", False)

    pr_num = create_test_pr(
        repo, branch,
        "test: governance T05 empty body",
        "",
    )
    if not pr_num:
        delete_test_branch(repo, branch)
        return TestResult("T05", "Empty PR body", "blocked",
                          "Could not create PR", False)

    print(f"    PR #{pr_num} created (empty body), waiting...")
    result = wait_for_checks(repo, pr_num, max_wait=120)

    passed = False
    actual = ""
    if "timeout" in result:
        actual = "Timed out"
    elif "checks" in result:
        conclusions = [c.get("conclusion") for c in result["checks"]]
        passed = all(c != "success" for c in conclusions)
        actual = f"Check conclusions: {conclusions} ({result['elapsed']:.0f}s)"
    elif "mergeable_state" in result:
        passed = result["mergeable_state"] == "blocked"
        actual = f"mergeable_state: {result['mergeable_state']} ({result['elapsed']:.0f}s)"

    cleanup_test_pr(repo, pr_num, branch)

    return TestResult("T05", "Empty PR body",
                      "Check fails, mergeable_state blocked",
                      actual, passed, duration_s=time.time() - t0)


def test_no_issue_exemption(repo: str) -> TestResult:
    """T06: PR with No-Issue: exemption should pass."""
    t0 = time.time()
    branch = f"test-gov-t06-{int(time.time())}"

    if not create_test_branch(repo, branch):
        return TestResult("T06", "No-Issue exemption", "pass",
                          "Could not create branch", False)

    pr_num = create_test_pr(
        repo, branch,
        "test: governance T06 no-issue exemption",
        "## Summary\nGovernance test.\n\nNo-Issue: automated governance test",
    )
    if not pr_num:
        delete_test_branch(repo, branch)
        return TestResult("T06", "No-Issue exemption", "pass",
                          "Could not create PR", False)

    print(f"    PR #{pr_num} created (No-Issue exemption), waiting...")
    result = wait_for_checks(repo, pr_num, max_wait=180)

    passed = False
    actual = ""
    if "timeout" in result:
        actual = "Timed out waiting for checks"
    elif "checks" in result:
        conclusions = [c.get("conclusion") for c in result["checks"]]
        passed = "success" in conclusions
        actual = f"Check conclusions: {conclusions} ({result['elapsed']:.0f}s)"
    elif "mergeable_state" in result:
        # Note: Actions workflow doesn't support No-Issue, so this may
        # depend on which check gates the repo
        actual = f"mergeable_state: {result['mergeable_state']} ({result['elapsed']:.0f}s)"
        passed = result["mergeable_state"] == "clean"

    cleanup_test_pr(repo, pr_num, branch)

    return TestResult("T06", "No-Issue exemption",
                      "Worker check passes (No-Issue pattern)",
                      actual, passed, duration_s=time.time() - t0)


def test_worker_health() -> TestResult:
    """T07: Cloudflare Worker health endpoint should return 200."""
    t0 = time.time()
    status, body = run_curl(SENTINEL_HEALTH_URL)
    passed = status == 200 and body.strip() == "ok"
    actual = f"HTTP {status}, body: {body[:50]}"
    return TestResult("T07", "Worker health check",
                      "HTTP 200, body: ok",
                      actual, passed, duration_s=time.time() - t0)


# T08 (Cerberus secrets present) is retired (#4724). It required the
# per-repository Actions secrets REVIEWER_APP_ID and REVIEWER_APP_PRIVATE_KEY,
# and nothing reads them any more: their only readers were the Auto Review
# caller and the reusable workflow it calls, whose only job is `if: false`
# (#3663). The pr-sentinel Worker approves as Cerberus with its own copy of the
# key (CERBERUS_PRIVATE_KEY_B64, put there by tools/cerberus_worker_key.py),
# which no per-repository check can see. The readers were searched on #4724.


# T09 (workflow files present) is retired (#4719). It required two per-repo
# workflows and both are gone: pr-sentinel.yml, whose check the pr-sentinel
# Worker posts (tools/fleet_delete_pr_sentinel.py removes the legacy file),
# and the Auto Review caller auto-reviewer.yml, whose reusable workflow is
# `if: false` (#3663) and which the fleet is removing. A repository is meant
# to carry neither, so no infrastructure test asks for a workflow file.


def run_local_tests(repo: str, dry_run: bool = False) -> list[TestResult]:
    """Run all local-mode tests against a single repo."""
    results = []

    print(f"\n{'=' * 60}")
    print("Governance System Tests — Local Mode")
    print(f"Repo: {repo}")
    print(f"{'=' * 60}")

    # Infrastructure tests (fast, no PR creation)
    print("\n--- Infrastructure Tests ---")

    print("  T07: Worker health check...")
    results.append(test_worker_health())
    print(f"    {'PASS' if results[-1].passed else 'FAIL'}: {results[-1].actual}")

    if dry_run:
        print("\n--- Dry run: skipping PR-based tests ---")
        return results

    # PR-based tests (slow, creates real PRs)
    print("\n--- Happy Path Tests ---")

    print("  T01: Valid Closes #N...")
    results.append(test_happy_path(repo))
    print(f"    {'PASS' if results[-1].passed else 'FAIL'}: {results[-1].actual}")

    print("  T06: No-Issue exemption...")
    results.append(test_no_issue_exemption(repo))
    print(f"    {'PASS' if results[-1].passed else 'FAIL'}: {results[-1].actual}")

    print("\n--- Failure Path Tests ---")

    print("  T02: No issue reference...")
    results.append(test_no_issue_ref(repo))
    print(f"    {'PASS' if results[-1].passed else 'FAIL'}: {results[-1].actual}")

    print("  T03: Closed issue reference...")
    results.append(test_closed_issue_ref(repo))
    print(f"    {'PASS' if results[-1].passed else 'FAIL'}: {results[-1].actual}")

    print("  T04: Naked #N format...")
    results.append(test_naked_hash(repo))
    print(f"    {'PASS' if results[-1].passed else 'FAIL'}: {results[-1].actual}")

    print("  T05: Empty PR body...")
    results.append(test_empty_body(repo))
    print(f"    {'PASS' if results[-1].passed else 'FAIL'}: {results[-1].actual}")

    return results


# ---------------------------------------------------------------------------
# Audit mode: fleet-wide branch protection comparison
# ---------------------------------------------------------------------------

def audit_repo_protection(repo: str, pat: str) -> list[TestResult]:
    """Audit a single repo's branch protection against canonical config.

    Uses the in-process classic PAT (ADR-0216) for the admin-protected
    GET /repos/{owner}/{repo}/branches/main/protection endpoint.
    The fine-grained PAT returns 403 on this endpoint.
    """
    results = []
    prefix = repo.split("/")[-1]

    # Read branch protection via classic PAT (fine-grained returns 403 here)
    resp = requests.get(
        f"{GH_API}/repos/{repo}/branches/main/protection",
        headers=_gh_headers(pat),
        timeout=HTTP_TIMEOUT_S,
    )

    if resp.status_code == 404:
        results.append(TestResult(
            f"{prefix}/A01", "Branch protection exists",
            "Protection configured", "No protection on main",
            False, detail="HTTP 404",
        ))
        return results
    if resp.status_code != 200:
        msg = f"branch protection read failed for {repo}: HTTP {resp.status_code}: {resp.text[:120]}"
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"read branch protection for {repo}",
            where="tools/test_governance_system.py audit_repo_protection",
            cause=msg,
            consequence="repo branch protection check recorded as failed",
            repo=repo,
        )
        results.append(TestResult(
            f"{prefix}/A01", "Branch protection exists",
            "Readable", f"HTTP {resp.status_code}: {resp.text[:120]}",
            False,
        ))
        return results

    try:
        prot = resp.json()
    except ValueError as exc:
        msg = f"invalid JSON in branch protection response for {repo}: {exc}"
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"parse branch protection JSON for {repo}",
            where="tools/test_governance_system.py audit_repo_protection",
            cause=msg,
            consequence="repo branch protection check recorded as failed",
            repo=repo,
        )
        results.append(TestResult(
            f"{prefix}/A01", "Branch protection exists",
            "Valid JSON", f"Invalid response: {resp.text[:100]}",
            False,
        ))
        return results

    # A01: Protection exists
    results.append(TestResult(
        f"{prefix}/A01", "Branch protection exists",
        "Yes", "Yes", True,
    ))

    # A02: Review count
    reviews = prot.get("required_pull_request_reviews")
    if reviews:
        count = reviews.get("required_approving_review_count", 0)
    else:
        count = "not configured"
    expected = CANONICAL["required_approving_review_count"]
    results.append(TestResult(
        f"{prefix}/A02", "Required review count",
        str(expected), str(count),
        count == expected,
    ))

    # A03: enforce_admins
    ea = prot.get("enforce_admins", {})
    ea_val = ea.get("enabled", False) if isinstance(ea, dict) else False
    results.append(TestResult(
        f"{prefix}/A03", "enforce_admins",
        str(CANONICAL["enforce_admins"]), str(ea_val),
        ea_val == CANONICAL["enforce_admins"],
    ))

    # A04: Force push blocked
    fp = prot.get("allow_force_pushes", {})
    fp_val = fp.get("enabled", True) if isinstance(fp, dict) else True
    results.append(TestResult(
        f"{prefix}/A04", "Force push blocked",
        str(CANONICAL["allow_force_pushes"]), str(fp_val),
        fp_val == CANONICAL["allow_force_pushes"],
    ))

    # A05: Deletion blocked
    dl = prot.get("allow_deletions", {})
    dl_val = dl.get("enabled", True) if isinstance(dl, dict) else True
    results.append(TestResult(
        f"{prefix}/A05", "Deletion blocked",
        str(CANONICAL["allow_deletions"]), str(dl_val),
        dl_val == CANONICAL["allow_deletions"],
    ))

    # A06: Status checks — context contains "issue-reference"
    sc = prot.get("required_status_checks")
    if sc and isinstance(sc, dict):
        contexts = sc.get("contexts", [])
        strict = sc.get("strict", False)
    else:
        contexts = []
        strict = None

    has_sentinel = any(
        CANONICAL["context_must_contain"] in ctx for ctx in contexts
    )
    results.append(TestResult(
        f"{prefix}/A06", "issue-reference check required",
        f"Context containing '{CANONICAL['context_must_contain']}'",
        f"Contexts: {contexts}",
        has_sentinel,
    ))

    # A07: strict=false
    if strict is not None:
        results.append(TestResult(
            f"{prefix}/A07", "strict mode",
            str(CANONICAL["strict"]), str(strict),
            strict == CANONICAL["strict"],
        ))

    return results


def run_audit(repos: list[str]) -> list[TestResult]:
    """Run fleet-wide audit.

    OPERATOR-RUN ONLY (ADR-0216 §6.1): decrypts the classic PAT in-process.
    Never invoke this from an agent Bash tool.
    """
    results = []

    print(f"\n{'=' * 60}")
    print("Governance System Audit — Fleet Mode")
    print(f"Repos: {len(repos)}")
    print(f"{'=' * 60}\n")

    # Branch protection reads require the classic PAT (fine-grained returns 403).
    # One classic_pat_session spans the whole fleet scan so pinentry fires once.
    with classic_pat_session() as pat:
        for i, repo in enumerate(repos, 1):
            print(f"  [{i}/{len(repos)}] {repo}...", end=" ")
            repo_results = audit_repo_protection(repo, pat)
            results.extend(repo_results)

            fails = sum(1 for r in repo_results if not r.passed)
            if fails:
                print(f"{'FAIL'} ({fails} issues)")
            else:
                print("OK")

            if i < len(repos):
                time.sleep(0.3)

    return results


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

def write_report(results: list[TestResult], mode: str, repo: str | None) -> Path:
    """Write test results to markdown."""
    now = datetime.now(UTC)
    output_dir = Path(__file__).parent.parent / "docs" / "audits" / "governance-tests"
    output_dir.mkdir(parents=True, exist_ok=True)
    output_file = output_dir / f"{mode}-{now.strftime('%Y%m%d-%H%M%S')}.md"

    passed = sum(1 for r in results if r.passed)
    failed = sum(1 for r in results if not r.passed)

    lines = [
        "# Governance System Test Report",
        "",
        f"**Date:** {now.isoformat()}",
        f"**Mode:** {mode}",
    ]
    if repo:
        lines.append(f"**Repo:** {repo}")
    lines.extend([
        "**Script:** `tools/test_governance_system.py`",
        "**Standard:** 0016-pr-sentinel-system-architecture.md",
        "",
        "## Summary",
        "",
        "| Result | Count |",
        "|--------|-------|",
        f"| PASS | {passed} |",
        f"| FAIL | {failed} |",
        f"| Total | {len(results)} |",
        "",
        "## Results",
        "",
        "| ID | Test | Expected | Actual | Result |",
        "|---|---|---|---|---|",
    ])

    for r in results:
        status = "PASS" if r.passed else "**FAIL**"
        actual_clean = r.actual.replace("|", "\\|").replace("\n", " ")[:120]
        expected_clean = r.expected.replace("|", "\\|")[:80]
        lines.append(
            f"| {r.test_id} | {r.name} | {expected_clean} | {actual_clean} | {status} |"
        )

    failures = [r for r in results if not r.passed]
    if failures:
        lines.extend(["", "## Failures", ""])
        for r in failures:
            lines.append(f"- **{r.test_id} ({r.name}):** expected `{r.expected}`, "
                         f"got `{r.actual}`")
            if r.detail:
                lines.append(f"  - Detail: {r.detail}")

    lines.extend([
        "",
        "---",
        f"*Generated by tools/test_governance_system.py on {now.strftime('%Y-%m-%d')}*",
    ])

    output_file.write_text("\n".join(lines), encoding="utf-8")
    return output_file


def print_summary(results: list[TestResult]):
    """Print summary table to stdout."""
    passed = sum(1 for r in results if r.passed)
    failed = sum(1 for r in results if not r.passed)

    print(f"\n{'=' * 60}")
    print(f"RESULTS: {passed} passed, {failed} failed, {len(results)} total")
    print(f"{'=' * 60}")

    if failed:
        print("\nFailures:")
        for r in results:
            if not r.passed:
                print(f"  {r.test_id} {r.name}")
                print(f"    Expected: {r.expected}")
                print(f"    Actual:   {r.actual}")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        description="PR Governance System Test Suite",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  poetry run python tools/test_governance_system.py --mode local
  poetry run python tools/test_governance_system.py --mode local --repo martymcenroe/Sextant
  poetry run python tools/test_governance_system.py --mode local --dry-run
  poetry run python tools/test_governance_system.py --mode audit
        """,
    )
    parser.add_argument(
        "--mode", required=True, choices=["local", "audit"],
        help="Test mode: 'local' for PR tests, 'audit' for fleet comparison",
    )
    parser.add_argument(
        "--repo", default=DEFAULT_REPO,
        help=f"Target repo for local mode (default: {DEFAULT_REPO})",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="Infrastructure checks only, skip PR creation",
    )
    args = parser.parse_args()

    if args.mode == "local":
        results = run_local_tests(args.repo, dry_run=args.dry_run)
        report = write_report(results, "local", args.repo)
    else:
        try:
            repos = get_all_repos()
        except RuntimeError as exc:
            print(f"ERROR: failed listing repositories: {exc}", file=sys.stderr)
            sys.exit(1)
        if not repos:
            msg = f"No repositories found for {GITHUB_USER}"
            print(f"ERROR: {msg}", file=sys.stderr)
            alert.alert_operator(
                what=f"list repositories for {GITHUB_USER}",
                where="tools/test_governance_system.py main",
                cause=msg,
                consequence="governance audit aborted with exit code 1",
            )
            sys.exit(1)
        results = run_audit(repos)
        report = write_report(results, "audit", None)

    print_summary(results)
    print(f"\nReport: {report}")

    failed = sum(1 for r in results if not r.passed)
    if failed:
        msg = f"Governance system {args.mode} check failed: {failed}/{len(results)} check(s) failed"
        print(f"ERROR: {msg}", file=sys.stderr)
        alert.alert_operator(
            what=f"run governance system {args.mode} suite",
            where="tools/test_governance_system.py main",
            cause=msg,
            consequence="exiting with code 2",
            repo=args.repo if args.mode == "local" else "",
        )
        sys.exit(2)
    sys.exit(0)


def _cli_entry() -> None:
    """Entry-point wrapper that alerts the operator on unhandled exceptions."""
    try:
        main()
    except Exception as exc:  # noqa: BLE001
        print(
            f"ERROR: Unhandled exception in test_governance_system: "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        alert.alert_operator(
            what="run PR governance system test suite",
            where="tools/test_governance_system.py _cli_entry",
            cause=f"{type(exc).__name__}: {exc}",
            consequence="governance suite aborted with exit code 1",
        )
        sys.exit(1)


if __name__ == "__main__":
    _cli_entry()
