#!/usr/bin/env python3
"""Audit: every site that can end a run, against the gate registry (#2719).

The walker and the registry live in ``assemblyzero.core.gate_registry`` so the
CI gate in ``tests/unit/test_gate_registry.py`` runs the same code this prints.

Usage
-----
    poetry run python tools/audit_halt_sites.py              # per-gate report
    poetry run python tools/audit_halt_sites.py --tsv        # one row per site
    poetry run python tools/audit_halt_sites.py --unregistered
    poetry run python tools/audit_halt_sites.py --check      # CI mode
    poetry run python tools/audit_halt_sites.py --check --strict

``--check`` exits 1 on any walked site no registry row names, or any registry
site the walker cannot find. It is what the unit test calls.

``--strict`` adds the denominator: it also exits 1 when the baseline's
``measured_against`` counts differ from the tree. That check left the PR gate
in #3527, for the reason #3523 gave for the fail-open baseline: it failed any
PR that added a walked file, halt site or not, and two PRs adding files
collided on the same line. Run it on demand, and regenerate with
``--write-baseline`` when it reports drift.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from assemblyzero.core.utf8_console import install as _install_utf8_console

_install_utf8_console()

from assemblyzero.core import alert
from assemblyzero.core.gate_registry import (
    ACTION_HALT,
    EMITS_HEAD_EXEMPTIONS,
    GATE_REGISTRY,
    JUDGES_MODEL_OUTPUT,
    HaltSite,
    WalkCoverage,
    halt_counts,
    mismatched_emits,
    renumberings,
    scan_halt_sites,
    site_to_gate,
    unregistered,
)

BASELINE_PATH = REPO_ROOT / "tests" / "fixtures" / "gate_registry_baseline.json"


def model_output_halt_rows() -> int:
    """Gates that judge the drafter's output and end the run. The maze."""
    return sum(
        1 for g in GATE_REGISTRY
        if g.action == ACTION_HALT and g.judges == JUDGES_MODEL_OUTPUT
    )


def measured(sites: list[HaltSite], coverage: WalkCoverage) -> dict[str, int]:
    """The denominator as the walker sees the tree now."""
    return {
        "files_scanned": coverage.files_scanned,
        "halt_sites": len(sites),
        "gates": len(GATE_REGISTRY),
    }


class _BaselineReadError(RuntimeError):
    """Raised by denominator_drift after alerting so main() exits 1 without double-alerting."""


def denominator_drift(sites: list[HaltSite], coverage: WalkCoverage,
                      path: Path = BASELINE_PATH) -> dict[str, tuple]:
    """Strict mode (#3527). Each count whose baseline value differs from the
    tree, as ``{name: (baseline, live)}``. Empty means the stated denominator
    is true. A missing or unreadable ``measured_against`` block is drift in
    every count, not a pass: a denominator that cannot be read is not one
    that matches."""
    live = measured(sites, coverage)
    try:
        stated = json.loads(path.read_text(encoding="utf-8")).get("measured_against")
    except (OSError, ValueError) as exc:
        cause = f"{path}: {type(exc).__name__}: {exc}"
        print(f"ERROR: cannot read gate-registry baseline {cause}", file=sys.stderr)
        alert.alert_operator(
            what="gate-registry baseline unreadable",
            where="tools/audit_halt_sites.py:denominator_drift",
            cause=cause,
            consequence="strict denominator check aborted",
        )
        raise _BaselineReadError(cause) from exc
    if not isinstance(stated, dict):
        return {name: (None, value) for name, value in live.items()}
    return {
        name: (stated.get(name), value)
        for name, value in live.items()
        if stated.get(name) != value
    }


