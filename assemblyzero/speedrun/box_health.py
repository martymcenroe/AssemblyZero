"""Detect a degraded dev box before a roll spends anything (#1920).

2026-07-29, roughly 14:30-15:15 Central: the box degraded. pytest died
mid-suite, then stopped completing at all; local verification of a PR was
impossible and CI had to be declared the authoritative gate. By 20:30 it was
healthy again (bounds suite 22/22 in 0.93s). Cause unknown.

A roll launched onto a sick box wastes hours AND poisons the evidence, because
every failure then looks like a target-repo problem.

## Design decisions

**The canary runs a real test suite in a real subprocess.** What actually broke
on 2026-07-29 was pytest failing to complete, so an in-process arithmetic
workload would have sailed through the exact episode this exists to catch. The
canary spends a subprocess spawn deliberately.

**Unknown is not healthy.** A metric that cannot be read aborts the roll. An
unreadable box is precisely the case this gate exists for, and treating a failed
read as a pass would make the gate silently absent exactly when the machine is
sickest.

**A missing baseline never blocks.** The first healthy run records a nominal and
proceeds. A gate that refuses to run until someone hand-seeds a number would be
removed within a week.

**Nominal is a rolling median, not the last value or the best value.** One lucky
run must not tighten the threshold onto a machine that cannot meet it again, and
one slow run must not loosen it forever. The median over a small window tracks
the machine.

**A slow first run earns a retry, not a refusal (#2141).** The canary times a
whole fresh interpreter launch, so the first run after days away pays cold
disk caches and AV rescans -- a one-time startup toll indistinguishable from
load in a single sample, and unlearnable by a nominal fed only passing (warm)
runs. Cold is paid once; load is not: a second run fast means healthy, a
second run slow means degraded. Only warm samples feed the nominal.

**psutil is read directly here.** An earlier phrasing of this work said to
dogfood the boostgauge collector; that is not buildable today -- the collector
exists only on integration branches, is absent from boostgauge main, and is not
installed in this environment. Swapping to it is follow-up work for after
boostgauge ships as an installable package.
"""

from __future__ import annotations

import json
import logging
import statistics
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from assemblyzero.core.alert import alert_operator

logger = logging.getLogger(__name__)

#: A hung canary must abort rather than hang the launcher, whatever the nominal.
CANARY_CEILING_SECONDS = 120

#: "This is a fault, not patience" -- the same multiplier used by the other
#: watchdogs in this pipeline.
CANARY_MULTIPLIER = 3

#: Above this, a launch refuses: a roll on a starved box makes every failure
#: look like the code's fault.
#:
#: Operator ruling 2026-08-15 (#2296), raising it from 90.0. Deliberately NOT
#: tunable and NOT derived from a measured baseline, both of which were on the
#: table. The failure being avoided is an interrupted launch, and a ceiling the
#: operator can predict is worth more than one that adapts -- a moving ceiling
#: makes "will this launch start" unanswerable in advance, which is the
#: question the number exists to answer.
#:
#: The gate itself was never in question. Both recorded firings were accurate:
#: 96.1% on 2026-08-13, and the check passed six seconds later once the
#: operator closed some browser windows. This narrows the band it refuses in;
#: it does not remove it. Recorded in runbook 0952 beside the preflight's other
#: refusals, so the next operator learns it from the runbook rather than from a
#: traceback.
MEMORY_ABORT_PERCENT = 94.0
ROLLING_WINDOW = 5
HEALTH_FILENAME = "box-health.json"

DEFAULT_CANARY = (
    "tests/canary/test_box_canary.py",
)


@dataclass
class Metric:
    name: str            # plain English, shown to the operator
    value: float | None
    nominal: float | None = None
    unit: str = ""
    ok: bool = True
    detail: str = ""


@dataclass
class BoxHealth:
    ok: bool
    metrics: list[Metric] = field(default_factory=list)
    message: str = ""

    @property
    def failures(self) -> list[Metric]:
        return [m for m in self.metrics if not m.ok]


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------


