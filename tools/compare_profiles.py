"""Compare model profiles over the rolls a target repo has recorded (#3566).

boostgauge is the bench (#3562): its rolls are idempotent (standard 0027), so
the same issues rolled under two profiles differ only in the models. This tool
reads what the rolls wrote and prints one table, one row per profile:

    python tools/compare_profiles.py --repo ../boostgauge [--profiles gemini,claude]

Sources, all under the target repo, all written by the pipeline itself:

- ``data/speedrun/telemetry/run-records.jsonl`` (the convergence record): the
  stages and nodes each run entered and how it ended. Every row names the
  profile it ran under (#3565).
- every ``calls.jsonl`` under ``docs/`` and ``data/`` (#2731): one row per model
  call, naming its profile, seat and resolved model (#3565), with the response
  the review verdicts are read from.

Columns:

| Column | How it is counted |
|---|---|
| runs | distinct run tags |
| issues rolled | distinct issue numbers in those run tags |
| issues landed | issues with a `run.terminal` whose outcome is `passed` |
| verdicts | review-seat calls whose JSON response says APPROVED / BLOCKED |
| revisions | per stage, the mean over runs of (drafter-seat calls - 1): `requirements.draft` for lld, `spec.draft` for spec, and `impl.test_plan.revise` calls for impl |
| calls per seat | calls.jsonl rows per seat |
| wall time per stage | mean seconds from a `stage.enter` to the next one (or the run's end) |
| failures by node | `run.terminal` rows with outcome `failed`, by furthest node |
| answer key | how many of the issues rolled appear in the answer-key audit (`docs/audits/0907-...` in this repository); that audit scores gates against the shipped code and defines no score for a roll, so only its coverage is reported |

The table is written as Markdown to ``<repo>/data/speedrun/comparisons/<timestamp>.md``.
Nothing here calls a model or changes the target repo beyond that one file.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

AZ_ROOT = Path(__file__).resolve().parents[1]
if str(AZ_ROOT) not in sys.path:
    sys.path.insert(0, str(AZ_ROOT))

from assemblyzero.core import alert

ANSWER_KEY = AZ_ROOT / "docs" / "audits" / "0907-answer-key-audit-boostgauge-2026-09-03.md"
COMPARISONS = Path("data") / "speedrun" / "comparisons"
CALL_ROOTS = ("docs", "data")

#: The drafter seat whose calls count a stage's revisions.
REVISION_SEATS = {
    "lld": ("requirements.draft", 1),
    "spec": ("spec.draft", 1),
    "impl": ("impl.test_plan.revise", 0),
}

COLUMNS = (
    "profile", "runs", "issues rolled", "issues landed", "verdicts",
    "revisions", "calls per seat", "wall time per stage", "failures by node",
    "answer key",
)


@dataclass
class ProfileStats:
    runs: set[str] = field(default_factory=set)
    issues: set[int] = field(default_factory=set)
    landed: set[int] = field(default_factory=set)
    approved: int = 0
    blocked: int = 0
    other_verdicts: int = 0
    seat_calls: Counter = field(default_factory=Counter)
    drafter_calls: dict[str, Counter] = field(default_factory=lambda: defaultdict(Counter))
    stage_seconds: dict[str, list[float]] = field(default_factory=lambda: defaultdict(list))
    failures: Counter = field(default_factory=Counter)
    earliest_ts: datetime | None = None
    latest_ts: datetime | None = None

    def record_ts(self, ts: datetime) -> None:
        if self.earliest_ts is None or ts < self.earliest_ts:
            self.earliest_ts = ts
        if self.latest_ts is None or ts > self.latest_ts:
            self.latest_ts = ts


def issue_of(run_tag: str) -> int | None:
    """``run-issue4-021938`` -> 4. None for a tag that names no issue."""
    for part in (run_tag or "").split("-"):
        if part.startswith("issue") and part[5:].isdigit():
            return int(part[5:])
    return None


def _read_jsonl(path: Path) -> list[dict]:
    """Read a JSONL file strictly; raise on missing/unreadable file or corrupt line (#4035)."""
    rows: list[dict] = []
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise RuntimeError(f"cannot read JSONL file {path}: {type(exc).__name__}: {exc}") from exc
    for lineno, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError as exc:
            raise ValueError(f"malformed JSONL at {path}:{lineno}: {exc}") from exc
        if not isinstance(row, dict):
            raise TypeError(f"non-object JSONL row at {path}:{lineno}: {type(row).__name__}")
        rows.append(row)
    return rows


def _ts(value: str) -> datetime:
    """Parse UTC timestamp; raise ValueError on unparseable value (#4035)."""
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError) as exc:
        raise ValueError(f"unparseable timestamp {value!r}") from exc


