#!/usr/bin/env python3
"""Fleet backfill: ensure canonical GitHub labels (implementation, lld) exist on every AZ-managed repo.

`tools/new_repo.py` creates two canonical labels on newly bootstrapped
repos via `create_canonical_labels()` since #1061. Repos that predate that
change don't have these labels, so the metrics_aggregator's
"in-implementation" classifier (which filters on the `implementation` label)
reports partial/inconsistent counts across the fleet.

This script enumerates martymcenroe-owned repos and applies the canonical
label set using `gh label create --force` (idempotent — updates color and
description on existing labels rather than failing).

Single source of truth:
    Imports `_CANONICAL_LABELS` from `new_repo.py` directly. If that
    constant changes, this backfill picks it up.

Auth:
    Fine-grained PAT sufficient. `gh label create` only needs "Issues: write".

Usage:
    poetry run python tools/backfill_canonical_labels.py            # dry-run, all repos
    poetry run python tools/backfill_canonical_labels.py --apply    # apply across fleet
    poetry run python tools/backfill_canonical_labels.py --repos A,B  # limit scope

Issue: #1213 | Carryover from: #1061
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (str(_REPO_ROOT), str(Path(__file__).resolve().parent)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from new_repo import _CANONICAL_LABELS

from assemblyzero.core import alert

GITHUB_USER = "martymcenroe"
ISSUE_NUMBER = 1213
FLEET_REPO_LIMIT = 200  # well above current ~62 repos


@dataclass
class RepoResult:
    repo: str
    created: int = 0
    updated: int = 0
    failed: list[str] = field(default_factory=list)
    error: str = ""


def run(cmd: list[str], check: bool = False) -> subprocess.CompletedProcess:
    """Run a subprocess; capture text output; default check=False."""
    return subprocess.run(
        cmd, capture_output=True, text=True, check=check, timeout=60,
    )


def list_fleet_repos() -> list[str]:
    """Enumerate non-archived, non-fork repos owned by GITHUB_USER.

    Raises RuntimeError on gh error or limit truncation, ValueError on invalid JSON (#4663).
    """
    r = run([
        "gh", "repo", "list", GITHUB_USER,
        "--limit", str(FLEET_REPO_LIMIT),
        "--no-archived",
        "--source",  # exclude forks
        "--json", "name",
    ])
    if r.returncode != 0:
        raise RuntimeError(
            f"gh repo list failed (exit {r.returncode}): {(r.stderr or '').strip()[:200]}"
        )
    try:
        data = json.loads(r.stdout or "[]")
    except json.JSONDecodeError as e:
        raise ValueError(f"gh repo list output is not valid JSON: {e}") from e
    if len(data) >= FLEET_REPO_LIMIT:
        raise RuntimeError(
            f"gh repo list returned {len(data)} repos, hitting limit {FLEET_REPO_LIMIT}; "
            "fleet list would be silently truncated"
        )
    return sorted(item["name"] for item in data)


def get_existing_labels(repo: str) -> dict[str, dict]:
    """Return {label_name: {color, description}} for the repo; raises on error (#4663)."""
    r = run([
        "gh", "label", "list",
        "--repo", f"{GITHUB_USER}/{repo}",
        "--limit", "200",
        "--json", "name,color,description",
    ])
    if r.returncode != 0:
        raise RuntimeError(
            f"gh label list failed for {repo} (exit {r.returncode}): {(r.stderr or '').strip()[:200]}"
        )
    try:
        labels = json.loads(r.stdout or "[]")
    except json.JSONDecodeError as e:
        raise ValueError(f"gh label list output for {repo} is not valid JSON: {e}") from e
    return {
        label["name"]: {
            "color": label.get("color", ""),
            "description": label.get("description", ""),
        }
        for label in labels
    }


def label_state(
    existing: dict[str, dict], name: str, color: str, description: str,
) -> str:
    """Classify what `gh label create --force` would do.

    Returns 'create' (label absent), 'update' (label present but drifted),
    or 'noop' (label present and matches canonical).
    """
    if name not in existing:
        return "create"
    current = existing[name]
    if (
        current.get("color", "").lower() == color.lower()
        and (current.get("description") or "") == description
    ):
        return "noop"
    return "update"


def apply_label(repo: str, name: str, color: str, description: str) -> tuple[bool, str]:
    """Run `gh label create --force` for a single label. Returns (ok, error)."""
    r = run([
        "gh", "label", "create", name,
        "--color", color,
        "--description", description,
        "--force",
        "--repo", f"{GITHUB_USER}/{repo}",
    ])
    if r.returncode != 0:
        return False, (r.stderr or "").strip()[:200]
    return True, ""


def process_repo(repo: str, dry_run: bool) -> RepoResult:
    """Classify (and optionally apply) canonical labels on one repo."""
    try:
        existing = get_existing_labels(repo)
    except (RuntimeError, ValueError) as exc:
        cause = f"could not list existing labels for {repo}: {exc}"
        print(f"ERROR: {cause}", file=sys.stderr)
        return RepoResult(repo, error=cause)
    result = RepoResult(repo)
    for name, color, description in _CANONICAL_LABELS:
        state = label_state(existing, name, color, description)
        if state == "noop":
            continue
        if dry_run:
            if state == "create":
                result.created += 1
            else:
                result.updated += 1
            continue
        ok, err = apply_label(repo, name, color, description)
        if not ok:
            cause = f"{name}: {err}"
            print(f"ERROR: {repo}: gh label create failed for {cause}", file=sys.stderr)
            result.failed.append(cause)
        elif state == "create":
            result.created += 1
        else:
            result.updated += 1
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.strip().split("\n")[0])
    parser.add_argument("--apply", action="store_true",
                        help="Actually create/update labels. Default is dry-run.")
    parser.add_argument("--repos",
                        help="Comma-separated repo names to limit scope. "
                             "Default: all non-archived, non-fork repos owned "
                             f"by {GITHUB_USER}.")
    args = parser.parse_args(argv)

    try:
        if args.repos:
            targets = [r.strip() for r in args.repos.split(",") if r.strip()]
        else:
            targets = list_fleet_repos()
            if not targets:
                cause = "No repos enumerated from gh repo list. Check gh auth."
                print(f"ERROR: {cause}", file=sys.stderr)
                alert.alert_operator(
                    what="backfill_canonical_labels found zero repos",
                    where="tools/backfill_canonical_labels.py:main",
                    cause=cause,
                    consequence="backfill aborted with exit 1",
                )
                return 1

        mode = "APPLY" if args.apply else "DRY-RUN"
        print(f"Mode: {mode}")
        print(f"Canonical labels: {[n for n, _, _ in _CANONICAL_LABELS]}")
        print(f"Targets: {len(targets)} repo(s)")
        print()

        results: list[RepoResult] = []
        for repo in targets:
            print(f"--- {repo} ---")
            result = process_repo(repo, dry_run=not args.apply)
            results.append(result)
            if result.error:
                print(f"ERROR: {repo}: {result.error}", file=sys.stderr)
                continue
            if result.failed:
                for f in result.failed:
                    print(f"ERROR: {repo}: FAILED: {f}", file=sys.stderr)
            total_changes = result.created + result.updated
            if total_changes == 0 and not result.failed:
                print("  noop (all canonical labels already present and matching)")
            else:
                parts = []
                if result.created:
                    parts.append(f"create={result.created}")
                if result.updated:
                    parts.append(f"update={result.updated}")
                if result.failed:
                    parts.append(f"failed={len(result.failed)}")
                verb = "would " if not args.apply else ""
                print(f"  {verb}{', '.join(parts)}")

        print()
        print("=" * 60)
        print("SUMMARY")
        print("=" * 60)
        total_created = sum(r.created for r in results)
        total_updated = sum(r.updated for r in results)
        total_failed = sum(len(r.failed) for r in results)
        total_errors = sum(1 for r in results if r.error)
        print(f"  Repos processed: {len(results)}")
        print(f"  Labels {'would be ' if not args.apply else ''}created: {total_created}")
        print(f"  Labels {'would be ' if not args.apply else ''}updated: {total_updated}")
        print(f"  Label apply failures: {total_failed}")
        print(f"  Repo errors: {total_errors}")
        if not args.apply and (total_created + total_updated) > 0:
            print("\nRe-run with --apply to actually create/update labels.")
        if total_failed or total_errors:
            causes = [
                f"{r.repo}: {r.error or '; '.join(r.failed)}"
                for r in results
                if r.error or r.failed
            ]
            alert.alert_operator(
                what="backfill_canonical_labels encountered errors",
                where="tools/backfill_canonical_labels.py:main",
                cause="; ".join(causes[:10]),
                consequence="backfill exited 2",
            )
            return 2
        return 0
    except Exception as exc:  # noqa: BLE001
        cause = f"{type(exc).__name__}: {exc}"
        print(f"ERROR: backfill_canonical_labels failed: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="backfill_canonical_labels failed",
            where="tools/backfill_canonical_labels.py:main",
            cause=cause,
            consequence="backfill aborted with exit 1",
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