def health_file(log_dir: Path | str) -> Path:
    return Path(log_dir) / HEALTH_FILENAME


def read_samples(log_dir: Path | str) -> list[float]:
    path = health_file(log_dir)
    if not path.exists():
        return []
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        cause = f"could not read box-health baseline {path}: {type(exc).__name__}: {exc}"
        logger.error("%s", cause)
        alert_operator(
            what="box-health baseline file could not be read",
            where="assemblyzero/speedrun/box_health.py:read_samples",
            cause=cause,
            consequence="raising exception; refusing to overwrite unreadable baseline",
        )
        raise
    try:
        data = json.loads(raw)
    except ValueError as exc:
        cause = f"corrupt JSON in box-health baseline {path}: {exc}"
        logger.error("%s", cause)
        alert_operator(
            what="box-health baseline file is corrupt JSON",
            where="assemblyzero/speedrun/box_health.py:read_samples",
            cause=cause,
            consequence="raising ValueError; refusing to overwrite corrupt baseline",
        )
        raise ValueError(cause) from exc
    if not isinstance(data, dict):
        cause = f"box-health baseline {path} must be a JSON object, got {type(data).__name__}"
        logger.error("%s", cause)
        alert_operator(
            what="box-health baseline file has invalid shape",
            where="assemblyzero/speedrun/box_health.py:read_samples",
            cause=cause,
            consequence="raising TypeError; refusing to overwrite malformed baseline",
        )
        raise TypeError(cause)
    samples = data.get("canary_seconds") or []
    return [float(s) for s in samples if isinstance(s, (int, float))]


def nominal_from(samples: list[float]) -> float | None:
    return statistics.median(samples) if samples else None