def _parse_since(value: str) -> datetime:
    """Parse `--since` cutoff as naive UTC datetime (#4220).

    Accepts `YYYY-MM-DD`, `YYYY-MM-DDTHH:MM:SSZ`, or `YYYY-MM-DDTHH:MM:SS`.
    """
    text = (value or "").strip()
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    raise ValueError(
        f"unparseable --since date {value!r}; expected YYYY-MM-DD or YYYY-MM-DDTHH:MM:SSZ"
    )


def _verdict(response: str, *, context: str = "") -> str:
    """Extract uppercase review verdict from JSON response; log ERROR if not JSON (#4035)."""
    try:
        parsed = json.loads(response or "")
    except ValueError as exc:
        loc = f" ({context})" if context else ""
        print(f"ERROR: review response is not valid JSON{loc}: {exc}", file=sys.stderr)
        return ""
    return str(parsed.get("verdict", "")).upper() if isinstance(parsed, dict) else ""


def answer_key_issues(path: Path = ANSWER_KEY) -> set[int]:
    """Issue numbers the answer-key audit's verdict table names; raises if unreadable (#4035)."""
    issues: set[int] = set()
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise RuntimeError(f"cannot read answer-key audit {path}: {type(exc).__name__}: {exc}") from exc
    for line in text.splitlines():
        cells = [c.strip() for c in line.split("|")]
        if len(cells) > 2 and cells[1].startswith("#") and cells[1][1:].isdigit():
            issues.add(int(cells[1][1:]))
    return issues


def _call_issue(row: dict, path: Path) -> int | None:
    """Issue number for a `calls.jsonl` row: run_tag, explicit issue, or path."""
    run_tag = str(row.get("run_tag", ""))
    issue = issue_of(run_tag)
    if issue is not None:
        return issue
    raw_issue = row.get("issue")
    if isinstance(raw_issue, int) and not isinstance(raw_issue, bool):
        return raw_issue
    return issue_of(str(path.parent))


