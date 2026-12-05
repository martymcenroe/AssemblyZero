#!/usr/bin/env python3
"""Fix branch protections on repos identified by the GitHub Protection Audit.

Sets branch protection on repos with NO protection (A01 FAIL) and disables
wikis on repos whose wiki has content (A10 FAIL).  The targets are the A01
and A10 FAIL lines of a saved report of ``tools/github_protection_audit.py``:
``--from-audit <path>``, or by default the newest ``audit-*.md`` in
``docs/audits/github-protection/`` whose ``**Mode(s):**`` line lists
``audit`` (#3166).  Every run, dry runs included, prints that report's name,
date and age before it acts, so the operator sees how old the findings are.
A fresh report comes from an operator run of
``tools/github_protection_audit.py --audit`` (classic PAT).  The protection payload
(``PROTECTION_PAYLOAD``) matches the fleet standard, standard 0016 section 3:
block force-push, block deletion, enforce_admins, require pr-sentinel /
issue-reference status check, and require one approving review.

Both operations are privileged writes that 403 on the fleet's fine-grained
PAT; they are sent via requests + the in-process classic-PAT pattern
(ADR-0216, #962).  Read-only calls (listing repos, reading current protection)
keep using the gh CLI with the fine-grained PAT.

Defaults to DRY-RUN (prints the would-be protection payload per repo);
pass --apply to PUT / PATCH for real (standard 0017).

OPERATOR-RUN ONLY (ADR-0216 §6.1): run this yourself in your own Git Bash.
NEVER let an agent invoke it via its Bash tool — the spawned Python process
would be the agent's child and its heap is theoretically readable while the
PAT is in scope.

Usage:
    poetry run python tools/fix_branch_protections.py            # dry-run
    poetry run python tools/fix_branch_protections.py --apply    # mutate
    poetry run python tools/fix_branch_protections.py --from-audit <path>   # a chosen report
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import requests

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from _branch_protection import REQUIRED_STATUS_CHECKS_STRICT
from _pat_session import classic_pat_session

from assemblyzero.core import alert

GITHUB_USER = "martymcenroe"
GH_API = "https://api.github.com"
HTTP_TIMEOUT_S = 30

# Where github_protection_audit.py saves its reports, which this tool reads
# its targets from, and where write_report saves this tool's fix reports.
AUDIT_DIR: Path = Path(__file__).resolve().parent.parent / "docs" / "audits" / "github-protection"
AUDIT_COMMAND = "tools/github_protection_audit.py --audit"

# The protection body every PUT sends, and the read-back compares against.
# Standard 0016 section 3 is the fleet's canonical configuration: every repo
# MUST require one approving review (`required_approving_review_count` 1),
# the value the governance audit's CANONICAL also holds (#3163).
PROTECTION_PAYLOAD: dict[str, Any] = {
    "required_pull_request_reviews": {
        "dismiss_stale_reviews": False,
        "require_code_owner_reviews": False,
        "required_approving_review_count": 1,
    },
    "enforce_admins": True,
    "restrictions": None,
    "required_status_checks": {
        # Standard 0016's value, shared with every protection writer (#3222).
        "strict": REQUIRED_STATUS_CHECKS_STRICT,
        "contexts": ["pr-sentinel / issue-reference"],
    },
    "allow_force_pushes": False,
    "allow_deletions": False,
}


def _gh_headers(pat: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {pat}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


@dataclass
class FixResult:
    repo: str
    action: str
    success: bool
    detail: str
    http_status: int | None = None


# ---------------------------------------------------------------------------
# Targets — the FAIL lines of a saved audit report (#3166)
# ---------------------------------------------------------------------------

_DATE_LINE = "**Date:**"
_MODES_LINE = "**Mode(s):**"
_A01_LINE = "- **A01** ["  # Branch protection exists: FAIL -> Phase 1
_A10_LINE = "- **A10** ["  # Wiki disabled or no content: FAIL -> Phase 2


@dataclass
class AuditTargets:
    """The repos one saved audit report says to fix, and when it was taken."""

    report: Path
    date: datetime
    no_protection: list[str]
    wiki_content: list[str]


def _report_modes(text: str) -> list[str] | None:
    """The comma-separated modes of the first ``**Mode(s):**`` line, or None."""
    for line in text.splitlines():
        if line.startswith(_MODES_LINE):
            return [mode.strip() for mode in line[len(_MODES_LINE):].split(",")]
    return None


def _read_report(report: Path) -> str:
    try:
        return report.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise RuntimeError(
            f"audit report {report} cannot be read: {type(exc).__name__}: {exc}"
        ) from exc


def find_latest_audit_report(audit_dir: Path) -> Path:
    """The newest ``audit-*.md`` in ``audit_dir`` whose modes list ``audit``.

    Newest by file name, which carries the run's timestamp, never by mtime.
    Probe-only and hooks-only reports hold no A01 or A10 results and are
    skipped, as is every file not named ``audit-*.md`` (the fix reports this
    tool writes into the same folder). None found raises ``RuntimeError``.
    """
    candidates = sorted(
        (path for path in audit_dir.glob("audit-*.md") if path.is_file()),
        key=lambda path: path.name,
    )
    for report in reversed(candidates):
        modes = _report_modes(_read_report(report))
        if modes is not None and "audit" in modes:
            return report
    raise RuntimeError(
        f"no audit-mode report (an audit-*.md whose {_MODES_LINE} line lists audit) "
        f"in {audit_dir}; an operator run of {AUDIT_COMMAND} (classic PAT) makes one"
    )


def read_audit_targets(report: Path) -> AuditTargets:
    """Phase 1 and Phase 2 targets from the FAIL lines of a saved audit report.

    Reads the ``**Date:**`` and ``**Mode(s):**`` header lines and the
    ``### FAIL Items`` lines ``github_protection_audit.format_report`` writes,
    ``- **<check>** [<owner>/<repo>] <setting>: <actual>``: each A01 line
    gives a repo for Phase 1, each A10 line a repo for Phase 2, in report
    order with duplicates dropped. Lines of other checks, the per-repo tables
    and the hook section are not read. A report with no A01 or A10 FAIL line
    gives empty lists.

    Raises ``RuntimeError`` naming the report and the reason when the file
    cannot be read, has no ``**Date:**`` line, or one that does not parse or
    carries no UTC offset, when its modes do not list ``audit``, or when a
    FAIL line's repo is malformed or not under ``GITHUB_USER``.
    """
    text = _read_report(report)
    lines = text.splitlines()

    date_text = next(
        (line[len(_DATE_LINE):].strip() for line in lines if line.startswith(_DATE_LINE)),
        None,
    )
    if date_text is None:
        raise RuntimeError(f"audit report {report} has no {_DATE_LINE} line")
    try:
        date = datetime.fromisoformat(date_text)
    except ValueError as exc:
        raise RuntimeError(
            f"audit report {report}: its {_DATE_LINE} {date_text!r} does not parse: {exc}"
        ) from exc
    if date.tzinfo is None:
        raise RuntimeError(
            f"audit report {report}: its {_DATE_LINE} {date_text!r} has no UTC offset, "
            "so the findings' age cannot be told"
        )

    modes = _report_modes(text)
    if modes is None or "audit" not in modes:
        raise RuntimeError(
            f"audit report {report}: its {_MODES_LINE} line ({', '.join(modes or [])}) "
            "does not list audit, so it holds no A01 or A10 results"
        )

    owner_prefix = f"{GITHUB_USER}/"
    no_protection: list[str] = []
    wiki_content: list[str] = []
    for line in lines:
        if line.startswith(_A01_LINE):
            head, into = _A01_LINE, no_protection
        elif line.startswith(_A10_LINE):
            head, into = _A10_LINE, wiki_content
        else:
            continue
        full_repo, closed, _ = line[len(head):].partition("]")
        if not closed:
            raise RuntimeError(f"audit report {report}: FAIL line {line!r} has no closing ]")
        if not full_repo.startswith(owner_prefix):
            raise RuntimeError(
                f"audit report {report}: FAIL line repo {full_repo!r} is not under {owner_prefix}"
            )
        name = full_repo[len(owner_prefix):]
        if not name:
            raise RuntimeError(f"audit report {report}: FAIL line {line!r} names no repo")
        if name not in into:
            into.append(name)

    return AuditTargets(
        report=report,
        date=date,
        no_protection=no_protection,
        wiki_content=wiki_content,
    )


# ---------------------------------------------------------------------------
# Read-only helpers — gh CLI / fine-grained PAT is sufficient
# ---------------------------------------------------------------------------


def get_default_branch(repo: str) -> str:
    """Return the default branch name for a repo (read-only, gh CLI)."""
    full_repo = f"{GITHUB_USER}/{repo}"
    result = subprocess.run(
        ["gh", "api", f"/repos/{full_repo}", "--jq", ".default_branch"],
        capture_output=True, text=True, timeout=HTTP_TIMEOUT_S, check=False,
    )
    if result.returncode == 0 and result.stdout.strip():
        return result.stdout.strip()
    stderr_text = (result.stderr or "").strip()
    cause = (
        f"gh api /repos/{full_repo} failed (rc={result.returncode}): "
        f"{stderr_text or 'empty output'}"
    )
    alert.alert_operator(
        what=f"lookup default branch for {full_repo}",
        where="tools/fix_branch_protections.py get_default_branch",
        cause=cause,
        consequence="refusing to guess 'main'; branch protection update aborted",
        repo=repo,
    )
    raise RuntimeError(cause)


class _Missing:
    """Stands for a key the read-back does not carry."""

    def __repr__(self) -> str:
        return "<missing>"


_MISSING = _Missing()


def _same(sent: object, read: object) -> bool:
    """Equal value of the same type, so ``True`` never passes for ``1``."""
    return type(sent) is type(read) and sent == read


def _field_checks(sent: dict[str, Any], read: dict[str, Any]) -> list[tuple[str, str | None]]:
    """One ``(path, mismatch or None)`` pair per field of ``sent``, by value type."""
    checks: list[tuple[str, str | None]] = []
    for key, value in sent.items():
        got = read.get(key, _MISSING)
        if isinstance(value, bool):
            # GitHub reads these back as {"enabled": <bool>}.
            path = f"{key}.enabled"
            enabled = got.get("enabled", _MISSING) if isinstance(got, dict) else _MISSING
            ok = _same(value, enabled)
            checks.append((path, None if ok else f"{path}: sent {value!r}, read {enabled!r}"))
        elif value is None:
            ok = got is _MISSING or got is None
            checks.append((key, None if ok else f"{key}: sent None, read {got!r}"))
        elif isinstance(value, dict):
            if not isinstance(got, dict):
                checks.append((key, f"{key}: sent {value!r}, read {got!r}"))
                continue
            for sub_key, sub_value in value.items():
                path = f"{key}.{sub_key}"
                sub_got = got.get(sub_key, _MISSING)
                if isinstance(sub_value, list):
                    ok = isinstance(sub_got, list) and all(item in sub_got for item in sub_value)
                else:
                    ok = _same(sub_value, sub_got)
                checks.append(
                    (path, None if ok else f"{path}: sent {sub_value!r}, read {sub_got!r}")
                )
        else:
            checks.append((key, f"{key}: no read-back rule"))
    return checks


def protection_mismatches(sent: dict[str, Any], read: object) -> list[str]:
    """Every field of ``sent`` the read-back does not carry, one line each (#3165).

    Walks the payload the PUT sent and compares it with GitHub's read-back by
    one rule per value type:

    - a bool at the top level against ``read[key]["enabled"]``, GitHub's shape
      for ``enforce_admins``, ``allow_force_pushes`` and ``allow_deletions``;
    - ``None`` requires the key absent or null in the read-back
      (``restrictions``);
    - a dict compares each of its keys with the same key of ``read[key]``: a
      list there requires every sent element in the read list, any other value
      the same type and value;
    - any other type is a mismatch, ``"<path>: no read-back rule"``, so a
      field added to the payload is either compared or fails the verification.

    A read-back that is not a dict, or a key missing at any level, is a
    mismatch, never an exception. Keys the read-back carries that were not
    sent are ignored.
    """
    if not isinstance(read, dict):
        return [f"(read-back): read {type(read).__name__}, not an object"]
    return [mismatch for _, mismatch in _field_checks(sent, read) if mismatch is not None]


def verify_branch_protection(repo: str, branch: str) -> FixResult:
    """Read back protection on ``branch`` and compare it with the payload sent.

    Read-only, gh CLI. ``branch`` is the one ``main`` resolved for the write,
    so the read-back cannot look at a different branch from the one the PUT
    protected (#3164). Every field of ``PROTECTION_PAYLOAD`` is compared
    (``protection_mismatches``); any difference is a loud failure (#3165).
    """
    full_repo = f"{GITHUB_USER}/{repo}"
    endpoint = f"/repos/{full_repo}/branches/{branch}/protection"

    result = subprocess.run(
        ["gh", "api", endpoint],
        capture_output=True, text=True, timeout=HTTP_TIMEOUT_S, check=False,
    )
    output = result.stdout or result.stderr or ""

    if result.returncode != 0:
        detail = f"Could not read back protection: {output[:200]}"
        print(f"ERROR: verify_branch_protection failed for {full_repo}: {detail}", file=sys.stderr)
        alert.alert_operator(
            what=f"verify branch protection for {full_repo}@{branch}",
            where="tools/fix_branch_protections.py verify_branch_protection",
            cause=detail,
            consequence="branch protection state could not be verified",
            repo=repo,
        )
        return FixResult(
            repo=full_repo,
            action="verify_branch_protection",
            success=False,
            detail=detail,
        )

    try:
        data = json.loads(output)
    except json.JSONDecodeError as exc:
        detail = f"Invalid JSON response: {output[:200]}"
        print(f"ERROR: verify_branch_protection invalid JSON for {full_repo}: {exc}", file=sys.stderr)
        alert.alert_operator(
            what=f"parse branch protection verification response for {full_repo}@{branch}",
            where="tools/fix_branch_protections.py verify_branch_protection",
            cause=f"JSONDecodeError: {exc} ({output[:200]})",
            consequence="branch protection state could not be verified",
            repo=repo,
        )
        return FixResult(
            repo=full_repo,
            action="verify_branch_protection",
            success=False,
            detail=detail,
        )

    # Compare every field the PUT sent, not a hand-picked subset (#3165).
    mismatches = protection_mismatches(PROTECTION_PAYLOAD, data)
    if mismatches:
        detail = "; ".join(mismatches)
        print(
            f"ERROR: verify_branch_protection for {full_repo}@{branch}: "
            f"the read-back differs from the payload sent: {detail}",
            file=sys.stderr,
        )
        alert.alert_operator(
            what=f"verify branch protection for {full_repo}@{branch}",
            where="tools/fix_branch_protections.py verify_branch_protection",
            cause=detail,
            consequence="branch protection on GitHub differs from the payload the tool sent",
            repo=repo,
        )
        return FixResult(
            repo=full_repo,
            action="verify_branch_protection",
            success=False,
            detail=detail,
            http_status=200,
        )
    compared = ", ".join(path for path, _ in _field_checks(PROTECTION_PAYLOAD, data))
    return FixResult(
        repo=full_repo,
        action="verify_branch_protection",
        success=True,
        detail=f"matches the sent payload: {compared}",
        http_status=200,
    )


# ---------------------------------------------------------------------------
# Privileged writes — classic PAT required; pat passed in explicitly
# ---------------------------------------------------------------------------


def set_branch_protection(repo: str, branch: str, pat: str) -> FixResult:
    """PUT branch protection on ``branch`` via the classic PAT.  Returns (FixResult).

    ``branch`` is resolved once by ``main`` and passed to both this write and
    ``verify_branch_protection``; neither looks it up itself (#3164).
    """
    full_repo = f"{GITHUB_USER}/{repo}"
    url = f"{GH_API}/repos/{full_repo}/branches/{branch}/protection"

    resp = requests.put(
        url, headers=_gh_headers(pat), json=PROTECTION_PAYLOAD, timeout=HTTP_TIMEOUT_S,
    )
    if resp.status_code == 200:
        reviews = PROTECTION_PAYLOAD["required_pull_request_reviews"]
        return FixResult(
            repo=full_repo,
            action="set_branch_protection",
            success=True,
            detail=(
                f"Protection on '{branch}': force-push blocked, deletion blocked, "
                "enforce_admins=true, required check=pr-sentinel / issue-reference, "
                f"required approving reviews={reviews['required_approving_review_count']}"
            ),
            http_status=200,
        )
    return FixResult(
        repo=full_repo,
        action="set_branch_protection",
        success=False,
        detail=resp.text[:200],
        http_status=resp.status_code,
    )


def disable_wiki(repo: str, pat: str) -> FixResult:
    """PATCH has_wiki=false via the classic PAT.  Returns (FixResult)."""
    full_repo = f"{GITHUB_USER}/{repo}"
    url = f"{GH_API}/repos/{full_repo}"

    resp = requests.patch(url, headers=_gh_headers(pat), json={"has_wiki": False}, timeout=HTTP_TIMEOUT_S)
    if resp.status_code == 200:
        return FixResult(
            repo=full_repo,
            action="disable_wiki",
            success=True,
            detail="Wiki disabled",
            http_status=200,
        )
    return FixResult(
        repo=full_repo,
        action="disable_wiki",
        success=False,
        detail=resp.text[:200],
        http_status=resp.status_code,
    )


# ---------------------------------------------------------------------------
# Report writer
# ---------------------------------------------------------------------------


def write_report(results: list[FixResult], dry_run: bool) -> Path:
    """Write results to a markdown audit file."""
    now = datetime.now(UTC)
    timestamp = now.strftime("%Y%m%d-%H%M%S")
    output_dir = AUDIT_DIR
    output_dir.mkdir(parents=True, exist_ok=True)
    output_file = output_dir / f"fix-{timestamp}.md"

    successes = [r for r in results if r.success]
    failures = [r for r in results if not r.success]
    run_mode = "DRY-RUN" if dry_run else "APPLIED"

    lines = [
        "# Branch Protection Fix Report",
        "",
        f"**Date:** {now.isoformat()}",
        f"**Mode:** {run_mode}",
        "**Script:** `tools/fix_branch_protections.py`",
        "",
        "## Summary",
        "",
        "| Status | Count |",
        "|--------|-------|",
        f"| SUCCESS | {len(successes)} |",
        f"| FAILURE | {len(failures)} |",
        "",
        "## Results",
        "",
        "| Repo | Action | Status | Detail |",
        "|------|--------|--------|--------|",
    ]

    for r in results:
        status = "SUCCESS" if r.success else f"**FAILURE** (HTTP {r.http_status})"
        lines.append(f"| {r.repo} | {r.action} | {status} | {r.detail} |")

    if failures:
        lines.extend([
            "",
            "## Failures Requiring Manual Action",
            "",
        ])
        for r in failures:
            lines.append(f"- **{r.repo}** [{r.action}]: {r.detail}")

    lines.extend([
        "",
        "---",
        "",
        f"*Generated by tools/fix_branch_protections.py on {now.strftime('%Y-%m-%d')}*",
    ])

    output_file.write_text("\n".join(lines), encoding="utf-8")
    return output_file


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--apply", action="store_true",
        help="Actually apply branch-protection writes (default: dry-run preview).",
    )
    parser.add_argument(
        "--from-audit", type=Path, default=None, metavar="PATH",
        help=(
            "Saved github_protection_audit.py report to take the A01 and A10 FAIL "
            "repos from (default: the newest audit-*.md in docs/audits/github-protection/ "
            "whose modes include audit)."
        ),
    )
    args = parser.parse_args(argv)

    print("=" * 60)
    print("Branch Protection Fix Script")
    if not args.apply:
        print("  [DRY-RUN — pass --apply to mutate]")
    print("=" * 60)

    results: list[FixResult] = []

    try:
        # -------------------------------------------------------------------
        # Targets: the FAIL lines of a saved audit report, dated (#3166)
        # -------------------------------------------------------------------
        report = args.from_audit or find_latest_audit_report(AUDIT_DIR)
        targets = read_audit_targets(report)
        report_date = targets.date.astimezone(UTC)
        age_days = (datetime.now(UTC) - report_date).days
        print(
            f"\nFindings from {report.name}, dated {report_date.strftime('%Y-%m-%d')} "
            f"({age_days} days old)"
        )

        # -------------------------------------------------------------------
        # Phase 1: Branch protection on unprotected repos
        # -------------------------------------------------------------------
        print(f"\nPhase 1: Branch protection on {len(targets.no_protection)} repos...")

        if not args.apply:
            for repo in targets.no_protection:
                branch = get_default_branch(repo)
                full_repo = f"{GITHUB_USER}/{repo}"
                print(f"\n  [{repo}]")
                print(f"    would PUT /repos/{full_repo}/branches/{branch}/protection")
                # The constant the PUT sends, so the preview cannot drift (#3163).
                print(f"    payload: {json.dumps(PROTECTION_PAYLOAD, sort_keys=True)}")
        else:
            with classic_pat_session() as pat:
                for repo in targets.no_protection:
                    # Resolved once, for both the write and the read-back (#3164).
                    branch = get_default_branch(repo)
                    print(f"\n  [{repo}] default branch: {branch}")
                    result = set_branch_protection(repo, branch, pat)
                    results.append(result)
                    status = "OK" if result.success else f"FAIL: {result.detail[:80]}"
                    print(f"    set_branch_protection: {status}")
                    if not result.success:
                        print(
                            f"ERROR: set_branch_protection failed for {result.repo} "
                            f"(HTTP {result.http_status}): {result.detail}",
                            file=sys.stderr,
                        )
                        alert.alert_operator(
                            what=f"set branch protection for {result.repo}",
                            where="tools/fix_branch_protections.py main",
                            cause=f"HTTP {result.http_status}: {result.detail}",
                            consequence="branch protection PUT failed for repository",
                            repo=repo,
                        )

                    if result.success:
                        verify = verify_branch_protection(repo, branch)
                        results.append(verify)
                        vstatus = "OK" if verify.success else f"FAIL: {verify.detail[:80]}"
                        print(f"    verify: {vstatus}")

        # -------------------------------------------------------------------
        # Phase 2: Disable wikis
        # -------------------------------------------------------------------
        print(f"\nPhase 2: Wikis on {len(targets.wiki_content)} repos...")

        if not args.apply:
            for repo in targets.wiki_content:
                full_repo = f"{GITHUB_USER}/{repo}"
                print(f"  would PATCH /repos/{full_repo} {{has_wiki: false}}")
        else:
            with classic_pat_session() as pat:
                for repo in targets.wiki_content:
                    print(f"\n  [{repo}]")
                    result = disable_wiki(repo, pat)
                    results.append(result)
                    status = "OK" if result.success else f"FAIL: {result.detail[:80]}"
                    print(f"    disable_wiki: {status}")
                    if not result.success:
                        print(
                            f"ERROR: disable_wiki failed for {result.repo} "
                            f"(HTTP {result.http_status}): {result.detail}",
                            file=sys.stderr,
                        )
                        alert.alert_operator(
                            what=f"disable wiki for {result.repo}",
                            where="tools/fix_branch_protections.py main",
                            cause=f"HTTP {result.http_status}: {result.detail}",
                            consequence="wiki PATCH failed for repository",
                            repo=repo,
                        )
    except Exception as exc:  # noqa: BLE001
        partial_note = ""
        if args.apply and results:
            report_path = write_report(results, dry_run=False)
            partial_note = f" (partial report saved to {report_path})"
        print(
            f"ERROR: fix_branch_protections aborted mid-batch "
            f"({type(exc).__name__}): {exc}{partial_note}",
            file=sys.stderr,
        )
        alert.alert_operator(
            what="run branch protection fix batch",
            where="tools/fix_branch_protections.py main",
            cause=f"{type(exc).__name__}: {exc}{partial_note}",
            consequence="batch aborted mid-run with exit code 1",
        )
        return 1

    # -----------------------------------------------------------------------
    # Report
    # -----------------------------------------------------------------------
    if args.apply and results:
        report_path = write_report(results, dry_run=False)
        successes = sum(1 for r in results if r.success)
        failures = sum(1 for r in results if not r.success)
        print("\n" + "=" * 60)
        print(f"Done. {successes} succeeded, {failures} failed.")
        print(f"Report saved to: {report_path}")
        print("=" * 60)
        return 1 if failures else 0
    if not args.apply:
        print("\nDry-run complete. Pass --apply to apply the above changes.")
        return 0

    return 0


if __name__ == "__main__":
    sys.exit(main())