def record_sample(log_dir: Path | str, seconds: float) -> float:
    """Append a passing canary time and return the refreshed nominal."""
    samples = (read_samples(log_dir) + [float(seconds)])[-ROLLING_WINDOW:]
    path = health_file(log_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {"canary_seconds": samples, "nominal_seconds": nominal_from(samples)},
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return nominal_from(samples)


# ---------------------------------------------------------------------------
# Measurement
# ---------------------------------------------------------------------------


def run_canary(
    az_root: Path | str,
    *,
    targets: tuple[str, ...] = DEFAULT_CANARY,
    ceiling: int = CANARY_CEILING_SECONDS,
) -> tuple[float | None, str]:
    """Time a micro test suite. Returns (seconds, problem).

    `seconds` is None when the canary could not be timed at all; `problem` then
    says why in plain English. A canary that exceeds the ceiling is reported as
    a timeout rather than being waited on.
    """
    cmd = [sys.executable, "-m", "pytest", *targets, "-q", "--no-header", "-p", "no:randomly"]
    started = time.monotonic()
    try:
        result = subprocess.run(
            cmd, check=False, cwd=str(az_root), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=ceiling,
        )
    except subprocess.TimeoutExpired:
        problem = f"the quick self-check did not finish within {ceiling} seconds"
        logger.error("box health canary timed out: %s", problem)
        alert_operator(
            what="box health canary timed out",
            where="assemblyzero/speedrun/box_health.py:run_canary",
            cause=problem,
            consequence="returning untimed canary; check_box_health will refuse launch",
        )
        return None, problem
    except OSError as exc:
        problem = f"the quick self-check could not be started ({exc})"
        logger.error("box health canary failed to start: %s", problem)
        alert_operator(
            what="box health canary subprocess could not start",
            where="assemblyzero/speedrun/box_health.py:run_canary",
            cause=problem,
            consequence="returning untimed canary; check_box_health will refuse launch",
        )
        return None, problem

    elapsed = time.monotonic() - started
    if result.returncode != 0:
        combined = "\n".join(
            part.strip()
            for part in (result.stdout or "", result.stderr or "")
            if part and part.strip()
        )
        tail = combined[-300:] if combined else ""
        detail = f"exit code {result.returncode}" + (f": {tail}" if tail else "")
        problem = (
            f"the quick self-check did not pass ({detail}), so this machine "
            "cannot be trusted to judge a real run"
        )
        logger.error("box health canary failed: %s", problem)
        return None, problem
    return elapsed, ""


def _import_psutil():
    """The default reader. Separated so tests can supply their own (#2248)."""
    import psutil
    return psutil


def snapshot_resources(*, reader=None) -> tuple[dict[str, float], dict[str, str]]:
    """(metrics, unreadable metric -> cause). Never raises.

    `reader` returns the psutil-like module to measure with, and raises
    ImportError when there is none. Injecting it lets a caller's tests drive
    every branch here -- including the no-psutil one -- without patching
    `psutil` or `builtins.__import__` globally, which is a session-wide change
    made from inside one test (#2248).
    """
    metrics: dict[str, float] = {}
    unreadable: dict[str, str] = {}

    try:
        psutil = (reader or _import_psutil)()
    except ImportError as exc:
        cause = f"{type(exc).__name__}: {exc}"
        logger.error("box health could not import psutil: %s", cause)
        alert_operator(
            what="box health could not import psutil",
            where="assemblyzero/speedrun/box_health.py:snapshot_resources",
            cause=cause,
            consequence="marking all host metrics unreadable; launch will refuse",
        )
        return {}, {
            "memory in use": cause,
            "running programs": cause,
            "console windows": cause,
        }

    try:
        metrics["memory in use"] = float(psutil.virtual_memory().percent)
    except Exception as exc:  # noqa: BLE001 - any read failure is recorded with type and message
        cause = f"{type(exc).__name__}: {exc}"
        logger.error("box health could not read memory in use: %s", cause)
        alert_operator(
            what="box health failed to read memory usage",
            where="assemblyzero/speedrun/box_health.py:snapshot_resources",
            cause=cause,
            consequence="marking memory in use unreadable; launch will refuse",
        )
        unreadable["memory in use"] = cause

    try:
        names = [p.info.get("name") or "" for p in psutil.process_iter(["name"])]
    except Exception as exc:  # noqa: BLE001 - any enumeration failure is recorded with type and message
        cause = f"{type(exc).__name__}: {exc}"
        logger.error("box health could not enumerate running processes: %s", cause)
        alert_operator(
            what="box health failed to enumerate running processes",
            where="assemblyzero/speedrun/box_health.py:snapshot_resources",
            cause=cause,
            consequence="marking running programs and console windows unreadable; launch will refuse",
        )
        unreadable["running programs"] = cause
        unreadable["console windows"] = cause
        return metrics, unreadable

    metrics["running programs"] = float(len(names))
    console = {"conhost.exe", "openconsole.exe"}
    metrics["console windows"] = float(
        sum(1 for n in names if n.lower() in console)
    )
    return metrics, unreadable


# ---------------------------------------------------------------------------
# The gate
# ---------------------------------------------------------------------------


def _format_message(failures: list[Metric]) -> str:
    lines = ["BLOCKED: this machine is not healthy enough to run right now.", ""]
    for metric in failures:
        if metric.value is None:
            lines.append(f"  {metric.name}: {metric.detail}")
        elif metric.nominal is not None:
            line = (
                f"  {metric.name}: {metric.value:.1f}{metric.unit} measured, "
                f"against a normal of {metric.nominal:.1f}{metric.unit}"
            )
            if metric.detail:
                line += f" ({metric.detail})"
            lines.append(line)
        else:
            lines.append(f"  {metric.name}: {metric.value:.1f}{metric.unit} — {metric.detail}")
    lines += [
        "",
        "  A run started on a machine in this state wastes hours and, worse, makes",
        "  every failure look like a problem with the code being built. Wait for the",
        "  machine to recover, or find out what is loading it, then start again.",
    ]
    return "\n".join(lines)


def _refuse_health(metrics: list[Metric], failures: list[Metric]) -> BoxHealth:
    """Emit ERROR to stderr, log at ERROR, alert operator, and return BoxHealth(False)."""
    message = _format_message(failures)
    summary = "; ".join(f"{m.name}: {m.detail}" for m in failures)
    logger.error("box health refused launch: %s", summary)
    print(f"ERROR: {message}", file=sys.stderr)
    alert_operator(
        what="box health preflight refused launch",
        where="assemblyzero/speedrun/box_health.py:check_box_health",
        cause=summary,
        consequence="returning BoxHealth(ok=False); speedrun_roll will exit 91",
    )
    return BoxHealth(False, metrics, message)


def check_box_health(
    az_root: Path | str,
    log_dir: Path | str,
    *,
    canary=run_canary,
    resources=snapshot_resources,
    memory_limit: float = MEMORY_ABORT_PERCENT,
    multiplier: int = CANARY_MULTIPLIER,
    ceiling: int = CANARY_CEILING_SECONDS,
) -> BoxHealth:
    """Judge the machine before anything is spent."""
    metrics: list[Metric] = []

    # Resources first: they are cheap, so a box already out of memory is refused
    # without first spending a canary run on it.
    values, unreadable = resources()
    if isinstance(unreadable, dict):
        for name, cause in unreadable.items():
            metrics.append(
                Metric(
                    name, None, ok=False,
                    detail=f"could not be read on this machine ({cause})",
                )
            )
    else:
        for name in unreadable:
            metrics.append(
                Metric(name, None, ok=False, detail="could not be read on this machine")
            )

    memory = values.get("memory in use")
    if memory is not None:
        metrics.append(
            Metric(
                "memory in use", memory, nominal=memory_limit, unit="%",
                ok=memory <= memory_limit,
                detail=f"above the {memory_limit:.0f}% ceiling",
            )
        )
    for name in ("running programs", "console windows"):
        if name in values:
            metrics.append(Metric(name, values[name]))

    if any(not m.ok for m in metrics):
        return _refuse_health(metrics, [m for m in metrics if not m.ok])

    seconds, problem = canary(az_root, ceiling=ceiling)
    samples = read_samples(log_dir)
    nominal = nominal_from(samples)

    if seconds is None:
        metrics.append(Metric("quick self-check", None, ok=False, detail=problem))
        return _refuse_health(metrics, [metrics[-1]])

    if nominal is not None and seconds > multiplier * nominal:
        # #2141: cold is paid once; load is not. The canary times a whole
        # fresh interpreter launch, so the first run after days away pays
        # disk-cache misses and AV rescans that look exactly like a sick
        # machine -- and since only passing samples feed the nominal, the
        # median is warm-only and a cold start can NEVER pass it. One retry
        # discriminates: a cold box is fast the second time, a degraded one
        # (the 2026-07-29 incident) is slow both times. Measured live
        # 2026-08-09: idle machine, 5.8s against a 0.9s nominal, refused.
        first = seconds
        seconds, problem = canary(az_root, ceiling=ceiling)
        if seconds is None:
            metrics.append(Metric("quick self-check", None, ok=False, detail=problem))
            return _refuse_health(metrics, [metrics[-1]])
        if seconds > multiplier * nominal:
            metrics.append(
                Metric(
                    "quick self-check", seconds, nominal=nominal, unit="s", ok=False,
                    detail=(
                        f"slow twice in a row ({first:.1f}s, then {seconds:.1f}s "
                        "on a retry that rules out a cold start)"
                    ),
                )
            )
            return _refuse_health(metrics, [metrics[-1]])
        # The retry passed: the slowness was startup cost, not load. Fall
        # through with the WARM measurement -- the nominal must keep tracking
        # warm behavior, which is what the comparison above assumes.

    # Passing: record the sample so the nominal tracks the machine. A missing
    # baseline is created here and never blocks.
    refreshed = record_sample(log_dir, seconds)
    metrics.append(Metric("quick self-check", seconds, nominal=refreshed, unit="s"))
    return BoxHealth(True, metrics, "")