def collect(
    repo: Path,
    *,
    issues: set[int] | None = None,
    since: datetime | None = None,
) -> dict[str, ProfileStats]:
    """Every profile's numbers, from the repo's own records.

    When `issues` and/or `since` are provided (#4220), only matching runs and
    call records are counted.
    """
    from assemblyzero.speedrun.convergence import records_path

    stats: dict[str, ProfileStats] = defaultdict(ProfileStats)
    kept_run_tags: set[str] = set()
    excluded_run_tags: set[str] = set()

    by_run: dict[str, list[dict]] = defaultdict(list)
    for row in _read_jsonl(records_path(repo)):
        by_run[str(row.get("run_tag", ""))].append(row)

    for run_tag, rows in by_run.items():
        issue = issue_of(run_tag)
        rows = sorted(rows, key=lambda r: str(r.get("ts", "")))
        parsed_ts = [_ts(str(r.get("ts", ""))) for r in rows]
        run_start = parsed_ts[0]
        run_end = parsed_ts[-1]

        if issues is not None and issue not in issues:
            if run_tag:
                excluded_run_tags.add(run_tag)
            continue
        if since is not None and run_start < since:
            if run_tag:
                excluded_run_tags.add(run_tag)
            continue

        if run_tag:
            kept_run_tags.add(run_tag)
        profile = next((str(r["profile"]) for r in rows if r.get("profile")), "(unrecorded)")
        s = stats[profile]
        s.runs.add(run_tag or "(untagged)")
        if issue is not None:
            s.issues.add(issue)
        s.record_ts(run_start)
        s.record_ts(run_end)
        enters = [r for r in rows if r.get("event") == "stage.enter"]
        end = run_end
        for i, row in enumerate(enters):
            start = _ts(str(row.get("ts", "")))
            stop = _ts(str(enters[i + 1].get("ts", ""))) if i + 1 < len(enters) else end
            if start and stop:
                s.stage_seconds[str(row.get("stage", ""))].append((stop - start).total_seconds())
        for row in rows:
            if row.get("event") != "run.terminal":
                continue
            if row.get("outcome") == "passed" and issue is not None:
                s.landed.add(issue)
            elif row.get("outcome") == "failed":
                s.failures[str(row.get("furthest_node") or row.get("furthest_stage") or "?")] += 1

    for top in CALL_ROOTS:
        base = repo / top
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("calls.jsonl")):
            file_mtime: datetime | None = None
            for lineno, row in enumerate(_read_jsonl(path), 1):
                raw_run_tag = str(row.get("run_tag", ""))
                call_issue = _call_issue(row, path)
                if issues is not None and call_issue not in issues:
                    continue
                raw_ts = row.get("ts")
                call_ts = _ts(str(raw_ts)) if raw_ts else None
                if since is not None:
                    if call_ts is not None:
                        if call_ts < since:
                            continue
                    elif raw_run_tag in excluded_run_tags:
                        continue
                    elif raw_run_tag not in kept_run_tags:
                        if file_mtime is None:
                            file_mtime = datetime.fromtimestamp(
                                path.stat().st_mtime, tz=UTC
                            ).replace(tzinfo=None)
                        if file_mtime < since:
                            continue

                profile = str(row.get("profile") or "(unrecorded)")
                s = stats[profile]
                if call_issue is not None:
                    s.issues.add(call_issue)
                if call_ts is not None:
                    s.record_ts(call_ts)
                seat = str(row.get("seat") or "(no seat)")
                s.seat_calls[seat] += 1
                run_tag = raw_run_tag or str(path.parent)
                s.drafter_calls[seat][run_tag] += 1
                if seat.endswith(".review"):
                    verdict = _verdict(
                        str(row.get("response", "")),
                        context=f"{path}:row {lineno} seat={seat} run_tag={run_tag}",
                    )
                    if verdict == "APPROVED":
                        s.approved += 1
                    elif verdict == "BLOCKED":
                        s.blocked += 1
                    else:
                        s.other_verdicts += 1
    return dict(stats)


def _revisions(s: ProfileStats) -> str:
    parts = []
    for stage, (seat, first_is_draft) in REVISION_SEATS.items():
        per_run = list(s.drafter_calls.get(seat, {}).values())
        if not per_run:
            parts.append(f"{stage} -")
            continue
        mean = sum(max(n - first_is_draft, 0) for n in per_run) / len(per_run)
        parts.append(f"{stage} {mean:.1f}")
    return " / ".join(parts)


def _counter(counter: Counter) -> str:
    return ", ".join(f"{k} {v}" for k, v in sorted(counter.items())) or "-"


def row_for(profile: str, s: ProfileStats, key: set[int]) -> list[str]:
    stage_times = {
        stage: sum(values) / len(values) for stage, values in s.stage_seconds.items() if values
    }
    verdicts = f"APPROVED {s.approved} / BLOCKED {s.blocked}"
    if s.other_verdicts:
        verdicts += f" / unparsed {s.other_verdicts}"
    covered = len(s.issues & key)
    return [
        profile,
        str(len(s.runs)),
        str(len(s.issues)),
        str(len(s.landed)),
        verdicts,
        _revisions(s),
        _counter(s.seat_calls),
        ", ".join(f"{k} {v:.0f}s" for k, v in sorted(stage_times.items())) or "-",
        _counter(s.failures),
        f"{covered} of {len(s.issues)} issues in the key",
    ]


def render(stats: dict[str, ProfileStats], profiles: list[str] | None, key: set[int]) -> str:
    names = profiles or sorted(stats)
    lines = [
        "| " + " | ".join(COLUMNS) + " |",
        "|" + "---|" * len(COLUMNS),
    ]
    for name in names:
        cells = row_for(name, stats.get(name, ProfileStats()), key)
        lines.append("| " + " | ".join(c.replace("|", "/") for c in cells) + " |")
    return "\n".join(lines) + "\n"


