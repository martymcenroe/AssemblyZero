"""Harvest framework idioms the spec reviewer dictates, for the #2397 contract.

Read-only. Scans a target repo's readiness verdicts for call expressions the
reviewer names in backticks, and reports which ones the gate-agreement corpus
(tests/fixtures/reviewer_idioms/framework_idioms.py) does not yet cover.

WHY THIS EXISTS RATHER THAN READING A PROMPT
--------------------------------------------
#2397 proposed sourcing the corpus from the reviewer's prompt "where it
enumerates" the idioms. It does not enumerate them. Neither review_spec.py nor
generate_spec.py names a single one — the reviewer is a general model applying
its own knowledge of pytest best practice, so the population is not derivable
from our code. The only honest source is what the reviewer has actually said,
which is on disk in the lineage.

WHAT IT CANNOT DO
-----------------
It cannot tell a framework idiom from a repo-owned one. `apply_exit_write()` and
`request.config.getoption(...)` are the same shape to a regex, and only the
first is the target repo's business. Output is a triage list for a human, not an
auto-updater. Nothing is written.

Usage:
    poetry run python tools/harvest_reviewer_idioms.py --repo /c/.../boostgauge
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from assemblyzero.core import alert

#: A backticked call expression: `receiver.method(args)` or `func(args)`.
_IDIOM_RE = re.compile(r"`([a-zA-Z_][a-zA-Z0-9_.]*\([^`]*\))`")

_CORPUS = (
    Path(__file__).parent.parent
    / "tests" / "fixtures" / "reviewer_idioms" / "framework_idioms.py"
)


def _corpus_text() -> str:
    if not _CORPUS.exists():
        alert.alert_operator(
            what="load reviewer idiom gate-agreement corpus",
            where="tools/harvest_reviewer_idioms.py _corpus_text",
            cause=f"corpus file not found: {_CORPUS}",
            consequence="cannot distinguish covered vs uncovered idioms; harvesting aborted",
        )
        raise FileNotFoundError(f"corpus not found: {_CORPUS}")
    return _CORPUS.read_text(encoding="utf-8")


def _call_key(idiom: str) -> str:
    """`request.config.getoption("--x", False)` -> `request.config.getoption(`."""
    return idiom.split("(", 1)[0] + "("


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", required=True, help="Target repo root")
    ap.add_argument(
        "--all",
        action="store_true",
        help="List every harvested idiom, not just uncovered ones",
    )
    args = ap.parse_args(argv)

    repo = Path(args.repo)
    lineage = repo / "docs" / "lineage"
    if not lineage.is_dir():
        print(f"ERROR: no lineage directory under {repo}", file=sys.stderr)
        alert.alert_operator(
            what="locate lineage directory for idiom harvest",
            where="tools/harvest_reviewer_idioms.py main",
            cause=f"lineage directory not found: {lineage}",
            consequence="idiom harvesting aborted with exit code 2",
            repo=str(repo),
        )
        return 2

    verdicts = sorted(lineage.rglob("*readiness-verdict*.md"))
    if not verdicts:
        print(f"ERROR: no readiness verdicts under {lineage}", file=sys.stderr)
        alert.alert_operator(
            what="find readiness verdicts for idiom harvest",
            where="tools/harvest_reviewer_idioms.py main",
            cause=f"no readiness verdicts found under {lineage}",
            consequence="idiom harvesting aborted with exit code 2",
            repo=str(repo),
        )
        return 2

    corpus = _corpus_text()
    found: dict[str, set[str]] = {}
    for verdict in verdicts:
        try:
            text = verdict.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            alert.alert_operator(
                what=f"read readiness verdict {verdict}",
                where="tools/harvest_reviewer_idioms.py main",
                cause=f"OSError: {exc}",
                consequence="idiom harvesting aborted rather than reporting partial coverage",
                repo=str(repo),
            )
            raise RuntimeError(
                f"Failed to read readiness verdict {verdict}: {exc}"
            ) from exc
        for m in _IDIOM_RE.finditer(text):
            idiom = m.group(1)
            found.setdefault(idiom, set()).add(
                str(verdict.relative_to(repo)).replace("\\", "/")
            )

    covered, uncovered = [], []
    for idiom in sorted(found):
        (covered if _call_key(idiom) in corpus else uncovered).append(idiom)

    print(f"verdicts scanned : {len(verdicts)}")
    print(f"idioms harvested : {len(found)}")
    print(f"covered by corpus: {len(covered)}")
    print(f"NOT covered      : {len(uncovered)}")

    if args.all and covered:
        print("\n-- covered --")
        for idiom in covered:
            print(f"  {idiom}")

    if uncovered:
        print("\n-- candidates for triage --")
        print("   (a repo-owned call belongs here and needs no action; a")
        print("    FRAMEWORK call does not, and is a deadlock waiting to happen)")
        for idiom in uncovered:
            sources = sorted(found[idiom])
            print(f"  {idiom}")
            print(f"      seen in: {sources[0]}"
                  + (f" (+{len(sources) - 1} more)" if len(sources) > 1 else ""))

    return 0


def _cli_entry(argv: list[str] | None = None) -> int:
    """Entry-point wrapper that alerts the operator on unhandled exceptions."""
    try:
        return main(argv)
    except Exception as exc:  # noqa: BLE001
        print(
            f"ERROR: Unhandled exception in harvest_reviewer_idioms: "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        alert.alert_operator(
            what="harvest reviewer idioms CLI",
            where="tools/harvest_reviewer_idioms.py _cli_entry",
            cause=f"{type(exc).__name__}: {exc}",
            consequence="idiom harvesting aborted with exit code 1",
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(_cli_entry())