def write_baseline(sites: list[HaltSite], coverage: WalkCoverage,
                   path: Path = BASELINE_PATH) -> dict:
    """Freeze today's halt-row counts so CI can refuse tomorrow's rise (#2720).

    The counts ride with what they were measured against, so a reader can
    see the denominator without re-running anything. Lower it by hand when
    a gate stops halting; raise it only in a PR that names an operator
    ruling. The block is built by the same ``measured()`` that strict mode
    compares against, so the two cannot count differently.
    """
    payload = {
        "_comment": (
            "The ratchet (#2720). tests/unit/test_gate_registry.py fails when "
            "halt_rows_per_stage rises above this, and when "
            "model_output_halt_rows differs from it in EITHER direction "
            "(#2759). A row that stops halting, or that leaves the "
            "model-output category, lowers the number in the same PR -- so "
            "the denominator is never stale. Raise either only with an "
            "operator ruling named in the row's created_by or justified_by, "
            "in the same PR."
        ),
        "measured_against": measured(sites, coverage),
        "halt_rows_per_stage": halt_counts(),
        "model_output_halt_rows": model_output_halt_rows(),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return payload


def render_tsv(sites: list[HaltSite]) -> str:
    known = site_to_gate()
    rows = ["site\tline\tgate\thead"]
    for site in sites:
        rows.append(
            f"{site.key}\t{site.line}\t{known.get(site.key, '-')}\t"
            f"{site.head[:100]!r}"
        )
    return "\n".join(rows)


def render_report(sites: list[HaltSite], coverage: WalkCoverage) -> str:
    moved, fresh, ghosts = renumberings(sites)
    by_gate: dict[str, int] = defaultdict(int)
    known = site_to_gate()
    for site in sites:
        if site.key in known:
            by_gate[known[site.key]] += 1

    lines = [
        "=" * 78,
        "HALT-SITE AUDIT (#2719)",
        "=" * 78,
        "",
        "Coverage -- counted, not estimated:",
        f"  Files scanned:      {coverage.files_scanned}",
        f"  Functions scanned:  {coverage.functions_scanned}",
        f"  Halt sites found:   {len(sites)}",
        f"  Files that would NOT parse: {len(coverage.files_unparseable)}",
        "",
        f"Registry: {len(GATE_REGISTRY)} gate(s); halt-action rows per stage: "
        + ", ".join(f"{s} {n}" for s, n in halt_counts().items()),
        f"  Renumbered sites (a sibling was retired above them): {len(moved)}",
        f"  Unregistered sites (no row names them): {len(fresh)}",
        f"  Phantom sites (row names, walker cannot find): {len(ghosts)}",
        "",
        f"{'gate':<44} {'stage':<12} {'judges':<18} {'action':<7} sites",
        "-" * 78,
    ]
    for gate in sorted(GATE_REGISTRY, key=lambda g: (g.stage, g.key)):
        lines.append(
            f"{gate.key:<44} {gate.stage:<12} {gate.judges:<18} "
            f"{gate.action:<7} {by_gate.get(gate.key, 0)}"
            + ("  (decided in " + gate.decided_in + ")" if gate.decided_in else "")
        )
    if moved:
        lines += ["", "RENUMBERED -- the same return, at a new index (#2738):"]
        for rename in moved:
            lines.append(f"  {rename.describe()}")
            lines.append(f"    {rename.named}")
            lines.append(f"    -> {rename.found}")
    if fresh:
        lines += ["", "UNREGISTERED -- every one must name a row:"]
        for site in fresh:
            lines.append(f"  {site.key}  line {site.line}  {site.head[:70]!r}")
    if ghosts:
        lines += ["", "PHANTOM -- the row names a site the walker cannot find:"]
        for gate_key, site in ghosts:
            lines.append(f"  {gate_key}: {site}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=REPO_ROOT)
    parser.add_argument("--tsv", action="store_true", help="one row per site")
    parser.add_argument("--unregistered", action="store_true",
                        help="only sites no registry row names")
    parser.add_argument("--check", action="store_true",
                        help="exit 1 on any unregistered or phantom site")
    parser.add_argument("--write-baseline", action="store_true",
                        help="freeze today's halt-row counts for the ratchet")
    parser.add_argument("--strict", action="store_true",
                        help="with --check: also exit 1 when the baseline's "
                             "measured_against counts differ from the tree")
    args = parser.parse_args(argv)
    if args.strict and not args.check:
        parser.error("--strict only applies with --check")

    try:
        sites, coverage = scan_halt_sites(args.root)

        if args.write_baseline:
            payload = write_baseline(sites, coverage)
            print(
                f"Baseline written: halt rows {payload['halt_rows_per_stage']}, "
                f"model-output halt rows {payload['model_output_halt_rows']}"
            )
            print(f"  {BASELINE_PATH.relative_to(REPO_ROOT)}")
            return 0

        if args.check:
            # #2738: separate a renumbering from a real finding BEFORE printing.
            # A site index is positional, so retiring one halt site shifts every
            # later site of the same kind in the same function -- and the two-way
            # check then reports the neighbours while saying nothing about the gate
            # that moved. In #2723 it named four gates that had not been touched.
            moved, fresh, ghosts = renumberings(sites)
            # #2776: a row can name a return that exists and is not its own, which
            # neither direction of the two-way check can see. Compared here so a
            # wrong pairing fails the same command an unregistered site does.
            unpaired = mismatched_emits(sites)
            unparseable = list(coverage.files_unparseable)
            # #3527: the denominator is judged only under --strict. The path is
            # passed here rather than left to the default, so a test can point the
            # module at another baseline.
            drift = (
                denominator_drift(sites, coverage, BASELINE_PATH) if args.strict else {}
            )
            if not fresh and not ghosts and not moved and not unpaired and not drift and not unparseable:
                paired = sum(
                    1 for g in GATE_REGISTRY
                    if len(g.sites) == 1 and g.key not in EMITS_HEAD_EXEMPTIONS
                )
                print(
                    f"PASS -- {coverage.files_scanned} files, {len(sites)} halt "
                    f"sites, every one registered; {len(GATE_REGISTRY)} gates, "
                    f"halt rows: {halt_counts()}; {paired} row(s) paired to their "
                    f"own return, {len(EMITS_HEAD_EXEMPTIONS)} exempt (#2814)"
                    + ("; denominator matches." if args.strict else "")
                )
                return 0
            if drift:
                print(
                    "ERROR: FAIL -- the baseline's measured_against no longer matches the tree:",
                    file=sys.stderr,
                )
                for name, (stated, live) in drift.items():
                    print(f"  {name}: baseline {stated}, tree {live}", file=sys.stderr)
                print(
                    "Regenerate with tools/audit_halt_sites.py --write-baseline.",
                    file=sys.stderr,
                )
                if not fresh and not ghosts and not moved and not unpaired and not unparseable:
                    alert.alert_operator(
                        what="halt-site audit strict denominator drift",
                        where="tools/audit_halt_sites.py:main",
                        cause=", ".join(f"{n}: {s} != {lv}" for n, (s, lv) in drift.items()),
                        consequence="halt-site check failed with exit 1",
                    )
                    return 1
                print(file=sys.stderr)
            parts = []
            if unparseable:
                parts.append(f"{len(unparseable)} unparseable file(s)")
            if unpaired:
                parts.append(f"{len(unpaired)} mispaired row(s)")
            if moved:
                parts.append(f"{len(moved)} renumbered site(s)")
            if fresh:
                parts.append(f"{len(fresh)} unregistered site(s)")
            if ghosts:
                parts.append(f"{len(ghosts)} phantom(s)")
            summary = f"FAIL -- {', '.join(parts)}"
            print(f"ERROR: {summary}", file=sys.stderr)
            for path_str in unparseable:
                print(f"  unparseable: {path_str}", file=sys.stderr)
            if moved:
                print(file=sys.stderr)
                print("RENUMBERED -- the same return, at a new index. A sibling was", file=sys.stderr)
                print("retired above it; remap the row rather than hunting a new gate:", file=sys.stderr)
                for rename in moved:
                    print(f"  {rename.describe()}", file=sys.stderr)
                    print(f"    {rename.named}", file=sys.stderr)
                    print(f"    -> {rename.found}", file=sys.stderr)
            for gate_key, emits, head in unpaired:
                print(f"  mispaired: {gate_key} claims {emits!r}", file=sys.stderr)
                print(f"    but its only site's head is {head[:70]!r}", file=sys.stderr)
            for site in fresh:
                print(f"  unregistered: {site.key}  line {site.line}  {site.head[:70]!r}", file=sys.stderr)
            for gate_key, site in ghosts:
                print(f"  phantom: {gate_key} names {site}", file=sys.stderr)
            print(file=sys.stderr)
            if fresh or ghosts:
                print("Add the site to a GATE_REGISTRY row (or a new row with its issue", file=sys.stderr)
                print("and the run that justified it); a halt-action row also moves the", file=sys.stderr)
                print("ratchet baseline. Remove a stale site key from its row.", file=sys.stderr)
            alert.alert_operator(
                what="halt-site registry check failed",
                where="tools/audit_halt_sites.py:main",
                cause=summary,
                consequence="halt-site check failed with exit 1",
            )
            return 1

        if args.unregistered:
            print(render_tsv(unregistered(sites)))
            return 0
        if args.tsv:
            print(render_tsv(sites))
            return 0
        print(render_report(sites, coverage))
        return 0
    except _BaselineReadError:
        return 1
    except Exception as exc:  # noqa: BLE001
        cause = f"{type(exc).__name__}: {exc}"
        print(f"ERROR: halt-site audit failed: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="halt-site audit failed",
            where="tools/audit_halt_sites.py:main",
            cause=cause,
            consequence="halt-site audit aborted with exit 1",
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