def format_scope(
    stats: dict[str, ProfileStats],
    profiles: list[str] | None,
    issue_filter: set[int] | None,
    since_raw: str,
) -> str:
    """Describe which issues and dates this comparison counted (#4220 R2)."""
    selected = (
        [stats[p] for p in profiles if p in stats]
        if profiles is not None
        else list(stats.values())
    )
    counted_issues = sorted({i for s in selected for i in s.issues})
    if issue_filter is not None:
        requested = ", ".join(f"#{n}" for n in sorted(issue_filter))
        if counted_issues:
            matched = ", ".join(f"#{n}" for n in counted_issues)
            issue_line = f"- Issues counted: {matched} (filter: --issue {requested})"
        else:
            issue_line = f"- Issues counted: none matched (filter: --issue {requested})"
    elif counted_issues:
        matched = ", ".join(f"#{n}" for n in counted_issues)
        issue_line = f"- Issues counted: all ({matched})"
    else:
        issue_line = "- Issues counted: all (none recorded)"

    earliest = min((s.earliest_ts for s in selected if s.earliest_ts is not None), default=None)
    latest = max((s.latest_ts for s in selected if s.latest_ts is not None), default=None)
    if earliest is not None and latest is not None:
        span = (
            f"{earliest.strftime('%Y-%m-%dT%H:%M:%SZ')} .. "
            f"{latest.strftime('%Y-%m-%dT%H:%M:%SZ')}"
        )
        if since_raw:
            date_line = f"- Dates counted: since {since_raw} ({span})"
        else:
            date_line = f"- Dates counted: all ({span})"
    elif since_raw:
        date_line = f"- Dates counted: since {since_raw} (no timestamped runs matched)"
    else:
        date_line = "- Dates counted: all (no timestamped runs recorded)"

    return f"{issue_line}\n{date_line}\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Compare model profiles over a target repo's recorded rolls (#3566)."
    )
    parser.add_argument("--repo", required=True, help="Target repo root (the bench, e.g. boostgauge)")
    parser.add_argument(
        "--profiles", default="",
        help="Comma-separated profile names, in row order. Default: every profile recorded",
    )
    parser.add_argument(
        "--issue", action="append", type=int, default=[], metavar="N",
        help="Only count runs for issue N (repeatable). Default: all issues (#4220)",
    )
    parser.add_argument(
        "--since", default="", metavar="DATE",
        help="Only count runs on or after UTC DATE (YYYY-MM-DD or YYYY-MM-DDTHH:MM:SSZ). Default: all dates (#4220)",
    )
    parser.add_argument(
        "--out", default="",
        help=f"Where to write the Markdown. Default: <repo>/{COMPARISONS.as_posix()}/<timestamp>.md",
    )
    args = parser.parse_args(argv)

    try:
        repo = Path(args.repo).resolve()
        profiles = [p.strip() for p in args.profiles.split(",") if p.strip()] or None
        issue_filter = set(args.issue) if args.issue else None
        since_raw = args.since.strip()
        since_dt = _parse_since(since_raw) if since_raw else None
        stats = collect(repo, issues=issue_filter, since=since_dt)
        table = render(stats, profiles, answer_key_issues())
        scope = format_scope(stats, profiles, issue_filter, since_raw)

        header = (
            f"# Profile comparison: {repo.name}\n\n"
            f"Generated {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} by "
            "`tools/compare_profiles.py` from the repo's convergence records and "
            "`calls.jsonl` files.\n\n"
            f"{scope}\n"
        )
        out = Path(args.out) if args.out else repo / COMPARISONS / (
            datetime.now().strftime("%Y-%m-%dT%H-%M-%S") + ".md"
        )
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(header + table, encoding="utf-8")
        print(scope)
        print(table, end="")
        print(f"\nwritten: {out}")
        return 0
    except Exception as exc:  # noqa: BLE001
        cause = f"{type(exc).__name__}: {exc}"
        print(f"ERROR: compare_profiles failed: {cause}", file=sys.stderr)
        alert.alert_operator(
            what="compare_profiles failed",
            where="tools/compare_profiles.py:main",
            cause=cause,
            consequence="profile comparison aborted with exit 1",
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
